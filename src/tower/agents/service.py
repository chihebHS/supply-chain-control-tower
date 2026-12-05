"""Incident service: turns critical alerts into agent investigations, persists incidents,
streams the agents' progress, and resumes a paused graph when a human decides.

Guardrails on cost: one open incident per shipment, and at most
``agents.max_incidents_per_hour`` new investigations per hour. The ML model filters the
fleet continuously; the LLM agents only wake up for the few critical shipments.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import threading
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command

from tower.agents import graph as G
from tower.agents.schemas import TraceStep
from tower.agents.tools import ToolContext
from tower.config import Settings
from tower.contracts.models import ErpCommand, TransferOrderRow
from tower.lakehouse.storage import Lake
from tower.tenant import Tenant

log = logging.getLogger(__name__)

OPEN = ("investigating", "awaiting_approval")
# A deferred plan is re-examined this many simulated hours before its launch deadline.
FOLLOW_UP_LEAD_H = 24.0


class IncidentStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS incidents (id TEXT PRIMARY KEY, shipment_id TEXT, status TEXT, "
            "created_at TEXT, updated_at TEXT, doc TEXT)"
        )
        self._db.commit()

    def save(self, doc: dict[str, Any]) -> None:
        doc["updated_at"] = datetime.now(UTC).isoformat()
        with self._lock:
            self._db.execute(
                "INSERT INTO incidents VALUES (?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status=excluded.status, "
                "updated_at=excluded.updated_at, doc=excluded.doc",
                (
                    doc["id"],
                    doc["shipment_id"],
                    doc["status"],
                    doc["created_at"],
                    doc["updated_at"],
                    json.dumps(doc, default=str),
                ),
            )
            self._db.commit()

    def get(self, incident_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute("SELECT doc FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT doc FROM incidents ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(r[0]) for r in rows]

    def open_for(self, shipment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                f"SELECT doc FROM incidents WHERE shipment_id = ? AND status IN ({','.join('?' * len(OPEN))}) LIMIT 1",  # noqa: S608
                (shipment_id, *OPEN),
            ).fetchone()
        return json.loads(row[0]) if row else None

    def latest_for(self, shipment_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._db.execute(
                "SELECT doc FROM incidents WHERE shipment_id = ? ORDER BY created_at DESC LIMIT 1",
                (shipment_id,),
            ).fetchone()
        return json.loads(row[0]) if row else None


def is_repeat_alert(
    previous: dict[str, Any] | None, alert: dict[str, Any], cooldown_h: float, jump: float
) -> bool:
    """True when a model alert only repeats a recent investigation of the same shipment.

    Times are the model's ``as_of`` (simulated clock), so the cooldown follows the
    simulation speed."""
    if previous is None:
        return False
    before = previous.get("alert") or {}
    try:
        then = datetime.fromisoformat(before["as_of"])
        now = datetime.fromisoformat(alert["as_of"])
    except (KeyError, TypeError, ValueError):
        return False
    recent = (now - then).total_seconds() / 3600 < cooldown_h
    rose = float(alert.get("p_breach", 0)) - float(before.get("p_breach", 0)) > jump
    return recent and not rose


class IncidentService:
    def __init__(
        self,
        settings: Settings,
        tenant: Tenant,
        publish_command: Callable[[ErpCommand], Awaitable[None]],
        broadcast: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self.s = settings
        self.tenant = tenant
        self.publish_command = publish_command
        self.broadcast = broadcast
        state = Path(settings.state_dir)
        self.store = IncidentStore(state / "incidents.db")
        self._checkpoint_path = str(state / "agents-checkpoints.db")
        self._saver_cm: Any = None
        self.graph: Any = None
        self.team = G.AgentTeam(ToolContext(Lake(settings), tenant), settings)
        self._recent: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self._saver_cm = AsyncSqliteSaver.from_conn_string(self._checkpoint_path)
        saver = await self._saver_cm.__aenter__()
        self.graph = G.build_graph(self.team, saver)
        # Incidents interrupted mid-investigation by a restart are marked failed; those waiting
        # for a human keep waiting (their state is in the checkpoint).
        for doc in self.store.list(500):
            if doc["status"] == "investigating":
                doc["status"] = "failed"
                doc["error"] = "interrompu par un redémarrage"
                self.store.save(doc)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        if self._saver_cm is not None:
            await self._saver_cm.__aexit__(None, None, None)

    @property
    def mode(self) -> str:
        return "llm" if self.s.llm.enabled else "deterministic"

    # --- alerts ---------------------------------------------------------------------------------

    async def handle_alert(
        self, alert: dict[str, Any], manual: bool = False, trigger: str | None = None
    ) -> dict[str, Any] | None:
        if not self.s.agents.enabled:
            return None
        async with self._lock:
            sid = alert["shipment_id"]
            existing = self.store.open_for(sid)
            if existing:
                return existing
            a = self.s.agents
            if not manual and is_repeat_alert(
                self.store.latest_for(sid), alert, a.realert_cooldown_h, a.realert_risk_jump
            ):
                log.info("alert for %s skipped: investigated recently at a similar risk", sid)
                return None
            now = time.monotonic()
            while self._recent and now - self._recent[0] > 3600:
                self._recent.popleft()
            if not manual and len(self._recent) >= self.s.agents.max_incidents_per_hour:
                log.info("alert for %s skipped: hourly agent budget reached", sid)
                return None
            self._recent.append(now)
            incident_id = f"INC-{datetime.now(UTC):%y%m%d}-{uuid.uuid4().hex[:6].upper()}"
            doc: dict[str, Any] = {
                "id": incident_id,
                "shipment_id": sid,
                "status": "investigating",
                "mode": self.mode,
                "trigger": trigger or ("manual" if manual else "model"),
                "alert": alert,
                "created_at": datetime.now(UTC).isoformat(),
                "trace": [],
            }
            self.store.save(doc)
        self.broadcast("incident", _summary(doc))
        task = asyncio.create_task(
            self._run(
                doc,
                {
                    "incident_id": incident_id,
                    "shipment_id": sid,
                    "alert": alert,
                    "mode": self.mode,
                    "trace": [],
                },
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return doc

    async def follow_up_deferred(self, as_of: datetime, in_transit: dict[str, dict[str, Any]]) -> int:
        """Reopen deferred plans as their launch deadline approaches.

        A deferral ("W") spends nothing today but promises a new look before the latest
        time the chosen option can still be launched. ``as_of`` is the model's clock and
        ``in_transit`` maps shipment ids to their current Gold row."""
        reopened = 0
        for doc in self.store.list(500):
            option = (doc.get("report") or {}).get("recommended_option") or {}
            if doc.get("status") != "monitoring" or option.get("id") != "W" or doc.get("followed_up_by"):
                continue
            try:
                deadline = datetime.fromisoformat(option["decide_by"])
            except (KeyError, TypeError, ValueError):
                continue
            if as_of < deadline - timedelta(hours=FOLLOW_UP_LEAD_H):
                continue
            row = in_transit.get(doc["shipment_id"])
            if row is None:
                doc["followed_up_by"] = "arrived"  # the shipment reached the plant meanwhile
            else:
                alert = {
                    "shipment_id": doc["shipment_id"],
                    "p_breach": row["p_breach"],
                    "expected_delay_h": row["expected_delay_h"],
                    "value_at_risk": row["value_at_risk"],
                    "as_of": as_of.isoformat(),
                    "model_version": row.get("model_version"),
                }
                new = await self.handle_alert(alert, manual=True, trigger="follow_up")
                doc["followed_up_by"] = new["id"] if new else "skipped"
                reopened += 1
            self.store.save(doc)
        return reopened

    def _emitter(self, doc: dict[str, Any]) -> Callable[[TraceStep], None]:
        loop = asyncio.get_running_loop()

        def emit(step: TraceStep) -> None:
            def apply() -> None:
                doc["trace"].append(step)
                self.store.save(doc)
                self.broadcast("incident_step", {"incident_id": doc["id"], "step": step})

            loop.call_soon_threadsafe(apply)

        return emit

    async def _run(self, doc: dict[str, Any], payload: Any) -> None:
        config = {"configurable": {"thread_id": doc["id"]}}
        G.EMITTERS[doc["id"]] = self._emitter(doc)
        try:
            await self.graph.ainvoke(payload, config)
            await self._sync(doc, config)
        except Exception as exc:
            log.exception("incident %s failed", doc["id"])
            doc["status"], doc["error"] = "failed", str(exc)[:500]
            self.store.save(doc)
            self.broadcast("incident", _summary(doc))
        finally:
            G.EMITTERS.pop(doc["id"], None)

    async def _sync(self, doc: dict[str, Any], config: dict[str, Any]) -> None:
        snap = await self.graph.aget_state(config)
        values = snap.values
        for key in ("risk", "investigation", "impact", "plan", "report", "decision", "execution", "mode"):
            if key in values:
                doc[key] = values[key]
        doc["trace"] = values.get("trace", doc["trace"])
        execution = values.get("execution")
        if snap.next and "approval" in snap.next:
            doc["status"] = "awaiting_approval"
        elif execution:
            doc["status"] = {"approved": "executed", "rejected": "rejected", "monitoring": "monitoring"}[
                execution["status"]
            ]
            if execution["status"] == "approved":
                await self._execute(doc, execution)
        self.store.save(doc)
        self.broadcast("incident", _summary(doc))
        if doc["status"] == "awaiting_approval":
            await self._notify_slack(doc)

    # --- human in the loop -------------------------------------------------------------------------

    async def decide(
        self, incident_id: str, decision: str, approver: str, comment: str | None
    ) -> dict[str, Any]:
        doc = self.store.get(incident_id)
        if doc is None:
            raise KeyError(incident_id)
        if doc["status"] != "awaiting_approval":
            raise ValueError(f"incident is {doc['status']}, not awaiting approval")
        config = {"configurable": {"thread_id": incident_id}}
        G.EMITTERS[incident_id] = self._emitter(doc)
        try:
            await self.graph.ainvoke(
                Command(resume={"decision": decision, "approver": approver, "comment": comment}), config
            )
            await self._sync(doc, config)
        finally:
            G.EMITTERS.pop(incident_id, None)
        return doc

    async def _execute(self, doc: dict[str, Any], execution: dict[str, Any]) -> None:
        order = execution["order"]
        cmd = ErpCommand(
            command_id=uuid.uuid4().hex[:12],
            kind="create_transfer_order",
            incident_id=doc["id"],
            order=TransferOrderRow.model_validate({**order, "status": "approved"}),
            approved_by=execution.get("approved_by") or "politique automatique",
            approved_at=datetime.now(UTC),
        )
        await self.publish_command(cmd)
        doc["erp_command_id"] = cmd.command_id

    async def _notify_slack(self, doc: dict[str, Any]) -> None:
        hook = self.s.agents.slack_webhook_url
        if hook is None:
            return
        r = doc.get("report", {})
        opt = r.get("recommended_option", {})
        text = (
            f":rotating_light: *{r.get('title')}*\n{r.get('executive_summary', '')}\n"
            f"Action proposée : {opt.get('label')} ({opt.get('cost')} €). Validation requise dans la tour de contrôle."
        )
        try:
            async with httpx.AsyncClient() as client:
                await client.post(hook.get_secret_value(), json={"text": text}, timeout=10)
        except httpx.HTTPError as exc:
            log.warning("slack notification failed: %s", exc)


def _summary(doc: dict[str, Any]) -> dict[str, Any]:
    report = doc.get("report") or {}
    return {
        "id": doc["id"],
        "shipment_id": doc["shipment_id"],
        "status": doc["status"],
        "mode": doc.get("mode"),
        "created_at": doc["created_at"],
        "updated_at": doc.get("updated_at"),
        "title": report.get("title"),
        "criticality": (doc.get("impact") or {}).get("criticality"),
        "p_breach": (doc.get("alert") or {}).get("p_breach"),
    }
