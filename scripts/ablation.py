#!/usr/bin/env python3
"""What does each part of the pipeline contribute? Take one out at a time and measure the wallet leads again.

Every variant runs on the same independently generated captures as ``scripts/benchmark.py``. The table shows the mean
over all captures, the worst capture, and the group of wallets whose share at HIGH or above changes most.

    uv run python scripts/ablation.py                    # ten captures; several minutes
    uv run python scripts/ablation.py --seeds 42 7 --jobs 2

The graph embeddings are left out of all variants: they suggest links and draw communities, and never change a score.
"""

from __future__ import annotations

import argparse
import json
import multiprocessing
import os
import sys
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from backend.enrichment.service import enrich_dataset  # noqa: E402
from backend.ml.entities import ActorGroups, cluster_entities, link_actors  # noqa: E402
from backend.ml.scoring import SIGNALS, WALLET_WEIGHTS  # noqa: E402
from backend.pipeline import investigation as module  # noqa: E402
from backend.pipeline.investigation import Investigation  # noqa: E402
from scripts.benchmark import DEFAULT_SEEDS  # noqa: E402
from scripts.evaluation import wallet_metrics  # noqa: E402
from scripts.generate_dataset import generate_world  # noqa: E402

fuse_signals = Investigation._apply


def without_signal(name: str):
    """The fusion with one of the four signals set to zero."""
    column = SIGNALS.index(name)

    def apply(frame: Any, kind: str, signals: np.ndarray, *rest: Any) -> None:
        signals = signals.copy()
        signals[:, column] = 0.0
        fuse_signals(frame, kind, signals, *rest)

    return {"Investigation._apply": staticmethod(apply)}


def every_entity_alone(flows: Any, origins: list, entity_of: dict[str, str], *_: Any, **__: Any) -> ActorGroups:
    names = {entity: f"A{entity[1:]}" for entity in entity_of.values()}
    return ActorGroups(names, {actor: [entity] for entity, actor in names.items()}, {})


def coinjoins_as_payments(flows: Any, coinjoins: set[str], **options: Any) -> Any:
    return cluster_entities(flows, set(), **options)


# Parts that decide who belongs together: the analysis is built again without them.
BUILD_VARIANTS: dict[str, dict[str, Any]] = {
    "No change-address rules (co-spending and structures only)": {"cluster_entities": partial(cluster_entities, use_change=False)},
    "No change by elimination": {"cluster_entities": partial(cluster_entities, use_elimination=False)},
    "CoinJoins treated as ordinary co-spending": {"cluster_entities": coinjoins_as_payments},
    "No actor linking": {"link_actors": every_entity_alone},
    "No deposit-address clue for actors": {"link_actors": partial(link_actors, use_deposits=False)},
}
# Parts of the scoring: the same analysis is scored again without them.
SCORE_VARIANTS: dict[str, dict[str, Any]] = {
    "No anomaly signal (no machine learning in the score)": without_signal("anomaly"),
    "No structure signal": without_signal("pattern"),
    "No taint signal": without_signal("taint"),
    "No network signal": without_signal("network"),
    "Anomaly counted in full on its own (no gate)": {"anomaly_weight_alone": lambda extreme, service=0.0: np.full(len(extreme), WALLET_WEIGHTS[0])},
    "No proceeds of structures": {"propagate_proceeds": lambda *_, **__: ({}, {})},
    "No upstream exposure": {"propagate_exposure": lambda *_, **__: {}},
    "No fading when dirty money is spent": {"SPENT_DECAY": 0.9},
    "No inheritance within entity or actor": {"ENTITY_INHERITANCE": 0.0, "ACTOR_INHERITANCE": 0.0},
}
NO_EMBEDDINGS = {"embed_entities": lambda *_, **__: {}, "detect_communities": lambda *_, **__: {}, "likely_same_owner": lambda *_, **__: []}
FULL = "Full system"
METRICS = (("Average precision", "average_precision"), ("HIGH+ precision", "high_precision"), ("HIGH+ recall", "high_recall"),
           ("MEDIUM+ precision", "medium_precision"), ("MEDIUM+ recall", "medium_recall"))


@contextmanager
def replaced(changes: dict[str, Any]) -> Iterator[None]:
    """The names in ``changes`` replaced in the investigation module, for the duration of a ``with`` block."""
    patches = [patch(f"{module.__name__}.{name}", value) for name, value in changes.items()]
    for item in patches:
        item.start()
    try:
        yield
    finally:
        for item in reversed(patches):
            item.stop()


def run_capture(records: int, seed: int) -> dict[str, dict[str, Any]]:
    transactions, _, truth = generate_world(records, seed)
    enriched, ip_info = enrich_dataset(transactions)
    seeds = truth["seed_wallets"]
    results = {}
    with replaced(NO_EMBEDDINGS):
        for name, changes in BUILD_VARIANTS.items():
            with replaced(changes):
                results[name] = wallet_metrics(Investigation.build(enriched, seeds, ip_info=ip_info), truth)
        full = Investigation.build(enriched, seeds, ip_info=ip_info)
        results[FULL] = wallet_metrics(full, truth)
        for name, changes in SCORE_VARIANTS.items():
            with replaced(changes):
                full.rescore(seeds)
                results[name] = wallet_metrics(full, truth)
    return results


def shares(results: list[dict[str, dict[str, Any]]], name: str) -> dict[str, float]:
    """Group of wallets -> mean share at HIGH or above."""
    found: dict[str, list[float]] = {}
    for capture in results:
        for row in capture[name]["by_role"]:
            found.setdefault(row["role"], []).append(row["high_or_above"])
    return {role: float(np.mean(values)) for role, values in found.items()}


def table(results: list[dict[str, dict[str, Any]]]) -> str:
    lines = ["| Variant | " + " | ".join(title for title, _ in METRICS) + " | Worst HIGH+ recall | Largest change among the wallets at HIGH or above |",
             "|---" * (len(METRICS) + 3) + "|"]
    usual = shares(results, FULL)
    for name in (FULL, *BUILD_VARIANTS, *SCORE_VARIANTS):
        values = [np.mean([capture[name]["investigative"][key] for capture in results]) for _, key in METRICS]
        worst = min(capture[name]["investigative"]["high_recall"] for capture in results)
        effect = ""
        if name != FULL:
            changed = shares(results, name)
            role = max(usual, key=lambda item: abs(changed.get(item, 0.0) - usual[item]))
            if abs(changed.get(role, 0.0) - usual[role]) >= 0.02:
                effect = f"{role}: {usual[role]:.0%} -> {changed.get(role, 0.0):.0%}"
        lines.append(f"| {name} | " + " | ".join(f"{value:.3f}" for value in values) + f" | {worst:.3f} | {effect} |")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, nargs="*", default=list(DEFAULT_SEEDS), help="Random seeds; each generates an independent capture.")
    parser.add_argument("--records", type=int, default=10000, help="Transactions per capture.")
    parser.add_argument("--jobs", type=int, default=max(1, min(4, (os.cpu_count() or 2) // 2)), help="Captures analysed at the same time.")
    parser.add_argument("--json", help="Write the metrics of every capture and variant to this file.")
    args = parser.parse_args()

    results = []
    with multiprocessing.get_context("spawn").Pool(args.jobs, maxtasksperchild=2) as pool:
        for seed, result in zip(args.seeds, pool.imap(partial(run_capture, args.records), args.seeds)):
            results.append(result)
            print(f"capture {seed}: average precision {result[FULL]['investigative']['average_precision']:.3f}", file=sys.stderr, flush=True)
    print(f"\n## One part taken out at a time: {len(results)} captures of {args.records:,} transactions\n\n{table(results)}")
    if args.json:
        Path(args.json).write_text(json.dumps(dict(zip(map(str, args.seeds), results)), indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
