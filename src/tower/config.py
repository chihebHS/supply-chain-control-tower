"""Runtime configuration.

One switch (``TOWER_ENV``) moves the same code from free local emulators to Azure:

* bus: Redpanda (Kafka API) locally, Azure Event Hubs through its Kafka endpoint in Azure;
* lake: a local folder locally, ADLS Gen2 (``abfss://``) in Azure, Delta Lake in both;
* MLflow: a local tracking server locally, any MLflow server (or Azure ML) in Azure.

Every value can be overridden with ``TOWER_<SECTION>__<KEY>`` environment variables.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class BusSettings(BaseModel):
    bootstrap_servers: str = "localhost:19092"
    # PLAINTEXT for Redpanda; SASL_SSL with username "$ConnectionString" for Event Hubs.
    security_protocol: Literal["PLAINTEXT", "SASL_SSL"] = "PLAINTEXT"
    sasl_username: str | None = None
    sasl_password: SecretStr | None = None
    topic_prefix: str = "tower."
    consumer_group: str = "tower-pipeline"


class LakeSettings(BaseModel):
    root: str = str(ROOT / "lake")
    # Passed to delta-rs: account name and key, or managed identity settings, for abfss.
    storage_options: dict[str, str] = {}


class MlflowSettings(BaseModel):
    tracking_uri: str = "http://localhost:5000"
    experiment: str = "sla-breach"
    model_name: str = "sla-breach-classifier"
    alias: str = "champion"
    # Local copy of the champion, used when the tracking server is unreachable.
    fallback_path: str = str(ROOT / "models" / "champion")


class LlmSettings(BaseModel):
    """Any OpenAI-compatible endpoint; the default is Groq's free tier. Without a key the
    agents run in deterministic mode: same tools, same numbers, templated narrative."""

    base_url: str = "https://api.groq.com/openai/v1"
    api_key: SecretStr | None = None
    model: str = "openai/gpt-oss-120b"
    fast_model: str = "openai/gpt-oss-20b"
    temperature: float = 0.0
    timeout_s: float = 60.0

    @property
    def enabled(self) -> bool:
        return self.api_key is not None and bool(self.api_key.get_secret_value())


class SimulationSettings(BaseModel):
    """The source systems of the demo tenant: carriers' vessels and the ERP."""

    acceleration: float = 60.0  # simulated seconds per real second
    fleet_size: int = 48
    tick_seconds: float = 5.0
    seed: int = 7


class SourceSettings(BaseModel):
    aisstream_api_key: SecretStr | None = None
    # Bounding boxes for the live AIS feed, [[lat_min, lon_min], [lat_max, lon_max]].
    ais_boxes: list[list[list[float]]] = [[[30.0, -12.0], [62.0, 32.0]]]
    weather_enabled: bool = True
    weather_refresh_s: float = 3600.0
    gdelt_enabled: bool = True
    gdelt_refresh_s: float = 900.0


class PipelineSettings(BaseModel):
    interval_s: float = 10.0
    max_batch_s: float = 8.0


class AgentSettings(BaseModel):
    enabled: bool = True
    max_incidents_per_hour: int = 8
    # A shipment whose risk hovers around the threshold re-enters "critical" many times.
    # A new model alert reopens it only after this many simulated hours, or if the risk
    # rose by more than ``realert_risk_jump`` since the last investigation.
    realert_cooldown_h: float = 24.0
    realert_risk_jump: float = 0.10
    slack_webhook_url: SecretStr | None = None


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TOWER_",
        env_nested_delimiter="__",
        env_file=ROOT / ".env",
        extra="ignore",
    )

    env: Literal["local", "azure"] = "local"
    tenant: str = "demo-industrie"
    tenants_dir: str = str(ROOT / "config" / "tenants")
    state_dir: str = str(ROOT / "state")
    api_cors_origins: list[str] = ["http://localhost:3030"]

    bus: BusSettings = BusSettings()
    lake: LakeSettings = LakeSettings()
    mlflow: MlflowSettings = MlflowSettings()
    llm: LlmSettings = LlmSettings()
    sim: SimulationSettings = SimulationSettings()
    sources: SourceSettings = SourceSettings()
    pipeline: PipelineSettings = PipelineSettings()
    agents: AgentSettings = AgentSettings()

    def topic(self, name: str) -> str:
        return f"{self.bus.topic_prefix}{name}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
