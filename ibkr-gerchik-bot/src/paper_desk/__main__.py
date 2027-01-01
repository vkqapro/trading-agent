"""Read-only tools by default. Only the explicit, date-scoped paper command can submit."""

import argparse
import json
from pathlib import Path

from .market import STATE
from .engine import SLEEVE_DOLLARS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("serve", help="Start read-only local monitor")
    commands.add_parser("replay", help="Replay existing five-minute bars without TWS")
    shadow = commands.add_parser("shadow", help="Observe the local cache only; no orders or TWS")
    shadow.add_argument("--watch", action="store_true", help="Keep observing until Ctrl+C")
    commands.add_parser("halt", help="Tell the active paper worker to drain and stop")
    paper = commands.add_parser("paper", help="Run one authorized IBKR Paper session")
    paper.add_argument("--session", required=True, metavar="YYYY-MM-DD")
    paper.add_argument("--capital", type=int, choices=SLEEVE_DOLLARS, default=10_000, help="Paper sleeve in USD")
    paper.add_argument("--accept-experimental-losses", action="store_true", required=True)
    scan = commands.add_parser(
        "lp-prb-scan",
        help="Nightly LP/PRB plan scan (read-only: records PLANNED rows, no TWS, no orders)",
    )
    scan.add_argument("--scan-date", metavar="YYYY-MM-DD", default=None,
                      help="Signal session to scan (default: latest completed session)")
    lp = commands.add_parser(
        "lp-prb-paper",
        help="Run one authorized LP/PRB IBKR Paper session (bracket orders on the paper account)",
    )
    lp.add_argument("--session", required=True, metavar="YYYY-MM-DD")
    lp.add_argument("--accept-experimental-losses", action="store_true", required=True)
    args = parser.parse_args()
    if args.cmd == "serve":
        import uvicorn

        uvicorn.run("src.paper_desk.monitor:app", host="127.0.0.1", port=8558, access_log=False)
    elif args.cmd == "replay":
        from .replay import replay

        report = replay()
        print(json.dumps(report["summary"]))
        page = Path(__file__).with_name("index.html").read_text(encoding="utf-8")
        data = json.dumps({"replay": report, "worker": None, "errors": []}).replace("<", r"\u003c")
        (STATE / "report.html").write_text(page.replace("/*SNAPSHOT*/null", data), encoding="utf-8")
    elif args.cmd == "shadow":
        from .shadow import run as observe

        observe(args.watch)
    elif args.cmd == "halt":
        STATE.mkdir(parents=True, exist_ok=True)
        (STATE / "HALT").touch()
        print(
            "Halt requested. Confirm cancellations and flat positions in TWS. Do not stop the worker yet."
        )
    elif args.cmd == "paper":
        from .runner import run
        from .ledger import Blocked

        try:
            run(args.session, capital=args.capital * 100)
        except Blocked as exc:
            parser.exit(1, f"Blocked: {exc}\n")
    elif args.cmd == "lp-prb-scan":
        from .lp_prb import run_scan

        summary = run_scan(args.scan_date)
        print(json.dumps({k: summary[k] for k in
                          ("scan_date", "entry_date", "planned", "symbols_scanned",
                           "symbols_skipped_unpinned")}))
        if summary["errors"]:
            print(f"Detector errors: {len(summary['errors'])} (see lp-prb-scan.json)", flush=True)
    elif args.cmd == "lp-prb-paper":
        from .lp_prb import run_session
        from .ledger import Blocked

        try:
            run_session(args.session)
        except Blocked as exc:
            parser.exit(1, f"Blocked: {exc}\n")


if __name__ == "__main__":
    main()
