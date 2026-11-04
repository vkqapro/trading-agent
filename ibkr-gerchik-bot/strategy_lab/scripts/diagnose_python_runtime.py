"""Fresh-process diagnostic for the standalone Strategy Lab Python runtime.

This script never imports the Strategy Lab application and never contacts IBKR.
It intentionally records each import failure independently so a broken `_ssl`
module does not hide hashlib, asyncio, eventkit, or ib_insync results.
"""
from __future__ import annotations

import importlib
import json
import os
import platform
import sys
import traceback


def probe(module: str) -> dict[str, object]:
    try:
        imported = importlib.import_module(module)
        result: dict[str, object] = {"ok": True}
        if module == "ssl":
            result["openssl_version"] = imported.OPENSSL_VERSION
        if module == "hashlib":
            result["openssl_sha256"] = imported.sha256(b"strategy-lab").hexdigest()
        if module == "ib_insync":
            from ib_insync import IB
            result["ib_connected"] = IB().isConnected()
        return result
    except Exception as exc:  # diagnostic output must preserve the exact failure
        return {
            "ok": False,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }


def main() -> int:
    payload = {
        "executable": sys.executable,
        "prefix": sys.prefix,
        "base_prefix": sys.base_prefix,
        "version": sys.version,
        "platform": platform.platform(),
        "environment": {name: os.environ.get(name) for name in (
            "PATH", "PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX",
        )},
        "sys_path": sys.path,
        "probes": {name: probe(name) for name in (
            "ssl", "hashlib", "asyncio", "eventkit", "ib_insync",
        )},
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0 if all(item["ok"] for item in payload["probes"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
