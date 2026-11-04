from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def _bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _path(name: str, default: Path) -> Path:
    value = os.getenv(name, "").strip()
    path = Path(value) if value else default
    return path if path.is_absolute() else ROOT / path


@dataclass(frozen=True)
class StrategyLabConfig:
    host: str = "127.0.0.1"
    port: int = 8560
    ibkr_host: str = "127.0.0.1"
    ibkr_port: int = 7497
    ibkr_client_id: int = 101
    data_root: Path = ROOT / "strategy_lab" / "data"
    runtime_root: Path = ROOT / "strategy_lab" / "runtime"
    historical_enabled: bool = False
    max_active_requests: int = 1
    min_request_interval_seconds: float = 30.0
    max_queue_size: int = 20

    @classmethod
    def from_env(cls) -> "StrategyLabConfig":
        value = cls(
            host=os.getenv("STRATEGY_LAB_HOST", "127.0.0.1"),
            port=int(os.getenv("STRATEGY_LAB_PORT", "8560")),
            ibkr_host=os.getenv("STRATEGY_LAB_IBKR_HOST", "127.0.0.1"),
            ibkr_port=int(os.getenv("STRATEGY_LAB_IBKR_PORT", "7497")),
            ibkr_client_id=int(os.getenv("STRATEGY_LAB_IBKR_CLIENT_ID", "101")),
            data_root=_path("STRATEGY_LAB_DATA_ROOT", cls.data_root),
            runtime_root=_path("STRATEGY_LAB_RUNTIME_ROOT", cls.runtime_root),
            historical_enabled=_bool("STRATEGY_LAB_HISTORICAL_ENABLED", False),
            max_active_requests=int(os.getenv("STRATEGY_LAB_MAX_ACTIVE_REQUESTS", "1")),
            min_request_interval_seconds=float(os.getenv("STRATEGY_LAB_MIN_REQUEST_INTERVAL_SECONDS", "30")),
            max_queue_size=int(os.getenv("STRATEGY_LAB_MAX_QUEUE_SIZE", "20")),
        )
        value.validate()
        return value

    def validate(self) -> "StrategyLabConfig":
        if self.host not in {"127.0.0.1", "localhost"}:
            raise ValueError("STRATEGY_LAB_HOST_MUST_BE_LOOPBACK")
        if not 1024 <= self.port <= 65535 or self.port == 8550:
            raise ValueError("STRATEGY_LAB_PORT_INVALID_OR_PRODUCTION_PORT")
        if not 1 <= self.ibkr_client_id <= 9999 or self.ibkr_client_id == 17:
            raise ValueError("STRATEGY_LAB_CLIENT_ID_INVALID_OR_PRODUCTION_ID")
        if self.max_active_requests != 1:
            raise ValueError("STRATEGY_LAB_MAX_ACTIVE_REQUESTS_MUST_BE_ONE")
        if self.min_request_interval_seconds < 30:
            raise ValueError("STRATEGY_LAB_MIN_REQUEST_INTERVAL_TOO_SHORT")
        if not 1 <= self.max_queue_size <= 20:
            raise ValueError("STRATEGY_LAB_MAX_QUEUE_SIZE_INVALID")
        protected = {
            (ROOT / "memory").resolve(),
            (ROOT / "dashboard_react").resolve(),
            (ROOT / "runtime").resolve(),
            (ROOT / "config").resolve(),
        }
        for name, value in (("STRATEGY_LAB_DATA_ROOT", self.data_root), ("STRATEGY_LAB_RUNTIME_ROOT", self.runtime_root)):
            resolved = value.resolve()
            if any(resolved == item or item in resolved.parents for item in protected):
                raise ValueError(f"{name}_CANNOT_USE_PRODUCTION_PATH")
        return self

    def initialize(self) -> None:
        self.data_root.mkdir(parents=True, exist_ok=True)
        self.runtime_root.mkdir(parents=True, exist_ok=True)

