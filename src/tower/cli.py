"""``tower`` command line."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import sys
from pathlib import Path

import typer

from tower.config import ROOT, get_settings

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Supply chain control tower")
lake_app = typer.Typer(no_args_is_help=True, help="Lakehouse maintenance")
app.add_typer(lake_app, name="lake")


@app.callback()
def _main() -> None:
    # Trust the operating system's certificate store (corporate proxies, antivirus TLS
    # inspection): the live connectors then work wherever a browser works.
    import truststore

    truststore.inject_into_ssl()
    # Settings read .env themselves; third-party libraries (LangSmith tracing, MLflow) only
    # look at the process environment, so export the file without overriding real variables.
    from dotenv import load_dotenv

    from tower.config import ROOT

    load_dotenv(ROOT / ".env", override=False)


def _logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("aiokafka", "httpx", "urllib3", "kafka"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _run(coro) -> None:  # type: ignore[no-untyped-def]
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(coro)


@app.command()
def world(verbose: bool = False) -> None:
    """Run the source systems: carriers' vessels, ERP, Open-Meteo, GDELT, AISStream."""
    from tower.world.runner import World

    _logging(verbose)
    _run(World().run())


@app.command()
def pipeline(
    once: bool = typer.Option(False, help="Run one micro-batch and exit (scheduled job)"),
    verbose: bool = False,
) -> None:
    """Run the micro-batch pipeline: Bronze -> Silver -> Gold -> scores and alerts."""
    from tower.lakehouse.pipeline import Pipeline

    _logging(verbose)
    _run(Pipeline().run(once=once))


@app.command()
def api(host: str = "127.0.0.1", port: int = 8040, verbose: bool = False) -> None:
    """Serve the REST + SSE API and the agent team."""
    import uvicorn

    _logging(verbose)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # type: ignore[attr-defined]
    uvicorn.run("tower.api.app:create_app", factory=True, host=host, port=port, log_level="info")


@app.command()
def train(rows: int = 60000, seed: int = 42) -> None:
    """Train the breach classifier and delay regressor, track in MLflow, gate the champion."""
    from tower.ml.train import train as run_train

    _logging()
    r = run_train(rows, seed, threshold=_tenant_threshold())
    typer.echo(
        json.dumps(
            {
                "version": r.version,
                "promoted": r.promoted,
                "tracked_in_mlflow": r.tracked,
                "metrics": {k: round(v, 4) for k, v in r.metrics.items()},
            },
            indent=2,
        )
    )


@app.command()
def drift(hours: float = 24.0) -> None:
    """Evidently data-drift report and live performance on observed outcomes."""
    from tower.ml.drift import run_drift

    _logging()
    typer.echo(json.dumps(run_drift(hours), indent=2, default=str))


@app.command()
def contracts(out: Path = ROOT / "contracts") -> None:
    """Export the data contracts as JSON Schemas."""
    from tower.contracts.validation import export_json_schemas

    for p in export_json_schemas(out):
        typer.echo(str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p))


@app.command()
def topics() -> None:
    """Create the bus topics on the local broker."""
    from tower.bus.kafka import ensure_topics

    _logging()
    created: list[str] = []

    async def go() -> None:
        created.extend(await ensure_topics())

    _run(go())
    typer.echo(f"created: {created or 'none (all exist)'}")


@app.command()
def scenario(
    kind: str = typer.Argument(..., help="storm | strike | canal_closure"),
    port: str | None = None,
    lat: float | None = None,
    lon: float | None = None,
    severity: int = 3,
    duration_h: float = 72.0,
) -> None:
    """Inject a what-if disruption (same as the button in the web interface)."""
    from datetime import UTC, datetime

    from tower.bus.kafka import KafkaBus
    from tower.contracts.models import Scenario
    from tower.world.runner import new_scenario_id

    sc = Scenario(
        scenario_id=new_scenario_id(),
        kind=kind,
        port=port,
        lat=lat,
        lon=lon,  # type: ignore[arg-type]
        severity=severity,
        duration_h=duration_h,
        requested_at=datetime.now(UTC),
    )

    async def go() -> None:
        bus = KafkaBus()
        await bus.start()
        try:
            await bus.publish("control.scenarios", sc)
        finally:
            await bus.stop()

    _run(go())
    typer.echo(f"scenario {sc.scenario_id} sent")


@app.command()
def reset(yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation")) -> None:
    """Delete the local lake, simulator state and incidents (not MLflow, not the topics)."""
    s = get_settings()
    targets = [Path(s.lake.root), Path(s.state_dir)]
    if not yes:
        typer.confirm(f"Delete {', '.join(map(str, targets))}?", abort=True)
    for t in targets:
        if t.exists() and "://" not in str(t):
            shutil.rmtree(t)
    # The bus still holds the previous world's messages. Move every consumer group past
    # them, or the fresh lake and ERP would replay positions, CDC and commands from it.
    from tower.bus.kafka import RAW_TOPICS, KafkaBus

    groups = {
        s.bus.consumer_group: [*RAW_TOPICS, "dlq"],
        "tower-world": ["control.scenarios", "erp.commands"],
        "tower-agents": ["risk.alerts"],
    }

    async def skip() -> None:
        bus = KafkaBus(s)
        for group, topics in groups.items():
            n = await bus.skip_to_end(topics, group)
            typer.echo(f"{group}: {n} partitions moved past old messages")

    try:
        _run(skip())
    except Exception as exc:  # broker down: files are reset, offsets are not
        typer.echo(f"bus offsets not reset ({type(exc).__name__}); start the broker and run reset again")
    typer.echo("reset done")


@lake_app.command("maintain")
def lake_maintain(retention_hours: int = 168) -> None:
    """Compact small files (OPTIMIZE) and VACUUM old versions of every Delta table."""
    from tower.lakehouse.storage import Lake

    for table, result in Lake().maintain(retention_hours).items():
        typer.echo(f"{table}: {result}")


@lake_app.command("tables")
def lake_tables() -> None:
    """Row counts of the Delta tables."""
    from tower.lakehouse.storage import Lake

    lake = Lake()
    for layer in ("bronze", "silver", "gold"):
        for t in lake.tables(layer):  # type: ignore[arg-type]
            lf = lake.scan(layer, t)  # type: ignore[arg-type]
            n = lf.select("*").collect().height if lf is not None else 0
            typer.echo(f"{layer}.{t}: {n}")


def _tenant_threshold() -> float:
    from tower.tenant import get_tenant

    return get_tenant().risk.alert_threshold


if __name__ == "__main__":
    app()
