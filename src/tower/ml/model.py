"""Loading and scoring the champion model.

The registry (MLflow, alias ``champion``) is the source of truth. A local copy of the
champion is kept so scoring survives a tracking-server outage; if no model was ever
trained, a transparent rule-based baseline scores instead and says so.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
import xgboost as xgb

from tower.config import Settings, get_settings
from tower.features import FEATURES

log = logging.getLogger(__name__)
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
# Fail fast when the tracking server is down: scoring falls back to the local champion.
os.environ.setdefault("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "1")
os.environ.setdefault("MLFLOW_HTTP_REQUEST_TIMEOUT", "10")


@dataclass
class Scores:
    p_breach: np.ndarray
    delay_h: np.ndarray
    drivers: list[list[dict[str, Any]]]


@dataclass
class ChampionModel:
    version: str
    source: str  # mlflow | local | baseline
    classifier: xgb.Booster | None = None
    regressor: xgb.Booster | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def score(self, df: pl.DataFrame) -> Scores:
        x = df.select(FEATURES).to_numpy().astype(np.float32)
        if self.classifier is None or self.regressor is None:
            return _baseline(df)
        dm = xgb.DMatrix(x, feature_names=FEATURES)
        p = self.classifier.predict(dm)
        delay = self.regressor.predict(dm)
        contribs = self.classifier.predict(dm, pred_contribs=True)[:, :-1]  # last column is the bias
        drivers = []
        for row in contribs:
            idx = np.argsort(-np.abs(row))[:4]
            drivers.append([{"feature": FEATURES[i], "contribution": round(float(row[i]), 3)} for i in idx])
        return Scores(p.astype(float), delay.astype(float), drivers)


def _baseline(df: pl.DataFrame) -> Scores:
    slack = df["slack_h"].to_numpy()
    sev = df["dest_severity"].to_numpy()
    storms = df["storm_cells_ahead"].to_numpy()
    blocked = df["route_blocked"].to_numpy()
    expected_delay = -slack + sev * 20 + storms * 4 + blocked * 80
    p = 1 / (1 + np.exp(-(expected_delay - 24) / 8))
    drivers = [[{"feature": "slack_h", "contribution": float(-s / 10)}] for s in slack]
    return Scores(p, expected_delay, drivers)


def save_local(model: ChampionModel, path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if model.classifier is None or model.regressor is None:
        raise ValueError("only trained models can be saved")
    model.classifier.save_model(path / "classifier.json")
    model.regressor.save_model(path / "regressor.json")
    (path / "meta.json").write_text(
        json.dumps({"version": model.version, "metrics": model.metrics}, indent=2)
    )


def load_local(path: Path) -> ChampionModel | None:
    if not (path / "classifier.json").exists():
        return None
    clf, reg = xgb.Booster(), xgb.Booster()
    clf.load_model(path / "classifier.json")
    reg.load_model(path / "regressor.json")
    meta = json.loads((path / "meta.json").read_text())
    return ChampionModel(meta["version"], "local", clf, reg, meta.get("metrics", {}))


def load_champion(settings: Settings | None = None) -> ChampionModel:
    s = settings or get_settings()
    try:
        import mlflow
        from mlflow import MlflowClient

        mlflow.set_tracking_uri(s.mlflow.tracking_uri)
        client = MlflowClient()
        mv = client.get_model_version_by_alias(s.mlflow.model_name, s.mlflow.alias)
        clf_model = mlflow.xgboost.load_model(f"models:/{s.mlflow.model_name}@{s.mlflow.alias}")
        clf = clf_model.get_booster() if hasattr(clf_model, "get_booster") else clf_model
        reg_path = mlflow.artifacts.download_artifacts(
            run_id=mv.run_id, artifact_path="regressor/regressor.json"
        )
        reg = xgb.Booster()
        reg.load_model(reg_path)
        if mv.run_id is None:
            raise ValueError(f"model version {mv.version} has no run")
        run = client.get_run(mv.run_id)
        metrics = {k: round(v, 4) for k, v in run.data.metrics.items()}
        model = ChampionModel(f"v{mv.version}", "mlflow", clf, reg, metrics)
        with contextlib.suppress(OSError):
            save_local(model, Path(s.mlflow.fallback_path))
        return model
    except Exception as exc:
        log.warning("MLflow champion unavailable (%s); trying the local copy", str(exc)[:200])
    local = load_local(Path(s.mlflow.fallback_path))
    if local is not None:
        return local
    log.warning("no trained model: scoring with the rule-based baseline (run `tower train`)")
    return ChampionModel("baseline", "baseline")
