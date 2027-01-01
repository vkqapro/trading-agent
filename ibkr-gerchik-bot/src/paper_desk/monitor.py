"""Cache-only dashboard. Never import broker, config, worker or execution modules here."""

from datetime import datetime
import json
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from .engine import ET
from .market import STATE
from .services import services_health
from .session_evidence import scorecard

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def view(directory):
    result: dict = dict(read_only=True, worker=None, shadow=None, replay=None, errors=[])
    result["paper_scorecard"] = scorecard(directory, datetime.now(ET))
    for name in ("replay", "worker", "shadow", "direct", "direct-probe", "monthly", "preflight",
                 "lp-prb", "lp-prb-scan"):
        result[name] = None
        try:
            data = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
            if name in ("worker", "shadow", "direct", "lp-prb"):
                age = (datetime.now(ET) - datetime.fromisoformat(data["at"])).total_seconds()
                data["stale"] = not 0 <= age < (390 if name == "direct" else 90)
            if name == "preflight":
                if data["source"] != "paper-preflight-v1" or data["read_only"] is not True:
                    raise ValueError("Invalid preflight evidence")
                age = (datetime.now(ET) - datetime.fromisoformat(data["at"])).total_seconds()
                data["stale"] = not 0 <= age < 90
            if name == "monthly":
                # Keep the named historical baseline separate from worker P&L.
                data = data["reports"]["replay"]["baseline"]
                if not isinstance(data, dict):
                    raise ValueError("Invalid replay monthly summary")
            result[name] = data
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError):
            result["errors"].append(name)
    try:
        result["services"] = services_health()
    except Exception:  # health checks must never take the dashboard down
        result["services"] = None
    return result


@app.get("/")
def home():
    return HTMLResponse(
        Path(__file__).with_name("index.html").read_text(encoding="utf-8"),
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/desk")
def status():
    return JSONResponse(view(STATE), headers={"Cache-Control": "no-store"})
