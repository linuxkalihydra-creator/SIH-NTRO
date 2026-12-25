#!/usr/bin/env python3
"""Fit and test the confidence figure: of the leads that say "80 %", about 80 in 100 should be right.

Risk says how strong the evidence is; confidence is the probability that the lead is right, i.e. that
the wallet belongs to an illicit operator (or is its cash-out point) or the transaction is part of an
illicit flow. It is a logistic model on the four signals the investigator sees, with weights that
cannot be negative, so more evidence never lowers it. The fitted numbers are constants in
``backend/ml/scoring.py``; this script reproduces and tests them. An actor has the confidence of
its riskiest wallet, and that is tested on its own: one lead per actor, however many wallets it has.

The model is fitted on captures from both generators (``generate_dataset.py`` at three sizes and the
independent ``stress_test.py``) and tested on other captures of both. None of them is used by the
published benchmark. Everything is synthetic: on real traffic the figure ranks leads the same way,
but its absolute value should be re-fitted once labelled cases exist.

    uv run python scripts/calibrate_confidence.py            # fit, test, print the constants (about 90 s on 2 CPUs)
    uv run python scripts/calibrate_confidence.py --check    # only test the constants that are in the code
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
import warnings
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
from scipy.optimize import minimize  # noqa: E402

from backend.ml.scoring import CONFIDENCE_MODEL, SIGNALS, confidence, level_for  # noqa: E402

# (generator, seed or background, size or seed)
FIT = [("main", 101, 10000), ("main", 107, 3000), ("main", 108, 3000), ("main", 110, 1500), ("stress", "unique", 11), ("stress", "pool", 11), ("stress", "utxo", 11)]
TEST = [("main", 105, 10000), ("main", 109, 3000), ("main", 111, 1500), ("stress", "unique", 12), ("stress", "pool", 12), ("stress", "utxo", 12)]
STRUCTURES = ("peeling_chain", "layering", "rapid_passthrough")
KINDS = ("wallet", "transaction")


def _rows(frame: Any, right: Any, usable: Any) -> dict[str, np.ndarray]:
    """Signals, risk and truth of the usable rows. ``first`` marks the riskiest usable wallet of every actor."""
    keep = np.asarray(usable, dtype=bool)
    chosen = frame[keep]
    ranked = chosen.sort_values("risk_score", ascending=False, kind="stable")
    first = ~ranked["actor_id"].duplicated().reindex(chosen.index) if "actor_id" in chosen else np.ones(len(chosen))
    return {"signals": chosen[[f"signal_{name}" for name in SIGNALS]].to_numpy(dtype=float), "risk": chosen["risk_score"].to_numpy(dtype=float),
            "right": np.asarray(right, dtype=float)[keep], "first": np.asarray(first, dtype=bool)}


def collect(job: tuple[str, Any, int]) -> dict[str, Any]:
    """Analyse one capture; return the signals, the risk and the truth for every wallet and transaction."""
    warnings.filterwarnings("ignore")
    source, first, second = job
    if source == "main":
        from backend.enrichment.service import enrich_dataset
        from backend.pipeline.investigation import Investigation
        from scripts.generate_dataset import ILLICIT_BEHAVIORS, generate_world

        records, _, truth = generate_world(records=second, seed=first)
        enriched, ip_info = enrich_dataset(records)
        found = Investigation.build(enriched, truth["seed_wallets"], ip_info=ip_info)
        labels, behaviour = truth["wallets"], {record["txid"]: record.get("behavior_type") for record in records}
        return {"source": source,
                "wallet": _rows(found.wallets, [labels[a]["illicit"] or bool(labels[a].get("cashout_for")) for a in found.wallets.index],
                                ~found.wallets["is_seed"].astype(bool)),
                "transaction": _rows(found.transactions, [behaviour[txid] in ILLICIT_BEHAVIORS for txid in found.transactions.index],
                                     np.ones(len(found.transactions)))}
    from scripts.stress_test import analyse, build_capture

    capture = build_capture(first, second)
    found = analyse(capture.rows)
    structures = [item for item in capture.planted if item["type"] in STRUCTURES]
    guilty = {address for item in structures for address in item["wallets"]}
    guilty_txs = {txid for item in structures for txid in item["txids"]}
    # Taking part in a CoinJoin or sending an unusually large sum is neither right nor wrong, and the people who merely
    # paid into (or were paid by) a structure are not part of it: such rows cannot be labelled and are left out.
    unclear = {txid for item in capture.planted if item["type"] in (*STRUCTURES, "coinjoin", "outlier") for txid in (*item["txids"], *item["funding"])} - guilty_txs
    touched = {address for row in capture.rows if row["txid"] in unclear | guilty_txs for address in (*row["input_addresses"], *row["output_addresses"])} - guilty
    return {"source": source,
            "wallet": _rows(found.wallets, [address in guilty for address in found.wallets.index], [address not in touched for address in found.wallets.index]),
            "transaction": _rows(found.transactions, [txid in guilty_txs for txid in found.transactions.index], [txid not in unclear for txid in found.transactions.index])}


def pooled(captures: list[dict[str, Any]], kind: str, source: str | None = None) -> dict[str, np.ndarray]:
    """The rows of one kind from several captures. An "actor" is represented by its riskiest wallet, as in the platform."""
    chosen = [capture["wallet" if kind == "actor" else kind] for capture in captures if source is None or capture["source"] == source]
    rows = {name: np.concatenate([item[name] for item in chosen]) for name in ("signals", "risk", "right", "first")}
    return {name: values[rows["first"]] for name, values in rows.items()} if kind == "actor" else rows


def fit(signals: np.ndarray, right: np.ndarray, ridge: float = 0.05) -> tuple[float, tuple[float, ...]]:
    """Logistic regression by maximum likelihood with non-negative weights."""
    design = np.hstack([np.ones((len(signals), 1)), signals])

    def loss(parameters: np.ndarray) -> tuple[float, np.ndarray]:
        score = design @ parameters
        probability = 1 / (1 + np.exp(-score))
        value = np.logaddexp(0, score).sum() - right @ score + ridge * (parameters[1:] ** 2).sum()
        gradient = design.T @ (probability - right)
        gradient[1:] += 2 * ridge * parameters[1:]
        return value, gradient

    best = minimize(loss, np.array([-4.0, 1, 1, 1, 1]), jac=True, method="L-BFGS-B", bounds=[(None, None)] + [(0, None)] * signals.shape[1])
    return round(float(best.x[0]), 2), tuple(round(float(weight), 2) for weight in best.x[1:])


def calibration(rows: dict[str, np.ndarray], kind: str) -> dict[str, Any]:
    """Among flagged leads: what was said, what was true, and the average gap over ten equal-width bins."""
    said, right, risk = confidence(rows["signals"], "transaction" if kind == "transaction" else "wallet"), rows["right"], rows["risk"]
    flagged = risk >= 35
    levels = np.array([level_for(value) for value in risk])
    result: dict[str, Any] = {"flagged": int(flagged.sum()), "brier": round(float(np.mean((said[flagged] - right[flagged]) ** 2)), 4), "levels": {}}
    bins = np.clip((said * 10).astype(int), 0, 9)
    result["calibration_error"] = round(float(sum(abs(said[pick].mean() - right[pick].mean()) * pick.sum() for pick in
                                                  ((bins == index) & flagged for index in range(10)) if pick.any()) / max(flagged.sum(), 1)), 4)
    for level in ("CRITICAL", "HIGH", "MEDIUM"):
        pick = levels == level
        if pick.any():
            result["levels"][level] = {"leads": int(pick.sum()), "said": round(float(said[pick].mean()), 3), "right": round(float(right[pick].mean()), 3)}
    return result


def report(measured: dict[str, dict[str, Any]]) -> str:
    lines = ["| Leads | Tested on | CRITICAL said / right | HIGH said / right | MEDIUM said / right | Average gap |", "|---|---|---|---|---|---|"]
    names = {"main": "unseen captures, main generator", "stress": "unseen captures, second generator"}
    for kind in measured:
        for source, item in measured[kind].items():
            cells = [f"{item['levels'][level]['said']:.0%} / {item['levels'][level]['right']:.0%} ({item['levels'][level]['leads']})" if level in item["levels"] else "none"
                     for level in ("CRITICAL", "HIGH", "MEDIUM")]
            lines.append(f"| {kind.capitalize()}s | {names[source]} | {' | '.join(cells)} | {item['calibration_error']:.1%} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Test the constants in the code without fitting new ones.")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1), help="Captures analysed at the same time.")
    parser.add_argument("--json", help="Write the measurements to this file.")
    args = parser.parse_args()
    jobs = [*([] if args.check else FIT), *TEST]
    with multiprocessing.get_context("spawn").Pool(min(args.jobs, len(jobs))) as pool:
        captures = pool.map(collect, jobs, chunksize=1)
    test = captures if args.check else captures[len(FIT):]
    if not args.check:
        print("CONFIDENCE_MODEL = {  # intercept, then one weight per signal: " + ", ".join(SIGNALS))
        for kind in KINDS:
            rows = pooled(captures[:len(FIT)], kind)
            CONFIDENCE_MODEL[kind] = fit(rows["signals"], rows["right"])  # the test below uses what was just fitted
            print(f'    "{kind}": {CONFIDENCE_MODEL[kind]},')
        print("}\n")
    measured = {kind: {source: calibration(pooled(test, kind, source), kind) for source in ("main", "stress")} for kind in ("wallet", "actor", "transaction")}
    print(report(measured))
    if args.json:
        Path(args.json).write_text(json.dumps({"model": CONFIDENCE_MODEL, "measured": measured}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
