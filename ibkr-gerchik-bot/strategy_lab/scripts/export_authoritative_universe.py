from __future__ import annotations

import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "config" / "STOCK_SYMBOLS.csv"
OUT = ROOT / "strategy_lab" / "data" / "universe"
VERSION = "v1.7.2"
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")


def atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8", newline="")
    tmp.replace(path)


def main() -> int:
    rows = list(csv.DictReader(SOURCE.open("r", encoding="utf-8-sig", newline="")))
    seen: set[tuple[str, str, str, str]] = set()
    records: list[dict[str, object]] = []
    invalid: list[dict[str, object]] = []
    duplicates = 0
    for index, row in enumerate(rows, start=2):
        raw = str(row.get("symbol", "")).strip().upper()
        if not SYMBOL_RE.fullmatch(raw):
            invalid.append({"row": index, "symbol": raw, "reason": "MALFORMED_OR_EMPTY"})
            continue
        identity = (raw, "STK", "SMART", "USD")
        if identity in seen:
            duplicates += 1
            continue
        seen.add(identity)
        records.append({"symbol": raw, "security_type": "STK", "exchange": "SMART", "currency": "USD", "con_id": None,
                        "instrument_class": "STOCK", "source": "config/STOCK_SYMBOLS.csv", "source_loader": "src/symbol_universe.py::load_stock_symbols"})
    records.sort(key=lambda item: (str(item["symbol"]), str(item["security_type"]), str(item["exchange"]), str(item["currency"])))
    identity = {"manifest_version": VERSION, "source_file": "config/STOCK_SYMBOLS.csv", "source_loader": "src/symbol_universe.py::load_stock_symbols", "records": records}
    content_hash = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    exported_at = datetime.now(timezone.utc).isoformat()
    manifest = {**identity, "manifest_id": f"STOCK-UNIVERSE-{content_hash[:24]}", "content_hash": content_hash, "exported_at": exported_at,
                "scope": "AUTHORITATIVE_STATIC_CONFIGURED_STOCK_UNIVERSE", "confirmed": True, "counts": {"total_unique_instruments": len(records), "stocks": sum(item["instrument_class"] == "STOCK" for item in records), "etfs": 0, "other": 0, "duplicates_removed": duplicates, "invalid_rows": len(invalid)}}
    csv_lines = ["symbol,security_type,exchange,currency,con_id,instrument_class,source,source_loader"]
    csv_lines.extend(",".join("" if item[key] is None else str(item[key]) for key in ("symbol", "security_type", "exchange", "currency", "con_id", "instrument_class", "source", "source_loader")) for item in records)
    csv_content = "\n".join(csv_lines) + "\n"
    csv_hash = hashlib.sha256(csv_content.encode()).hexdigest()
    manifest["csv_sha256"] = csv_hash
    provenance = {"manifest_id": manifest["manifest_id"], "manifest_version": VERSION, "source_file": str(SOURCE), "source_loader": "src/symbol_universe.py::load_stock_symbols", "extraction_method": "static CSV parsing; no production imports, runtime execution, API, database, log, or broker access", "exported_at": exported_at, "source_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(), "manifest_sha256": content_hash, "csv_sha256": csv_hash, "counts": manifest["counts"], "invalid_rows": invalid, "authority_notes": ["Default production source is config/STOCK_SYMBOLS.csv.", "src/symbol_universe.py applies uppercase normalization, regex validation, and first-seen deduplication.", "The universe is current configured membership; no liquidity, price, exchange, or dynamic screen was applied during export."]}
    atomic_text(OUT / f"stock-universe-{VERSION}.json", json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    atomic_text(OUT / f"stock-universe-{VERSION}.csv", csv_content)
    atomic_text(OUT / f"stock-universe-{VERSION}.provenance.json", json.dumps(provenance, sort_keys=True, indent=2) + "\n")
    print(json.dumps({"manifest_id": manifest["manifest_id"], "content_hash": content_hash, "csv_sha256": csv_hash, "counts": manifest["counts"], "source_sha256": provenance["source_sha256"]}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
