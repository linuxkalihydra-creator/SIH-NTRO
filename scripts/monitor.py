#!/usr/bin/env python3
"""Monitor Bitcoin traffic from the command line and print an alert for every new lead.

    # Watch a folder: every capture file (CSV, JSON, XML, optionally .gz) that appears in it, or grows, is analysed.
    uv run python scripts/monitor.py --folder data/inbox --baseline data/synthetic/transactions.csv --seeds data/synthetic/seed_wallets.txt

    # Play a stored capture back in time order: the first quarter as history, the rest in ten arrivals.
    uv run python scripts/monitor.py --replay data/synthetic/transactions.csv --seeds data/synthetic/seed_wallets.txt

    # Measure it on a synthetic capture: are the alerts right, and how soon after a structure is complete do they come?
    uv run python scripts/monitor.py --replay data/synthetic/transactions.csv --seeds ... --truth data/synthetic/ground_truth.json

The dashboard offers the same (button "Monitor"). Everything runs offline.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.monitoring.monitor import LEVELS, Monitor  # noqa: E402
from backend.monitoring.sources import FolderSource, ReplaySource  # noqa: E402


def line(alert: dict[str, Any]) -> str:
    size = f" ({alert['wallets']} wallets)" if alert["wallets"] > 1 else ""
    place = f" from {alert['ip']} {alert['country']}".rstrip() if alert["ip"] else ""
    return (f"  [{alert['kind']:11s}] {alert['level']:8s} {alert['risk_score']:5.1f}  confidence {alert['confidence']:4.0%}  "
            f"{alert['focus_id'][:42]}{size}{place}\n{'':16s}{alert['title']}")


def measure(alerts: list[dict[str, Any]], truth: dict[str, Any], arrived: dict[str, int], flagged: dict[str, int], records: dict[str, dict[str, Any]]) -> str:
    """Alerts against the ground truth of a synthetic capture.

    ``arrived``: transaction -> number of the arrival that brought it. ``flagged``: wallet -> arrival at which it became a lead;
    1 is the history, and every later one was alerted, alone or with the operation it belongs to.
    """
    labels = truth["wallets"]
    judged = [alert for alert in alerts if alert["focus_type"] == "wallet" and alert["kind"] != "watchlist"]
    right = [alert for alert in judged if labels[alert["focus_id"]]["illicit"] or labels[alert["focus_id"]].get("cashout_for")]
    lines = [f"Alerts about wallets: {len(judged)}, of which right: {len(right)} ({len(right) / max(len(judged), 1):.1%})"]
    delays, known, missed = [], 0, 0
    for structure in truth["patterns"]:
        if structure["type"] == "coinjoin":  # mixing is not illicit by itself
            continue
        complete = max(arrived.get(txid, 0) for txid in structure["txids"])
        if complete <= 1:  # it was over before monitoring began
            continue
        spenders = {address for txid in structure["txids"] for address in records[txid]["input_addresses"]}
        first = min((flagged[address] for address in spenders if address in flagged), default=None)
        if first is None:
            missed += 1
        elif first == 1:
            known += 1
        else:
            delays.append(first - complete)
    if delays or known or missed:
        lines.append(f"Laundering structures completed while monitoring: {len(delays) + known + missed}. Alerted: {len(delays)}. "
                     f"Under way in the history and flagged there: {known}. Missed: {missed}")
    if delays:
        lines.append(f"Alerted no later than the arrival that completed them: {sum(delay <= 0 for delay in delays)}; median delay {median(delays):+.0f} arrivals")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--folder", help="Watch this folder for capture files.")
    where.add_argument("--replay", help="Play this capture back in time order.")
    parser.add_argument("--baseline", help="With --folder: a capture that shows normal traffic; its leads are not alerted.")
    parser.add_argument("--seeds", help="File with known illicit wallets, one per line. Those not in the traffic yet alert when they appear.")
    parser.add_argument("--level", default="HIGH", choices=LEVELS[1:], help="Alert from this risk level on.")
    parser.add_argument("--history", type=float, default=0.25, help="With --replay: share of the capture's time span treated as history.")
    parser.add_argument("--batches", type=int, default=10, help="With --replay: number of arrivals after the history.")
    parser.add_argument("--interval", type=float, default=0.0, help="With --replay: seconds between arrivals.")
    parser.add_argument("--truth", help="With --replay: ground_truth.json of a synthetic capture; measures the alerts.")
    parser.add_argument("--output", help="Keep the rows, the alerts (alerts.jsonl) and the state in this folder.")
    args = parser.parse_args()

    seeds = Path(args.seeds).read_text(encoding="utf-8").split() if args.seeds else []
    if args.output:
        Path(args.output).mkdir(parents=True, exist_ok=True)
    if args.folder:
        Path(args.folder).mkdir(parents=True, exist_ok=True)
    source = FolderSource(args.folder) if args.folder else ReplaySource(args.replay, args.history, args.batches, args.interval)
    monitor = Monitor(source, directory=args.output, seeds=seeds, baseline=args.baseline, threshold=args.level)
    arrived: dict[str, int] = {}
    flagged: dict[str, int] = {}

    def note(alerts: list[dict[str, Any]]) -> None:
        for txid in monitor.builder.records:
            arrived.setdefault(txid, monitor.batches)
        for address in monitor.book.known:
            flagged.setdefault(address, monitor.batches)
        status = monitor.status()
        last = status["arrivals"][-1]
        print(f"\n{last['name']}: {last.get('new_transactions', 0):,} new transactions ({status['transactions']:,} in all), "
              f"{len(alerts)} alerts, {status['analysis_seconds']:.1f} s" + (f"  PROBLEM: {last['problem']}" if last["problem"] else ""), flush=True)
        for alert in alerts:
            print(line(alert), flush=True)

    try:
        monitor.prepare()
        if monitor.arrivals:
            note([])
        while not source.exhausted:
            before = monitor.batches
            alerts = monitor.step()
            if monitor.batches > before:
                note(alerts)
            elif not source.exhausted:
                monitor._stop.wait(min(source.seconds_to_next() or 2.0, 2.0))
    except KeyboardInterrupt:
        print("\nStopped.")
    if args.truth:
        print("\n" + measure(monitor.alerts, json.loads(Path(args.truth).read_text(encoding="utf-8")), arrived, flagged, monitor.builder.records))


if __name__ == "__main__":
    main()
