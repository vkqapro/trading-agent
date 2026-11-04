"""Load each Python/OpenSSL dependency directly without importing ssl."""
from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path


def main() -> int:
    base = Path(sys.base_prefix)
    dll = base / "DLLs"
    candidates = [
        dll / "libcrypto-3.dll",
        dll / "libssl-3.dll",
        dll / "_hashlib.pyd",
        dll / "_ssl.pyd",
    ]
    rows = []
    for path in candidates:
        row = {"path": str(path), "exists": path.exists()}
        if path.exists():
            try:
                ctypes.WinDLL(str(path))
                row["load"] = "OK"
            except Exception as exc:
                row["load"] = "FAILED"
                row["error_type"] = type(exc).__name__
                row["error"] = str(exc)
        rows.append(row)
    print(json.dumps({"executable": sys.executable, "base_prefix": sys.base_prefix, "dlls": rows}, indent=2))
    return 0 if all(row.get("load") == "OK" for row in rows if row["exists"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
