"""Production monitoring with Evidently.

* Data drift: the features scored in the last hours (``gold.risk_history``) against the
  reference sample saved with the champion at training time.
* Live performance (concept drift): the last prediction made for each arrived shipment
  against what really happened (``gold.shipment_outcomes``).

The HTML report and a JSON summary are written to ``<state_dir>/reports`` (served by the
API) and logged to MLflow in a separate monitoring experiment.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl

from tower.config import Settings, get_settings
from tower.features import FEATURES
from tower.lakehouse.storage import Lake

log = logging.getLogger(__name__)
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")


def _reference(s: Settings) -> pl.DataFrame | None:
    path = Path(s.mlflow.fallback_path) / "reference.parquet"
    return pl.read_parquet(path) if path.exists() else None


def run_drift(hours: float = 24.0, settings: Settings | None = None) -> dict[str, Any]:
    from evidently import Report
    from evidently.presets import DataDriftPreset

    s = settings or get_settings()
    lake = Lake(s)
    ref = _reference(s)
    hist = lake.read("gold", "risk_history")
    if ref is None or hist is None or hist.is_empty():
        return {"status": "skipped", "reason": "needs a trained model and scored shipments"}
    as_of = hist["as_of"].max()
    cur = hist.filter(pl.col("as_of") >= as_of - timedelta(hours=hours)).select(FEATURES)  # type: ignore[operator]
    if cur.height < 50:
        return {"status": "skipped", "reason": f"only {cur.height} scored rows in the window"}
    cur = cur.sample(n=min(cur.height, 5000), seed=1)

    snapshot = Report([DataDriftPreset()]).run(cur.to_pandas(), ref.select(FEATURES).to_pandas())
    result = snapshot.dict()
    per_feature: dict[str, float] = {}
    share = 0.0
    for m in result["metrics"]:
        name = m["metric_name"]
        if name.startswith("DriftedColumnsCount"):
            share = float(m["value"]["share"])
        elif name.startswith("ValueDrift("):
            col = name.split("column=")[1].split(",")[0]
            per_feature[col] = float(m["value"])
    drifted = [f for f, v in per_feature.items() if _is_drifted(result, f, v)]

    perf = live_performance(lake)
    reports = Path(s.state_dir) / "reports"
    reports.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    html = reports / f"drift-{stamp}.html"
    snapshot.save_html(str(html))
    summary = {
        "status": "ok",
        "generated_at": datetime.now(UTC).isoformat(),
        "window_hours": hours,
        "rows_current": cur.height,
        "rows_reference": ref.height,
        "drift_share": round(share, 3),
        "dataset_drift": share >= 0.5,
        "drifted_features": drifted,
        "feature_scores": {k: round(v, 4) for k, v in per_feature.items()},
        "live_performance": perf,
        "report_file": html.name,
        "recommendation": _recommend(share, perf),
    }
    (reports / "drift-latest.json").write_text(json.dumps(summary, indent=2))
    (reports / "drift-latest.html").write_bytes(html.read_bytes())
    _log_mlflow(s, summary, html)
    return summary


def _is_drifted(result: dict[str, Any], feature: str, score: float) -> bool:
    for m in result["metrics"]:
        if m["metric_name"].startswith(f"ValueDrift(column={feature},"):
            cfg = m.get("config", {})
            method, threshold = str(cfg.get("method", "")), float(cfg.get("threshold", 0.05))
            # p-value tests drift when small, distance metrics when large.
            return score < threshold if "p_value" in method else score > threshold
    return False


def live_performance(lake: Lake) -> dict[str, Any]:
    from sklearn.metrics import brier_score_loss, roc_auc_score

    out = lake.read("gold", "shipment_outcomes")
    if out is None:
        return {"n": 0}
    out = out.drop_nulls("last_p_breach")
    n = out.height
    if n == 0:
        return {"n": 0}
    y = out["breached"].cast(pl.Int8).to_numpy()
    p = out["last_p_breach"].to_numpy()
    res: dict[str, Any] = {
        "n": n,
        "observed_breach_rate": round(float(y.mean()), 3),
        "mean_predicted": round(float(p.mean()), 3),
        "delay_mae_h": round(
            float(np.abs(out["delay_h"].to_numpy() - out["last_expected_delay_h"].to_numpy()).mean()), 1
        ),
    }
    if n >= 20 and 0 < y.sum() < n:
        res["roc_auc"] = round(float(roc_auc_score(y, p)), 3)
        res["brier"] = round(float(brier_score_loss(y, p)), 3)
    return res


def _recommend(share: float, perf: dict[str, Any]) -> str:
    if perf.get("roc_auc") is not None and perf["roc_auc"] < 0.75:
        return "Performance réelle dégradée : réentraîner sur les résultats observés (tower train --source outcomes)."
    if share >= 0.5:
        return "Dérive des données sur la majorité des variables : surveiller la performance réelle et planifier un réentraînement."
    if share > 0:
        return "Dérive partielle : variables à surveiller, pas d'action immédiate."
    return "Aucune dérive significative."


def _log_mlflow(s: Settings, summary: dict[str, Any], html: Path) -> None:
    try:
        import mlflow

        mlflow.set_tracking_uri(s.mlflow.tracking_uri)
        mlflow.set_experiment(f"{s.mlflow.experiment}-monitoring")
        with mlflow.start_run(run_name=f"drift-{summary['generated_at'][:16]}"):
            mlflow.log_metric("drift_share", summary["drift_share"])
            mlflow.log_metric("rows_current", summary["rows_current"])
            for k, v in summary["live_performance"].items():
                if isinstance(v, int | float):
                    mlflow.log_metric(f"live_{k}", v)
            mlflow.log_artifact(str(html), "evidently")
    except Exception as exc:
        log.warning("drift summary not logged to MLflow: %s", str(exc)[:200])
