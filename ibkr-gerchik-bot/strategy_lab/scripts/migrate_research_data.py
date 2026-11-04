"""Non-destructive one-time copy of valid integrated research artifacts."""
from __future__ import annotations

import shutil
import json
from pathlib import Path

from strategy_lab.app.config import StrategyLabConfig
from strategy_lab.core.snapshots import DatasetSnapshotStore


def main() -> int:
    config = StrategyLabConfig.from_env()
    source = Path(__file__).resolve().parents[2] / "memory" / "strategy_lab_research_cache"
    if not source.exists():
        print("SOURCE_RESEARCH_CACHE_UNAVAILABLE")
        return 1
    valid = [item["snapshot_id"] for item in DatasetSnapshotStore(source).list() if item.get("snapshot_id") and item.get("status") != "CORRUPTED"]
    for relative in ("mutable", "frozen"):
        src, dst = source / relative, config.data_root / relative
        if src.exists(): shutil.copytree(src, dst, dirs_exist_ok=True)
    for manifest_path in (config.data_root / "frozen" / "snapshots").glob("SNAP-*.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["storage_location"] = str(manifest_path)
            manifest_path.write_text(json.dumps(manifest, sort_keys=True, default=str), encoding="utf-8")
        except (OSError, ValueError):
            pass
    print({"status": "MIGRATED_RESEARCH_ONLY", "snapshots": len(valid), "target": str(config.data_root)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

