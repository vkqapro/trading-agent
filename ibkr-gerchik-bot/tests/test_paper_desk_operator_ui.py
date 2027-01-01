"""Offline checks for the cache-only operator view. Browser fixtures never contact TWS."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from src.paper_desk.monitor import home, view


def test_monthly_source_is_the_replay_baseline(tmp_path):
    baseline = {"2026-11": {"net": None, "observed": 400, "missing": ["2026-11-02"]}}
    path = tmp_path / "monthly.json"
    path.write_text(json.dumps({"reports": {"replay": {"baseline": baseline}, "other": {}}}))
    assert view(tmp_path)["monthly"] == baseline
    path.write_text('{"reports": {}}')
    assert view(tmp_path)["monthly"] is None
    assert "monthly" in view(tmp_path)["errors"]


def chromium():
    for exe in (os.environ.get("CHROME_BIN"), shutil.which("chromium"), shutil.which("google-chrome"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe"):
        if exe and Path(exe).is_file():
            return exe
    pytest.skip("Chromium not installed")


@pytest.mark.parametrize("verified", [False, True])
def test_offline_evidence_states(tmp_path, verified):
    exe = chromium()
    page = home().body.decode()
    worker = {"status": "Blocked: data unavailable", "at": "2026-11-30T15:58:00-05:00", "stale": True,
              "day": {"held": 1200, "remaining": 48800, "rows": [{"state": "PENDING", "symbol": "TEST"}]}}
    data = {"worker": worker, "errors": [], "monthly": {
        "2026-11": {"net": None, "observed": 1234, "missing": ["2026-11-03"]},
        "2026-10": {"net": -5000, "observed": -5000, "missing": []}}}
    data["preflight"] = {"at": worker["at"], "stale": True, "port": 7497,
                          "calendar": "no session on desk calendar", "not_tested": ["order acceptance"],
                          "broker": {"failure": "local connection", "account_pin": "not checked",
                                     "funds": "unverified"}, "local": {"ledger": "missing", "halt": False}}
    if verified:
        close = {"date": "2026-11-30", "verified_at": "2026-11-30T16:01:00-05:00", "net": 4234}
        data["paper_scorecard"] = dict(current=close, latest=close, verified_sessions=1, traded_sessions=1,
                                      positive_sessions=1, errors=[], months={"2026-11": {
                                          "observed": 4234, "observed_sessions": 1,
                                          "net": None, "missing": ["2026-11-03"]}})
    # Exercise the live renderer, but replace polling with a local fixture.
    page = page.replace("else poll();", "else update(" + json.dumps(data) + ");")
    path = tmp_path / "desk.html"
    path.write_text(page, encoding="utf-8")
    result = subprocess.run([exe, "--headless", "--disable-gpu", "--disable-background-networking",
                             "--user-data-dir=" + str(tmp_path / "profile"), "--dump-dom", path.as_uri()],
                            capture_output=True, timeout=30, check=True)
    dom = result.stdout.decode().split("<script>")[0]
    evidence = ("Verified at close · 2026-11-30", "$42.34", "1 unverified sessions") if verified else (
        "Unverified · Stale worker report · Blocked: data unavailable", "1 unresolved local order", "$12.00 reserved")
    for text in (*evidence, "$488.00", "Unscored", "1 missing", "$250.00 below threshold",
                 "Paper connection preflight", "Not verified: local connection", "Not tested: order acceptance"):
        assert text in dom
