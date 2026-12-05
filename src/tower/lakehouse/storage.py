"""Delta Lake access (delta-rs, no JVM). Local folder or ADLS Gen2, same calls."""

from __future__ import annotations

import logging
from typing import Any, Literal

import polars as pl
from deltalake import DeltaTable, write_deltalake
from deltalake.exceptions import TableNotFoundError

from tower.config import Settings, get_settings

log = logging.getLogger(__name__)

Layer = Literal["bronze", "silver", "gold"]


class Lake:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.root = self.s.lake.root.rstrip("/\\")
        self.opts = self.s.lake.storage_options or None

    def path(self, layer: Layer, table: str) -> str:
        return f"{self.root}/{layer}/{table}"

    def exists(self, layer: Layer, table: str) -> bool:
        return DeltaTable.is_deltatable(self.path(layer, table), storage_options=self.opts)

    def read(self, layer: Layer, table: str) -> pl.DataFrame | None:
        try:
            return pl.read_delta(self.path(layer, table), storage_options=self.opts)
        except (TableNotFoundError, FileNotFoundError, OSError):
            return None

    def scan(self, layer: Layer, table: str) -> pl.LazyFrame | None:
        if not self.exists(layer, table):
            return None
        return pl.scan_delta(self.path(layer, table), storage_options=self.opts)

    def append(
        self, layer: Layer, table: str, df: pl.DataFrame, partition_by: list[str] | None = None
    ) -> None:
        if df.is_empty():
            return
        write_deltalake(
            self.path(layer, table),
            df.to_arrow(),
            mode="append",
            partition_by=partition_by,
            storage_options=self.opts,
            schema_mode="merge",
        )

    def overwrite(self, layer: Layer, table: str, df: pl.DataFrame) -> None:
        write_deltalake(
            self.path(layer, table),
            df.to_arrow(),
            mode="overwrite",
            storage_options=self.opts,
            schema_mode="overwrite",
        )

    def upsert(
        self,
        layer: Layer,
        table: str,
        df: pl.DataFrame,
        keys: list[str],
        delete_flag: str | None = None,
        version_col: str | None = None,
    ) -> None:
        """MERGE ``df`` into the table on ``keys``.

        ``delete_flag``: boolean column; matched rows where it is true are deleted.
        ``version_col``: a matched row is only updated when the source version is newer,
        so replayed or out-of-order CDC events cannot move a row back in time.
        """
        if df.is_empty():
            return
        path = self.path(layer, table)
        if not self.exists(layer, table):
            first = df.filter(~pl.col(delete_flag)) if delete_flag else df
            write_deltalake(path, first.to_arrow(), mode="overwrite", storage_options=self.opts)
            return
        dt = DeltaTable(path, storage_options=self.opts)
        predicate = " AND ".join(f"t.{k} = s.{k}" for k in keys)
        newer = f"s.{version_col} > t.{version_col}" if version_col else None
        merger = dt.merge(df.to_arrow(), predicate=predicate, source_alias="s", target_alias="t")
        if delete_flag:
            merger = merger.when_matched_delete(predicate=f"s.{delete_flag} = true")
            upd = f"s.{delete_flag} = false" + (f" AND {newer}" if newer else "")
            merger = merger.when_matched_update_all(predicate=upd)
            merger = merger.when_not_matched_insert_all(predicate=f"s.{delete_flag} = false")
        else:
            merger = (
                merger.when_matched_update_all(predicate=newer) if newer else merger.when_matched_update_all()
            )
            merger = merger.when_not_matched_insert_all()
        merger.execute()

    def maintain(self, retention_hours: int = 168) -> dict[str, str]:
        """Compact small files and vacuum old versions (run daily)."""
        report = {}
        for layer in ("bronze", "silver", "gold"):
            for table in self.tables(layer):  # type: ignore[arg-type]
                dt = DeltaTable(self.path(layer, table), storage_options=self.opts)  # type: ignore[arg-type]
                metrics = dt.optimize.compact()
                dt.vacuum(retention_hours=retention_hours, enforce_retention_duration=False, dry_run=False)
                report[f"{layer}.{table}"] = f"{metrics.get('numFilesRemoved', 0)} files compacted"
        return report

    def tables(self, layer: Layer) -> list[str]:
        import os

        base = self.path(layer, "")
        if "://" in base or not os.path.isdir(base):
            return []
        return sorted(d for d in os.listdir(base) if self.exists(layer, d))

    def history(self, layer: Layer, table: str, limit: int = 5) -> list[dict[str, Any]]:
        if not self.exists(layer, table):
            return []
        return list(DeltaTable(self.path(layer, table), storage_options=self.opts).history(limit))
