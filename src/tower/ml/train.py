"""Training with MLflow tracking and a champion/challenger gate.

Two XGBoost models trained on the same features:
* a classifier for P(SLA breach), registered in the MLflow model registry;
* a regressor for the expected delay in hours (logged with the same run).

The new model becomes ``champion`` only if its PR-AUC on the held-out test set is not
worse than the current champion's on the same test set.
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import xgboost as xgb
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    f1_score,
    mean_absolute_error,
    precision_score,
    recall_score,
    roc_auc_score,
)
from sklearn.model_selection import train_test_split

from tower.config import Settings, get_settings
from tower.features import FEATURES
from tower.ml import dataset
from tower.ml.model import ChampionModel, save_local

log = logging.getLogger(__name__)
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
# Fail fast when the tracking server is down: scoring falls back to the local champion.
os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "10")

CLF_PARAMS: dict[str, Any] = {
    "n_estimators": 400,
    "max_depth": 5,
    "learning_rate": 0.05,
    "subsample": 0.9,
    "colsample_bytree": 0.9,
    "min_child_weight": 3,
    "reg_lambda": 1.0,
    "eval_metric": "aucpr",
    "tree_method": "hist",
}
REG_PARAMS: dict[str, Any] = {
    "n_estimators": 400,
    "max_depth": 6,
    "learning_rate": 0.05,
    "subsample": 0.9,
    "colsample_bytree": 0.9,
    "tree_method": "hist",
    "objective": "reg:pseudohubererror",
}


@dataclass
class TrainResult:
    version: str
    promoted: bool
    metrics: dict[str, float]
    tracked: bool


def evaluate(p: np.ndarray, y: np.ndarray, threshold: float) -> dict[str, float]:
    pred = (p >= threshold).astype(int)
    return {
        "roc_auc": float(roc_auc_score(y, p)),
        "pr_auc": float(average_precision_score(y, p)),
        "brier": float(brier_score_loss(y, p)),
        "precision_at_threshold": float(precision_score(y, pred, zero_division=0)),
        "recall_at_threshold": float(recall_score(y, pred, zero_division=0)),
        "f1_at_threshold": float(f1_score(y, pred, zero_division=0)),
        "positive_rate": float(y.mean()),
    }


def calibration_table(p: np.ndarray, y: np.ndarray, bins: int = 10) -> list[dict[str, float]]:
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for lo, hi in itertools.pairwise(edges):
        m = (p >= lo) & (p < hi if hi < 1 else p <= hi)
        if m.sum():
            out.append(
                {
                    "bin": round(float(lo), 1),
                    "predicted": float(p[m].mean()),
                    "observed": float(y[m].mean()),
                    "n": int(m.sum()),
                }
            )
    return out


def train(
    n_rows: int = 60000, seed: int = 42, threshold: float = 0.7, settings: Settings | None = None
) -> TrainResult:
    s = settings or get_settings()
    df = dataset.generate(n_rows, seed=seed)
    x = df.select(FEATURES).to_numpy().astype(np.float32)
    y = df["breach"].to_numpy()
    d = df["delay_h"].to_numpy()
    x_tr, x_te, y_tr, y_te, d_tr, d_te = train_test_split(
        x, y, d, test_size=0.2, random_state=seed, stratify=y
    )
    x_tr, x_va, y_tr, y_va, d_tr, d_va = train_test_split(
        x_tr, y_tr, d_tr, test_size=0.15, random_state=seed, stratify=y_tr
    )

    clf = xgb.XGBClassifier(**CLF_PARAMS, early_stopping_rounds=40, random_state=seed)
    clf.fit(pd_frame(x_tr), y_tr, eval_set=[(pd_frame(x_va), y_va)], verbose=False)
    reg = xgb.XGBRegressor(**REG_PARAMS, early_stopping_rounds=40, random_state=seed)
    reg.fit(pd_frame(x_tr), d_tr, eval_set=[(pd_frame(x_va), d_va)], verbose=False)

    p_te = clf.predict_proba(pd_frame(x_te))[:, 1]
    metrics = evaluate(p_te, y_te, threshold)
    metrics["delay_mae_h"] = float(mean_absolute_error(d_te, reg.predict(pd_frame(x_te))))
    metrics["best_iteration"] = float(clf.best_iteration or 0)
    importance = {k: float(v) for k, v in clf.get_booster().get_score(importance_type="gain").items()}  # type: ignore[arg-type]
    calib = calibration_table(p_te, y_te)
    reference = df.sample(n=min(5000, df.height), seed=seed)
    log.info("test metrics: %s", {k: round(v, 3) for k, v in metrics.items()})

    try:
        return _track(s, clf, reg, metrics, importance, calib, reference, x_te, y_te, n_rows, seed, threshold)
    except Exception as exc:
        log.warning("MLflow tracking unavailable (%s): saving the model locally only", str(exc)[:200])
        model = ChampionModel("local-1", "local", clf.get_booster(), reg.get_booster(), metrics)
        save_local(model, Path(s.mlflow.fallback_path))
        _save_reference(reference, importance, calib, Path(s.mlflow.fallback_path))
        return TrainResult("local-1", True, metrics, tracked=False)


def pd_frame(x: np.ndarray):  # type: ignore[no-untyped-def]
    import pandas as pd

    return pd.DataFrame(x, columns=FEATURES)


def _save_reference(
    reference: pl.DataFrame, importance: dict[str, float], calib: list[dict[str, float]], path: Path
) -> None:
    path.mkdir(parents=True, exist_ok=True)
    reference.write_parquet(path / "reference.parquet")
    (path / "importance.json").write_text(json.dumps(importance, indent=2))
    (path / "calibration.json").write_text(json.dumps(calib, indent=2))


def _track(
    s, clf, reg, metrics, importance, calib, reference, x_te, y_te, n_rows, seed, threshold
) -> TrainResult:  # type: ignore[no-untyped-def]
    import mlflow
    from mlflow import MlflowClient
    from mlflow.models import infer_signature

    mlflow.set_tracking_uri(s.mlflow.tracking_uri)
    mlflow.set_experiment(s.mlflow.experiment)
    client = MlflowClient()
    with mlflow.start_run(run_name=f"xgb-{n_rows // 1000}k") as run:
        mlflow.log_params({f"clf_{k}": v for k, v in CLF_PARAMS.items()})
        mlflow.log_params({f"reg_{k}": v for k, v in REG_PARAMS.items()})
        mlflow.log_params(
            {"n_rows": n_rows, "seed": seed, "threshold": threshold, "features": ",".join(FEATURES)}
        )
        mlflow.log_metrics(metrics)
        mlflow.set_tags({"data.source": "physics-generator", "tenant": s.tenant})
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            _save_reference(reference, importance, calib, t)
            mlflow.log_artifact(str(t / "reference.parquet"), "reference")
            mlflow.log_artifact(str(t / "importance.json"), "evaluation")
            mlflow.log_artifact(str(t / "calibration.json"), "evaluation")
            reg.get_booster().save_model(t / "regressor.json")
            mlflow.log_artifact(str(t / "regressor.json"), "regressor")
        sig = infer_signature(pd_frame(x_te[:50]), clf.predict_proba(pd_frame(x_te[:50]))[:, 1])
        info = mlflow.xgboost.log_model(
            clf,
            name="model",
            signature=sig,
            registered_model_name=s.mlflow.model_name,
            input_example=pd_frame(x_te[:3]),
        )
        version = str(info.registered_model_version)

        promoted = True
        try:
            current = client.get_model_version_by_alias(s.mlflow.model_name, s.mlflow.alias)
            champ = mlflow.xgboost.load_model(f"models:/{s.mlflow.model_name}/{current.version}")
            champ_pr = float(average_precision_score(y_te, champ.predict_proba(pd_frame(x_te))[:, 1]))
            promoted = metrics["pr_auc"] >= champ_pr - 1e-4
            mlflow.log_metric("champion_pr_auc_same_test", champ_pr)
        except Exception:
            log.info("no current champion: the first model is promoted")
        if promoted:
            client.set_registered_model_alias(s.mlflow.model_name, s.mlflow.alias, version)
        client.set_model_version_tag(
            s.mlflow.model_name, version, "gate", "promoted" if promoted else "rejected"
        )
        mlflow.set_tag("promoted", str(promoted))
        if promoted:
            model = ChampionModel(f"v{version}", "mlflow", clf.get_booster(), reg.get_booster(), metrics)
            save_local(model, Path(s.mlflow.fallback_path))
            _save_reference(reference, importance, calib, Path(s.mlflow.fallback_path))
        log.info(
            "run %s: version %s %s",
            run.info.run_id,
            version,
            "promoted" if promoted else "kept as challenger",
        )
    return TrainResult(f"v{version}", promoted, metrics, tracked=True)
