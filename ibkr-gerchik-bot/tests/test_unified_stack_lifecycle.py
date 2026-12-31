from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import dashboard_react.server as dashboard_server


ROOT = Path(__file__).resolve().parents[1]


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8-sig")


def test_start_launcher_contains_complete_stack_in_required_order():
    text = _text("run_react_dashboard.cmd")
    positions = [
        text.index("run_market_data_collector.cmd"),
        text.index("run_execute_worker.cmd"),
        text.index("run_crypto_worker.cmd"),
        text.index("run_autonomous_stock_worker.cmd"),
        text.index("run_dashboard_api.cmd"),
    ]
    assert positions == sorted(positions)
    assert "autonomous stock worker" in text.lower()
    assert "report_autonomous_stock_worker_start.py" in text
    assert "call \"%~dp0run_dashboard_api.cmd\"" in text
    assert "run_execute_worker.cmd" in text


def test_dashboard_launcher_tracks_listener_and_wrapper_pids_without_fallback():
    text = _text("run_dashboard_api.cmd")
    assert "dashboard_api.wrapper.pid" in text
    assert "dashboard_api.launcher.pid" in text
    assert "netstat -ano" in text
    assert "LISTENER_PID" in text
    assert "dashboard_api.server:app" not in text
    assert "dashboard_react.server:app" in text


def test_dashboard_lifecycle_isolated_refresh_is_port_and_identity_scoped():
    text = _text("scripts/dashboard_api_lifecycle.ps1")
    assert "dashboard_api.wrapper.pid" in text
    assert "Get-DashboardWrapper" in text
    assert "dashboard_react\\.server:app" in text
    assert "--port\\s+8550" in text
    assert "Dashboard listener did not stop" in text


def test_stop_script_has_exact_worker_signal_and_required_shutdown_order():
    text = _text("run_dashboard_stop_services.ps1")
    assert "autonomous_stock_worker.stop" in text
    assert "src.jobs.autonomous_stock_worker" in text
    assert "ngrok" in text
    assert text.index("Signal-AutonomousWorker") < text.index("--job execute_requests")
    assert text.index("--job execute_requests") < text.index("--job market_data")
    assert text.index("--job market_data") < text.index("src.crypto.main --job worker")
    assert text.index("src.crypto.main --job worker") < text.index("dashboard API port 8550")
    assert "Stop-Process -Id" in text
    assert "dashboard_api.wrapper.pid" in _text("scripts/dashboard_api_lifecycle.ps1")
    assert "Get-OwnedDashboardWrapper" in text
    assert "detached dashboard wrapper" in text
    assert "dashboard_api.pid" in text


def test_hard_reset_reuses_complete_stack_and_documents_protection():
    hard_reset = _text("run_dashboard_hard_reset.cmd")
    dashboard = _text("dashboard_react/index.html")
    assert "run_react_dashboard.cmd" in hard_reset
    assert "autonomous stock worker" in hard_reset.lower()
    assert "protective brackets" in dashboard.lower()


def test_logout_uses_fixed_stop_script_without_arbitrary_command_input():
    server = _text("dashboard_react/server.py")
    dashboard = _text("dashboard_react/index.html")
    assert '@app.post("/api/system/logout")' in server
    assert 'ROOT / "stop_react_dashboard.cmd"' in server
    assert '["cmd", "/c", str(stop_script), "--no-pause"]' in server
    assert "request" not in server[server.index('@app.post("/api/system/logout")'):server.index('@app.post("/api/system/fetch-ibkr-candles")')]
    assert "`${API}/system/logout`" in dashboard
    assert "window.close()" in dashboard
    assert "about:blank" in dashboard
    assert dashboard.index("Settings") < dashboard.index("Logout")


def test_logout_endpoint_only_launches_the_fixed_stop_script():
    expected_script = dashboard_server.ROOT / "stop_react_dashboard.cmd"
    with patch.object(dashboard_server.subprocess, "Popen") as popen:
        payload = dashboard_server.api_system_logout()

    assert payload["ok"] is True
    args, kwargs = popen.call_args
    assert args[0] == ["cmd", "/c", str(expected_script), "--no-pause"]
    assert kwargs["cwd"] == str(dashboard_server.ROOT)
    assert kwargs["stdin"] is dashboard_server.subprocess.DEVNULL
    assert kwargs["stdout"] is dashboard_server.subprocess.DEVNULL
    assert kwargs["stderr"] is dashboard_server.subprocess.DEVNULL


def test_dashboard_service_contract_exposes_worker_fields_without_account_id():
    server = _text("dashboard_react/server.py")
    for field in (
        "autonomous_stock_worker",
        "current_session",
        "llm_mode",
        "provider_status",
        "broker_status",
        "account_status",
        "allowlist_status",
        "broker_positions_readable",
        "broker_open_orders_readable",
        "broker_executions_readable",
        "autonomous_entry_enabled",
        "blocked_reason",
        "last_preflight_at",
    ):
        assert field in server
    assert "account_id" not in server[server.index("def _autonomous_stock_worker_status"):server.index("def api_services")]


def test_trade_desk_uses_proposal_identity_and_fail_closed_ready_gate():
    dashboard = _text("dashboard_react/index.html")
    assert "uniqueTradeDeskProposals" in dashboard
    assert "proposal.proposal_id" in dashboard
    assert "readyTransitionCheck" in dashboard
    assert "SIGNAL_NOT_CURRENTLY_READY" in dashboard
    assert "MANUAL OVERRIDE" in dashboard


def test_trade_desk_blocked_ready_action_is_human_acknowledgement_only():
    dashboard = _text("dashboard_react/index.html")
    backend = _text("src/decision/ai_trade_desk.py")

    assert "HUMAN_REVIEWED_BLOCKED" in dashboard
    assert "MARK HUMAN REVIEWED" in dashboard
    assert "EXECUTION REMAINS BLOCKED" in dashboard
    assert "KEEP UNDER REVIEW" in dashboard
    assert "HUMAN_REVIEWED_BLOCKED" in backend
    assert '"execution_eligibility": "BLOCKED"' in backend
    assert '"HUMAN_REVIEWED_BLOCKED": {"UNDER_REVIEW", "SUBMITTED", "INVALIDATED", "REJECTED"}' in backend
    assert "{id:'UNDER_REVIEW',statuses:['UNDER_REVIEW']" in dashboard
    assert "{id:'READY',statuses:['READY','HUMAN_REVIEWED_BLOCKED']" in dashboard


def test_trade_desk_place_uses_two_step_ready_lane_proposal_flow():
    dashboard = _text("dashboard_react/index.html")
    server = _text("dashboard_react/server.py")

    assert "Confirm AI Trade Desk Manual Order" in dashboard
    assert "const tradeDeskPlaceEligible = proposal => !proposal?.order_lifecycle?.state && ['READY','HUMAN_REVIEWED_BLOCKED'].includes(proposal?.status);" in dashboard
    assert "deskApi+'/proposals/'+proposal.proposal_id+'/place'" in dashboard
    assert "confirmed:true" in dashboard
    assert "acknowledge_blocked_signal:proposal.status==='HUMAN_REVIEWED_BLOCKED'" in dashboard
    assert "MANUAL LIFECYCLE OVERRIDE" in dashboard
    assert '@app.post("/api/ai-trade-desk/proposals/{proposal_id}/place")' in server
    assert 'proposal["status"] not in {"READY", "HUMAN_REVIEWED_BLOCKED"}' in server
    assert 'body.get("acknowledge_blocked_signal") is not True' in server
    assert "ready_transition_check(proposal)" in server


def test_trade_desk_cards_expose_existing_review_and_reject_actions():
    dashboard = _text("dashboard_react/index.html")

    assert "const TradeDeskCard = ({proposal,onOpen,onPlace,onStartReview,onReject," in dashboard
    assert "START REVIEW" in dashboard
    assert "REJECT" in dashboard
    assert "onStartReview(proposal)" in dashboard
    assert "onReject(proposal)" in dashboard
    assert "const startReview = proposal => transition(proposal.proposal_id,'UNDER_REVIEW'" in dashboard
    assert "Kanban card." in dashboard
    assert "onClick={event=>{event.stopPropagation();onStartReview(proposal);}}" in dashboard
    assert "onClick={event=>{event.stopPropagation();onReject(proposal);}}" in dashboard


def test_trade_desk_under_review_cards_expose_review_and_ready_actions():
    dashboard = _text("dashboard_react/index.html")

    assert "onRunReview,onMarkReady" in dashboard
    assert "const showReviewActions = !proposal.order_lifecycle?.state && (inReadyColumn || proposal.status === 'UNDER_REVIEW');" in dashboard
    assert "showReviewActions&&<><button" in dashboard
    assert ">RUN AI REVIEW</button>" in dashboard
    assert ">MARK READY</button>" in dashboard
    assert "const runAiReviewForCard = async proposal" in dashboard
    assert "const requestReadyForProposal = proposal =>" in dashboard
    assert "Human marked the current source-verified setup READY from the Kanban card." in dashboard


def test_trade_desk_archives_only_after_worker_submission():
    backend = _text("src/jobs/execute_requests.py")
    store = _text("src/decision/ai_trade_desk.py")
    dashboard = _text("dashboard_react/index.html")

    assert "if outcome.get(\"status\") == oq.DONE and request.get(\"proposal_id\")" in backend
    assert 'store.transition(\n            proposal_id,\n            "SUBMITTED"' in backend
    assert '"SUBMITTED", "INVALIDATED", "REJECTED"' in store
    assert "waitForPlacedOrder" in dashboard
    assert "SHOW HISTORICAL" in dashboard
    assert "id:'HISTORICAL',statuses:['HISTORICAL','APPROVED','SUBMITTED','FILLED','CANCELLED','EXPIRED','REJECTED']" in dashboard


def test_trade_desk_ready_lane_hides_human_reviewed_blocked_card_badge():
    dashboard = _text("dashboard_react/index.html")

    assert "const showWorkflowBadge = workflowState!=='HUMAN_REVIEWED_BLOCKED';" in dashboard
    assert "{showWorkflowBadge&&<span" in dashboard
    assert "<Pill text={detailWorkflowState} color={deskStatusColor(detailWorkflowState)}/>" in dashboard


def test_trade_desk_detail_supports_previous_next_navigation():
    dashboard = _text("dashboard_react/index.html")

    assert "const detailIndex = selected ? filtered.findIndex(p => p.proposal_id === selected) : -1;" in dashboard
    assert "const navigateDetail = delta =>" in dashboard
    assert "← PREVIOUS" in dashboard
    assert "NEXT →" in dashboard


def test_trade_desk_invalidated_lane_has_bulk_reject_guard():
    dashboard = _text("dashboard_react/index.html")

    assert "REJECT ALL" in dashboard
    assert "Rejected cards move to Historical" in dashboard
    assert "No INVALIDATED cards are visible with the current filter." in dashboard
    assert "disabled={busy||scanBusy||reviewing}" in dashboard


def test_startup_report_is_read_only_and_requires_heartbeat_lock_ownership():
    report = _text("scripts/report_autonomous_stock_worker_start.py")
    assert "autonomous_stock_worker.json" in report
    assert "autonomous_stock_worker.lock" in report
    assert "os.kill" in report
    assert "IBKRClient" not in report
