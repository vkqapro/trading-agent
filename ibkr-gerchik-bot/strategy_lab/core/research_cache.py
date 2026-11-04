"""Isolated mutable research cache; never reads or writes production OHLCV."""
from __future__ import annotations

import hashlib
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

import pandas as pd

from .data import TIMEFRAME_STORE_NAMES
from .calendar import is_session
from .models import StrategyLabError

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "memory" / "strategy_lab_research_cache"
FIELDS = ["date", "open", "high", "low", "close", "volume"]


def canonical_frame(frame: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame) or any(item not in frame.columns for item in FIELDS):
        raise StrategyLabError("INVALID_BAR_SCHEMA")
    result = frame[FIELDS].copy()
    result["date"] = pd.to_datetime(result["date"], errors="coerce", utc=True)
    for name in FIELDS[1:]: result[name] = pd.to_numeric(result[name], errors="coerce")
    result = result.dropna().sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
    if result.empty: raise StrategyLabError("EMPTY_PROVIDER_RESPONSE")
    if (result[["open", "high", "low", "close"]] <= 0).any().any() or (result["volume"] < 0).any():
        raise StrategyLabError("INVALID_OHLCV")
    if ((result["high"] < result[["open", "close", "low"]].max(axis=1)) |
            (result["low"] > result[["open", "close", "high"]].min(axis=1))).any():
        raise StrategyLabError("INVALID_OHLC_CONSTRAINT")
    return result


def canonical_bytes(frame: pd.DataFrame) -> bytes:
    value = canonical_frame(frame).copy()
    value["date"] = value["date"].map(lambda item: pd.Timestamp(item).isoformat())
    return value.to_csv(index=False, lineterminator="\n", float_format="%.10g").encode("utf-8")


class ResearchCache:
    def __init__(self, root: Path | str = DEFAULT_ROOT) -> None:
        self.root = Path(root); self.bars = self.root / "mutable" / "bars"; self.manifests = self.root / "mutable" / "manifests"
        self.bars.mkdir(parents=True, exist_ok=True); self.manifests.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _key(symbol: str, timeframe: str) -> str:
        store = TIMEFRAME_STORE_NAMES.get(timeframe)
        if not store: raise StrategyLabError(f"UNSUPPORTED_TIMEFRAME: {timeframe}")
        safe = "".join(ch if ch.isalnum() else "_" for ch in symbol.upper())
        return f"{safe}__{store}"

    def path(self, symbol: str, timeframe: str) -> Path: return self.bars / f"{self._key(symbol, timeframe)}.csv"
    def manifest_path(self, symbol: str, timeframe: str) -> Path: return self.manifests / f"{self._key(symbol, timeframe)}.json"

    @contextmanager
    def _lock(self, key: str, timeout: float = 5.0) -> Iterator[None]:
        path = self.root / f".{key}.lock"; deadline = time.monotonic() + timeout; fd = None
        while fd is None:
            try: fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except (FileExistsError, PermissionError):
                if not path.exists(): raise
                if time.monotonic() >= deadline: raise StrategyLabError("RESEARCH_CACHE_LOCK_TIMEOUT")
                time.sleep(0.01)
        try: yield
        finally:
            os.close(fd); path.unlink(missing_ok=True)

    def load(self, symbol: str, timeframe: str) -> pd.DataFrame:
        path = self.path(symbol, timeframe)
        return pd.read_csv(path) if path.exists() else pd.DataFrame(columns=FIELDS)

    def load_store_bars(self, symbol: str, stored_timeframe: str) -> pd.DataFrame:
        reverse = {value: key for key, value in TIMEFRAME_STORE_NAMES.items()}
        timeframe = reverse.get(stored_timeframe)
        if timeframe is None: return pd.DataFrame(columns=FIELDS)
        return self.load(symbol, timeframe)

    def manifest(self, symbol: str, timeframe: str) -> dict[str, Any] | None:
        path = self.manifest_path(symbol, timeframe)
        if not path.exists(): return None
        try: return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError): return None

    def merge(self, symbol: str, timeframe: str, incoming: pd.DataFrame, *, provenance: dict[str, Any],
              last_completed_session: str | None = None) -> dict[str, Any]:
        normalized = canonical_frame(incoming); key = self._key(symbol, timeframe)
        with self._lock(key):
            existing = self.load(symbol, timeframe)
            if not existing.empty:
                existing = canonical_frame(existing)
                overlap = existing.merge(normalized, on="date", suffixes=("_old", "_new"))
                for field in FIELDS[1:]:
                    if not overlap.empty and (overlap[f"{field}_old"].astype(float) != overlap[f"{field}_new"].astype(float)).any():
                        raise StrategyLabError("HISTORICAL_CACHE_CONFLICT")
                normalized = canonical_frame(pd.concat([existing, normalized], ignore_index=True))
            content = canonical_bytes(normalized); fingerprint = hashlib.sha256(content).hexdigest()
            target = self.path(symbol, timeframe); temp = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
            temp.write_bytes(content); os.replace(temp, target)
            missing_sessions: list[str] = []
            if timeframe == "1D":
                actual = {pd.Timestamp(value).date() for value in normalized["date"]}
                cursor, final = min(actual), max(actual)
                while cursor <= final:
                    if is_session(cursor) and cursor not in actual: missing_sessions.append(cursor.isoformat())
                    cursor += timedelta(days=1)
            manifest = {"schema_version": 1, "symbol": symbol.upper(), "timeframe": timeframe,
                        "provider": provenance.get("provider") or provenance.get("source"),
                        "contract": provenance.get("contract"), "exchange_timezone": provenance.get("exchange_timezone", "America/New_York"),
                        "rth_policy": provenance.get("rth_policy", "RTH"), "adjustment_policy": provenance.get("adjustment_policy", "SOURCE_AS_STORED"),
                        "downloaded_at": datetime.now(timezone.utc).isoformat(), "last_completed_session": last_completed_session,
                        "start": normalized["date"].iloc[0].isoformat(), "end": normalized["date"].iloc[-1].isoformat(),
                        "bars": len(normalized), "fingerprint": fingerprint, "path": str(target), "provenance": provenance,
                        "coverage_complete": not missing_sessions, "missing_sessions": missing_sessions,
                        "quality_flags": (["MISSING_EXPECTED_SESSIONS"] if missing_sessions else [])}
            mpath = self.manifest_path(symbol, timeframe); mtemp = mpath.with_name(f"{mpath.name}.{uuid4().hex}.tmp")
            mtemp.write_text(json.dumps(manifest, sort_keys=True, default=str), encoding="utf-8"); os.replace(mtemp, mpath)
            return manifest
