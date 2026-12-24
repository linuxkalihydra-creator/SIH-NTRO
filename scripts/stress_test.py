#!/usr/bin/env python3
"""Test the detectors on captures they were not designed around.

``generate_dataset.py`` simulates a whole economy, and the detectors were developed
against it. That alone proves little: a system can do well on its own test data and
fail on the first file somebody else brings. This script is the second opinion. It
shares no code with the main generator and makes the kind of file another team would
make: plain random traffic with a few laundering structures and outliers hidden in it.

Three kinds of background traffic, because each breaks different assumptions:

* ``unique`` - every address is used once (nothing can be grouped);
* ``pool``   - payments between a small set of wallets picked at random, so unrelated
  wallets keep being spent together (common-input ownership does not hold);
* ``utxo``   - people with several coins who pay each other and send change to new
  addresses (honest wallets that look a little like peeling chains). Their address types
  are drawn at random, so a clue that works on real wallets misleads here.

Into each, structures of several sizes are planted: peeling chains of 3 to 12 hops,
fan-out/fan-in layering with 3 to 10 branches, CoinJoins of 3 to 10 participants,
pass-through (mule) wallets, and one-off transfers of extreme value. For each size the
report says how many were found and how they were ranked; for the background it says
how much was flagged by mistake.

Honest business that *resembles* laundering is planted as well, because that is where a
detector is most easily fooled: a payroll in equal amounts, an exchange paying out a batch,
a merchant sweeping its receipts, a payment processor forwarding every invoice within
minutes, and somebody who makes four purchases in a day from the change of the last one.

    uv run python scripts/stress_test.py
    uv run python scripts/stress_test.py --seeds 1 2 3 4 5 --json stress.json
    uv run python scripts/stress_test.py --write data/stress      # keep the captures as CSV with their ground truth
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import multiprocessing
import os
import random
import sys
import warnings
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

START = datetime(2026, 9, 1, tzinfo=timezone.utc)
DAYS = 30
FEE = 0.0001
BACKGROUNDS = ("unique", "pool", "utxo")
FIELDS = ("timestamp", "src_ip", "dst_ip", "src_port", "dst_port", "txid", "input_addresses", "output_addresses",
          "input_amounts", "output_amounts", "geo_country", "asn")
PEEL_HOPS = (3, 4, 5, 7, 12)
LAYER_BRANCHES = (3, 4, 6, 10)
COINJOIN_SIZES = (3, 4, 5, 8, 10)
LOOKALIKES = {"payroll": "Payroll: equal salaries paid from several coins", "batch_payout": "Exchange paying out a batch of withdrawals",
              "sweep": "Merchant sweeping 40 receipts into one address", "processor": "Payment processor forwarding 12 invoices within minutes",
              "shopping": "Four purchases in a day, each from the change of the last"}
FIRST_OCTETS = (5, 23, 45, 49, 62, 77, 81, 91, 103, 117, 142, 157, 185, 203)


class Capture:
    """Rows of one synthetic capture plus the structures hidden in it."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.rows: list[dict[str, Any]] = []
        self.planted: list[dict[str, Any]] = []

    # ── primitives ──────────────────────────────────────────────────────────
    def address(self, kind: str | None = None) -> str:
        return (kind or self.rng.choice(("1", "3", "bc1q"))) + "".join(self.rng.choice("abcdefghjkmnpqrstuvwxyz023456789") for _ in range(33))

    def ip(self) -> str:
        return f"{self.rng.choice(FIRST_OCTETS)}.{self.rng.randrange(256)}.{self.rng.randrange(256)}.{self.rng.randrange(1, 255)}"

    def when(self, margin_days: float = 0.0) -> datetime:
        return START + timedelta(seconds=self.rng.uniform(0, (DAYS - margin_days) * 86400))

    def pay(self, when: datetime, inputs: list[tuple[str, float]], outputs: list[tuple[str, float]], ip: str | None = None, port: int = 8333) -> str:
        rng = self.rng
        txid = hashlib.sha256(f"{len(self.rows)}|{rng.random()}".encode()).hexdigest()
        self.rows.append({
            "timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "src_ip": ip or self.ip(), "dst_ip": self.ip(), "src_port": rng.randrange(1024, 65535),
            "dst_port": port, "txid": txid, "input_addresses": [a for a, _ in inputs], "output_addresses": [a for a, _ in outputs],
            "input_amounts": [round(v, 8) for _, v in inputs], "output_amounts": [round(v, 8) for _, v in outputs],
            "geo_country": rng.choice(("US", "IN", "DE", "RU", "NL", "CN")), "asn": rng.choice((15169, 16509, 24940, 14061, 9498)),
        })
        return txid

    def amount(self) -> float:
        return max(0.001, self.rng.lognormvariate(-1.0, 1.3))

    # ── background traffic ──────────────────────────────────────────────────
    def background(self, kind: str, count: int) -> None:
        if kind == "utxo":
            self._utxo_wallets(count)
            return
        rng = self.rng
        pool = [self.address() for _ in range(max(50, count // 5))] if kind == "pool" else None
        pick = (lambda: rng.choice(pool)) if pool else self.address
        for _ in range(count):
            inputs, outputs, total = rng.choice((1, 1, 1, 2, 3)), rng.choice((1, 2, 2, 2, 3)), self.amount()
            shares = [rng.random() + 0.05 for _ in range(outputs)]
            self.pay(self.when(), [(pick(), total / inputs) for _ in range(inputs)],
                     [(pick(), (total - FEE) * share / sum(shares)) for share in shares], port=rng.choice((8333,) * 9 + (9001,)))

    def _utxo_wallets(self, count: int) -> None:
        """People holding several coins: each payment spends whole coins and returns the change to a new address."""
        rng = self.rng
        people = [{"coins": [(self.address(), self.amount() * 3) for _ in range(rng.randint(1, 4))], "ip": self.ip()} for _ in range(max(40, count // 6))]
        for when in sorted(self.when() for _ in range(count)):
            payer, payee = rng.sample(people, 2)
            payer["coins"].sort(key=lambda coin: -coin[1])
            spend = [payer["coins"].pop(0) for _ in range(min(len(payer["coins"]), rng.choice((1, 1, 2))))]
            total = sum(value for _, value in spend)
            if total < 0.01:
                payer["coins"].extend([*spend, (self.address(), self.amount() * 3)])  # topped up outside the capture
                continue
            paid = total * rng.uniform(0.05, 0.9)
            receive, change = self.address(), self.address()
            self.pay(when, spend, [(receive, paid), (change, total - paid - FEE)], payer["ip"])
            payee["coins"].append((receive, paid))
            payer["coins"].append((change, total - paid - FEE))

    # ── planted structures ──────────────────────────────────────────────────
    def plant(self, kind: str, size: int, txids: list[str], wallets: list[str], funding: list[str] | None = None) -> None:
        """``funding`` lists transactions that pay into the structure: part of the story, not of the structure."""
        self.planted.append({"type": kind, "size": size, "txids": txids, "wallets": wallets, "funding": funding or []})

    def peeling_chain(self, hops: int) -> None:
        rng, when, ip = self.rng, self.when(4), self.ip()
        holder, balance, share = self.address(), rng.uniform(20, 120), rng.uniform(0.03, 0.15)
        txids, wallets = [], []
        for _ in range(hops):
            remainder, peel = self.address(), balance * share * rng.uniform(0.7, 1.3)
            txids.append(self.pay(when, [(holder, balance)], [(self.address(), peel), (remainder, balance - peel - FEE)], ip))
            wallets.append(holder)
            holder, balance, when = remainder, balance - peel - FEE, when + timedelta(minutes=rng.uniform(8, 90))
        self.plant("peeling_chain", hops, txids, wallets)

    def layering(self, branches: int) -> None:
        rng, when, ip = self.rng, self.when(4), self.ip()
        source, sink, total = self.address(), self.address(), rng.uniform(30, 120)
        shares = [rng.uniform(0.7, 1.3) for _ in range(branches)]
        legs = [(self.address(), total * share / sum(shares)) for share in shares]
        txids = [self.pay(when, [(source, total + FEE)], legs, ip)]
        for leg, value in legs:
            txids.append(self.pay(when + timedelta(hours=rng.uniform(0.3, 20)), [(leg, value)], [(sink, value - FEE)], ip))
        self.plant("layering", branches, txids, [source, sink, *(leg for leg, _ in legs)])

    def coinjoin(self, participants: int) -> None:
        rng, denomination = self.rng, self.rng.choice((0.1, 0.5, 1.0))
        inputs = [(self.address(), denomination * rng.uniform(1.05, 1.8)) for _ in range(participants)]
        outputs = [(self.address(), denomination) for _ in range(participants)] + [(self.address(), value - denomination - FEE) for _, value in inputs]
        rng.shuffle(outputs)
        self.plant("coinjoin", participants, [self.pay(self.when(), inputs, outputs)], [address for address, _ in inputs])

    def mule(self, receipts: int) -> None:
        rng, ip, wallet, when = self.rng, self.ip(), self.address(), self.when(6)
        txids, funding = [], []
        for _ in range(receipts):
            value = rng.uniform(1, 15)
            funding.append(self.pay(when, [(self.address(), value + FEE)], [(wallet, value)]))
            txids.append(self.pay(when + timedelta(minutes=rng.uniform(2, 20)), [(wallet, value)], [(self.address(), value - FEE)], ip))
            when += timedelta(hours=rng.uniform(10, 40))
        self.plant("rapid_passthrough", receipts, txids, [wallet], funding)

    def outlier(self, multiple: int) -> None:
        """One transfer far above anything else in the capture, between two addresses never seen before."""
        value, sender = multiple * 0.37 * self.rng.uniform(0.9, 1.1), self.address()
        self.plant("outlier", multiple, [self.pay(self.when(), [(sender, value + FEE)], [(self.address(), value)])], [sender])

    # ── honest business that resembles it ───────────────────────────────────
    def payroll(self) -> None:
        """Seven customers' payments are collected and spent on five equal salaries."""
        rng, ip, when, salary = self.rng, self.ip(), self.when(4), round(self.rng.uniform(0.05, 0.2), 3)
        coins = [(self.address(), salary * rng.uniform(0.75, 1.4)) for _ in range(7)]
        funding = [self.pay(when - timedelta(hours=rng.uniform(20, 90)), [(self.address(), value + FEE)], [(coin, value)]) for coin, value in coins]
        total = sum(value for _, value in coins)
        txid = self.pay(when, coins, [*((self.address(), salary) for _ in range(5)), (self.address(), total - 5 * salary - FEE)], ip)
        self.plant("payroll", 1, [txid], [coin for coin, _ in coins], funding)

    def batch_payout(self) -> None:
        """Withdrawals of many customers in one transaction; round amounts repeat."""
        rng, wallet = self.rng, self.address()
        payouts = [(self.address(), rng.choice((0.1, 0.1, 0.5, 1.0, round(rng.uniform(0.01, 2), 4)))) for _ in range(25)]
        coins = [(wallet, sum(value for _, value in payouts) / 3 + rng.uniform(0.1, 3)) for _ in range(3)]
        change = sum(value for _, value in coins) - sum(value for _, value in payouts) - FEE
        self.plant("batch_payout", 1, [self.pay(self.when(), coins, [*payouts, (wallet, change)])], [wallet])

    def sweep(self) -> None:
        rng, ip, when = self.rng, self.ip(), self.when(10)
        receipts = [(self.address(), self.amount() * 0.3) for _ in range(40)]
        funding = [self.pay(when + timedelta(hours=rng.uniform(0, 160)), [(self.address(), value + FEE)], [(shop, value)]) for shop, value in receipts]
        txid = self.pay(when + timedelta(days=7), receipts, [(self.address(), sum(value for _, value in receipts) - FEE)], ip)
        self.plant("sweep", 1, [txid], [shop for shop, _ in receipts], funding)

    def processor(self) -> None:
        """Every invoice has its own address, and each payment goes on to the merchant's account within minutes."""
        rng, ip, account, txids, funding, invoices = self.rng, self.ip(), self.address(), [], [], []
        for _ in range(12):
            when, invoice, value = self.when(1), self.address(), self.amount() * 0.3
            funding.append(self.pay(when, [(self.address(), value + FEE)], [(invoice, value)]))
            txids.append(self.pay(when + timedelta(minutes=rng.uniform(3, 25)), [(invoice, value)], [(account, value - FEE / 10)], ip))
            invoices.append(invoice)
        self.plant("processor", 1, txids, [account, *invoices], funding)

    def shopping(self) -> None:
        rng, ip, when, holder, balance, txids, wallets = self.rng, self.ip(), self.when(3), self.address(), self.rng.uniform(0.3, 2), [], []
        for _ in range(4):
            price, change = balance * rng.uniform(0.05, 0.4), self.address()
            txids.append(self.pay(when, [(holder, balance)], [(self.address(), price), (change, balance - price - FEE)], ip))
            wallets.append(holder)
            holder, balance, when = change, balance - price - FEE, when + timedelta(hours=rng.uniform(1.5, 6))
        self.plant("shopping", 1, txids, wallets)

    def finish(self) -> "Capture":
        self.rows.sort(key=lambda row: row["timestamp"])
        return self


def build_capture(kind: str, seed: int, count: int = 3000) -> Capture:
    capture = Capture(seed * 1000 + BACKGROUNDS.index(kind))
    capture.background(kind, count)
    for hops in PEEL_HOPS:
        for _ in range(2):
            capture.peeling_chain(hops)
    for branches in LAYER_BRANCHES:
        for _ in range(2):
            capture.layering(branches)
    for participants in COINJOIN_SIZES:
        for _ in range(2):
            capture.coinjoin(participants)
    for receipts in (1, 3):
        for _ in range(2):
            capture.mule(receipts)
    for multiple in (300, 1000, 3000):  # times the median transfer of the background
        capture.outlier(multiple)
    for name in LOOKALIKES:
        for _ in range(2):
            getattr(capture, name)()
    return capture.finish()


def analyse(rows: list[dict[str, Any]]) -> Any:
    from backend.enrichment.service import enrich_dataset
    from backend.ingestion.service import build_dataset
    from backend.pipeline.investigation import Investigation

    records, _ = build_dataset(rows)
    records, ip_info = enrich_dataset(records)
    return Investigation.build(records, ip_info=ip_info)


def measure(kind: str, seed: int, count: int = 3000) -> dict[str, Any]:
    """Analyse one capture (no seeds, no hints) and compare the leads with what was planted."""
    capture = build_capture(kind, seed, count)
    found = analyse(capture.rows)
    wallets, transactions = found.wallets, found.transactions
    planted_txids = {txid for item in capture.planted for txid in (*item["txids"], *item["funding"])}
    # Everything a planted structure touches (its payees included) is left out of the false-alarm count.
    touched = {address for row in capture.rows if row["txid"] in planted_txids for address in (*row["input_addresses"], *row["output_addresses"])}
    related = {row["txid"] for row in capture.rows if touched.intersection(row["input_addresses"]) or touched.intersection(row["output_addresses"])}
    by_type: dict[str, list[set[str]]] = defaultdict(list)
    for pattern in found.patterns.values():
        by_type[pattern["type"]].append(set(pattern["txids"]))
    rows = []
    for item in capture.planted:
        wanted = set(item["txids"])
        detected = any(len(wanted & txids) >= 0.5 * len(wanted) for txids in by_type.get(item["type"], ()))
        tx_risk, wallet_risk = float(transactions.loc[item["txids"], "risk_score"].median()), float(wallets.loc[item["wallets"], "risk_score"].median())
        rank = int(transactions.loc[item["txids"], "rank"].min())
        highest = max(float(transactions.loc[item["txids"], "risk_score"].max()), float(wallets.loc[item["wallets"], "risk_score"].max()))
        rows.append({"type": item["type"], "size": item["size"], "detected": detected, "transaction_risk": tx_risk, "wallet_risk": wallet_risk,
                     "highest_risk": highest, "best_rank": rank})
    clean_wallets = wallets[~wallets.index.isin(touched)]
    clean_txs = transactions[~transactions.index.isin(related)]
    false_patterns = {name: sum(1 for txids in groups if not txids & planted_txids) for name, groups in by_type.items()}
    largest = max((len(members) for members in found.clustering.members.values()), default=0)
    return {
        "background": kind, "seed": seed, "transactions": len(transactions), "wallets": len(wallets), "planted": rows,
        "largest_entity_share": round(largest / max(len(wallets), 1), 4),
        "background_wallets": len(clean_wallets), "background_transactions": len(clean_txs),
        "false_wallets": {"HIGH": int((clean_wallets["risk_score"] >= 60).sum()), "MEDIUM": int((clean_wallets["risk_score"] >= 35).sum())},
        "false_transactions": {"HIGH": int((clean_txs["risk_score"] >= 60).sum()), "MEDIUM": int((clean_txs["risk_score"] >= 35).sum())},
        "false_patterns": false_patterns,
    }


def _measure(job: tuple[str, int, int]) -> dict[str, Any]:
    warnings.filterwarnings("ignore")
    return measure(*job)


def run(seeds: list[int], records: int, jobs: int) -> list[dict[str, Any]]:
    """Every seed on every background, ``jobs`` captures at a time (about 400 MB of memory each)."""
    work = [(kind, seed, records) for seed in seeds for kind in BACKGROUNDS]
    if jobs <= 1:
        return [_measure(job) for job in work]
    with multiprocessing.get_context("spawn").Pool(min(jobs, len(work))) as pool:
        return pool.map(_measure, work, chunksize=1)


def report(results: list[dict[str, Any]]) -> str:
    """The Markdown tables quoted in the README."""
    lines = []
    groups: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
    honest: dict[str, list[float]] = defaultdict(list)
    for result in results:
        for item in result["planted"]:
            if item["type"] in LOOKALIKES:
                honest[item["type"]].append(item["highest_risk"])
            else:
                groups[(item["type"], item["size"])].append(item)
    names = {"peeling_chain": ("Peeling chain", "hops"), "layering": ("Fan-out/fan-in layering", "branches"), "coinjoin": ("CoinJoin", "participants"),
             "rapid_passthrough": ("Pass-through wallet", "receipts"), "outlier": ("One-off extreme transfer", "x the median value")}
    lines += ["| Planted | Size | Planted | Structure found | Flagged (MEDIUM or above) | HIGH or above | Median risk |", "|---|---|---|---|---|---|---|"]
    order = list(names)
    for (kind, size), items in sorted(groups.items(), key=lambda entry: (order.index(entry[0][0]), entry[0][1])):
        name, unit = names[kind]
        risk = [max(item["transaction_risk"], item["wallet_risk"]) for item in items]
        share = lambda threshold: f"{sum(value >= threshold for value in risk) / len(risk):.0%}"  # noqa: E731
        detected = "n/a" if kind == "outlier" else f"{sum(item['detected'] for item in items) / len(items):.0%}"
        lines.append(f"| {name} | {size:,} {unit} | {len(items)} | {detected} | {share(35)} | {share(60)} | {median(risk):.0f} |")
    lines += ["", "| Honest business that resembles laundering | Planted | wrongly HIGH or above | wrongly MEDIUM or above | Highest risk (median) |", "|---|---|---|---|---|"]
    for name, risk in honest.items():
        lines.append(f"| {LOOKALIKES[name]} | {len(risk)} | {sum(value >= 60 for value in risk)} | {sum(value >= 35 for value in risk)} | {median(risk):.0f} |")
    lines += ["", "| Background traffic | Captures | Wallets not involved | wrongly HIGH or above | wrongly MEDIUM or above | "
                  "Transactions not involved | wrongly HIGH or above | wrongly MEDIUM or above | False structures | Largest owner group |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for kind in BACKGROUNDS:
        items = [result for result in results if result["background"] == kind]
        if not items:
            continue
        total = lambda path, key=None: sum((item[path][key] if key else item[path]) for item in items)  # noqa: E731, B023
        false = sum(sum(item["false_patterns"].values()) for item in items)
        lines.append(f"| {kind} | {len(items)} | {total('background_wallets'):,} | {total('false_wallets', 'HIGH')} | {total('false_wallets', 'MEDIUM')} | "
                     f"{total('background_transactions'):,} | {total('false_transactions', 'HIGH')} | {total('false_transactions', 'MEDIUM')} | {false} | "
                     f"{max(item['largest_entity_share'] for item in items):.1%} |")
    return "\n".join(lines)


def write_capture(capture: Capture, directory: Path, name: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{name}.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        for row in capture.rows:
            writer.writerow({key: json.dumps(value) if isinstance(value, list) else value for key, value in row.items()})
    (directory / f"{name}.truth.json").write_text(json.dumps(capture.planted, indent=1), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, nargs="*", default=[1, 2, 3], help="Random seeds; each gives one capture per background.")
    parser.add_argument("--records", type=int, default=3000, help="Background transactions per capture.")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="Captures analysed at the same time.")
    parser.add_argument("--json", help="Write the full measurements to this file.")
    parser.add_argument("--write", help="Only write the captures (CSV and planted structures) to this folder; analyse nothing.")
    args = parser.parse_args()
    if args.write:
        for seed in args.seeds:
            for kind in BACKGROUNDS:
                write_capture(build_capture(kind, seed, args.records), Path(args.write), f"{kind}_{seed}")
        print(f"Wrote {len(args.seeds) * len(BACKGROUNDS)} captures to {args.write}")
        return
    results = run(args.seeds, args.records, args.jobs)
    print(report(results))
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
