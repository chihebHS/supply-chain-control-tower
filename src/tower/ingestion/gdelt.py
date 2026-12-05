"""GDELT DOC 2.0 connector: recent news about port strikes, closures and congestion.

One query covers every port of the network (GDELT asks for at most one request every
5 seconds); articles are then matched to ports by name and classified by keywords.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timedelta
from typing import Any

import httpx

from tower.contracts.models import GeoEvent
from tower.geo import ports

log = logging.getLogger(__name__)

DOC_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

# (kind, severity, pattern) checked in order; the first match classifies the article.
_RULES: list[tuple[str, int, re.Pattern[str]]] = [
    ("strike", 3, re.compile(r"\b(strike|walkout|industrial action|dockworkers? (?:halt|stop))", re.I)),
    ("closure", 3, re.compile(r"\b(closed|closure|shut ?down|suspend(?:s|ed)? operations)", re.I)),
    ("blockade", 3, re.compile(r"\b(blockade|blocked|houthi|attack on (?:ship|vessel))", re.I)),
    ("congestion", 2, re.compile(r"\b(congestion|backlog|bottleneck|queue of (?:ships|vessels))", re.I)),
    ("security", 2, re.compile(r"\b(piracy|hijack|security alert)", re.I)),
]

_ALIASES = {
    "NLRTM": ["rotterdam"],
    "DEHAM": ["hamburg"],
    "BEANR": ["antwerp", "antwerpen"],
    "FRLEH": ["le havre"],
    "ESALG": ["algeciras"],
    "ITGOA": ["genoa", "genova"],
    "CNSHA": ["shanghai"],
    "CNYTN": ["yantian", "shenzhen"],
    "KRPUS": ["busan"],
    "SGSIN": ["singapore"],
    "INNSA": ["nhava sheva", "jnpt", "mumbai port"],
    "USNYC": ["port of new york", "new jersey port"],
    "BRSSZ": ["santos"],
}
_SUEZ = ("suez", "red sea", "bab el-mandeb", "bab-el-mandeb")


def _query() -> str:
    return (
        '(port OR dockworkers OR "container ship" OR shipping) (strike OR closure OR congestion OR blockade)'
    )


def classify(title: str) -> tuple[str, int] | None:
    for kind, severity, pattern in _RULES:
        if pattern.search(title):
            return kind, severity
    return None


def match_port(title: str) -> str | None:
    low = title.lower()
    for code, names in _ALIASES.items():
        if code in ports() and any(n in low for n in names):
            return code
    return None


def articles_to_events(articles: list[dict[str, Any]], now: datetime, ttl: timedelta) -> list[GeoEvent]:
    from tower.geo import weather_cell_of

    suez_cell = weather_cell_of(30.5, 32.4)
    events: dict[str, GeoEvent] = {}
    for a in articles:
        title = (a.get("title") or "").strip()
        verdict = classify(title)
        if verdict is None:
            continue
        kind, severity = verdict
        port = match_port(title)
        cell = suez_cell if port is None and any(k in title.lower() for k in _SUEZ) else None
        if port is None and cell is None:
            continue
        key = f"{port or 'SUEZ'}-{kind}"
        # One event per (place, kind): the most severe article wins.
        if key in events and events[key].severity >= severity:
            continue
        digest = hashlib.sha1(f"{key}{title}".encode(), usedforsecurity=False).hexdigest()[:12]
        events[key] = GeoEvent(
            event_id=f"gdelt-{digest}",
            kind=kind,  # type: ignore[arg-type]
            port=port,
            cell=cell,
            severity=severity,
            title=title[:300],
            url=(a.get("url") or None),
            observed_at=now,
            expires_at=now + ttl,
            source="gdelt",
        )
    return list(events.values())


async def fetch_events(client: httpx.AsyncClient, now: datetime, ttl: timedelta) -> list[GeoEvent]:
    params = {
        "query": f"{_query()} sourcelang:english",
        "mode": "artlist",
        "format": "json",
        "maxrecords": "100",
        "timespan": "48h",
        "sort": "datedesc",
    }
    try:
        r = await client.get(DOC_URL, params=params, timeout=30)
        r.raise_for_status()
        articles = r.json().get("articles", []) if r.text.strip().startswith("{") else []
    except (httpx.HTTPError, ValueError) as exc:
        log.warning("gdelt query failed: %s", exc)
        return []
    return articles_to_events(articles, now, ttl)
