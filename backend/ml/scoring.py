"""Fuse detector outputs into a risk score, a confidence and ranked reasons.

Four signal families, each in [0, 1], feed the score:

* ``anomaly`` - how unusual the wallet's actor behaves (anomaly-ensemble percentile, top 10 % only);
* ``pattern`` - the strongest laundering structure it takes part in, weighted by its role, or
  inherited from the wallets it is operated with, or the fact that it is where dirty funds
  entered a service (a cash-out point);
* ``taint``   - value-weighted taint from seed wallets, proceeds of a detected structure, or
  exposure of funds it sent into one;
* ``network`` - non-standard relay ports and rotation across networks, as far as these are the exception
  in the capture (``rarity_weight``), and IPs it shares with wallets that are already flagged.

They are combined with a noisy-OR, ``risk = 100 * (1 - prod(1 - w_k * s_k))``: any single strong
signal raises the risk, and agreeing signals push it towards 100 without ever exceeding it.

**Anomaly needs corroboration.** Being statistically unusual is weak evidence of crime: exchanges,
merchants and privacy-minded users are all outliers. The anomaly weight therefore starts at
``ANOMALY_ALONE`` and rises to its full value only as far as the strongest *other* signal supports
it. An odd wallet with nothing else against it stays a low-priority lead; the same oddness on a
wallet tied to a laundering structure counts in full.

**Except when a value is off the scale.** A lone transfer thousands of times the usual size deserves
a look even when nothing else is known, so the starting weight rises from ``ANOMALY_ALONE`` towards
``ANOMALY_EXTREME`` with the result of the extreme-value test. That puts it at MEDIUM and never
higher: unusual is a reason to ask, not evidence of laundering.

Because there are only four signals, the exact Shapley value of each one is cheap to compute, so
``contributions`` always sums to the risk score and says how many points each family is responsible
for (the synergy between anomaly and its corroborating signal is split between them).

**Confidence is the probability that the lead is right**, a different question from how strong the
evidence is: a logistic model on the same four signals, fitted on labelled captures of two unrelated
generators so that of the leads that say 80 %, about 80 in 100 are right on captures it never saw
(``scripts/calibrate_confidence.py`` fits and tests it). An extreme amount with nothing else against it
is therefore MEDIUM risk with a low confidence: worth a question, not an accusation.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal
from itertools import combinations
from math import factorial
from typing import Any

import numpy as np

SIGNALS = ("anomaly", "pattern", "taint", "network")
ANOMALY = SIGNALS.index("anomaly")
# Network oddities are the weakest evidence on their own: privacy tools are legal and common. They count for more as
# corroboration (they open the anomaly gate) and through IPs shared with flagged wallets than through this weight.
WALLET_WEIGHTS = np.array([0.6, 0.7, 0.9, 0.25])
TRANSACTION_WEIGHTS = np.array([0.55, 0.75, 0.85, 0.35])
# Weight of the anomaly signal when nothing else supports it: for an ordinary oddity, and for a value that is off the scale.
ANOMALY_ALONE = 0.25
ANOMALY_EXTREME = 0.55
LEVELS = (("CRITICAL", 80.0), ("HIGH", 60.0), ("MEDIUM", 35.0))

# How much evidence passes between wallets that are operated together.
ENTITY_INHERITANCE = 0.8   # same owner (co-spend, change, laundering structure)
ACTOR_INHERITANCE = 0.6    # operated together (shared IP / direct payment / same deposit account)
UPSTREAM_WEIGHT = 0.9      # funds sent into a structure, relative to funds received from a seed
PROCEEDS_WEIGHT = 0.7      # funds received from a detected structure, relative to seed taint
CASH_OUT_WEIGHT = 0.6      # dirty funds arriving at a service-like entity
SERVICE_DISCOUNT = 0.7     # how strongly service-likeness discounts behaviour-based signals
NETWORK_SEED = 0.6         # how much rotation/port evidence counts as "flagged" for IP association
ROTATION_NETWORKS = 3      # broadcasting from more networks than this counts as rotation


def level_for(score: float) -> str:
    for level, threshold in LEVELS:
        if score >= threshold:
            return level
    return "LOW"


def anomaly_signal(ensemble_percentile: np.ndarray) -> np.ndarray:
    return np.clip((np.asarray(ensemble_percentile, dtype=float) - 0.90) / 0.10, 0.0, 1.0)


def rarity_weight(share: float) -> float:
    """How much a habit counts as evidence when ``share`` of the capture has it: in full up to a quarter, not at all from a half on.

    A capture of another network (testnet listens on port 18333), a sensor that logs only the callers' ports, or a test file with
    ports and IPs drawn at random makes "non-standard port" or "many networks" the rule. What everybody does marks nobody.
    """
    return float(np.clip((0.5 - share) / 0.25, 0.0, 1.0))


def port_weight(nonstandard_port: np.ndarray) -> float:
    """What a non-standard port says in this capture. ``nonstandard_port``: one flag per transaction."""
    flags = np.asarray(nonstandard_port, float)
    return rarity_weight(flags.mean()) if flags.size else 1.0


def rotation_weight(broadcasts: np.ndarray, unique_asns: np.ndarray) -> float:
    """What rotation across networks says in this capture, judged by the operators who broadcast often enough to show it."""
    able = np.asarray(broadcasts, float) > ROTATION_NETWORKS
    rotating = able & (np.asarray(unique_asns, float) > ROTATION_NETWORKS)
    return rarity_weight(rotating.sum() / max(able.sum(), 10))  # two of three operators are no majority of a capture


def wallet_network_signal(nonstandard_ratio: np.ndarray, broadcasts: np.ndarray, unique_asns: np.ndarray, ports_count: float = 1.0,
                          rotation_counts: float = 1.0) -> np.ndarray:
    """Non-standard relay ports (needs a few broadcasts to count) or rotation across more than three networks.

    ``ports_count`` and ``rotation_counts``: the weight of each in this capture (``port_weight``, ``rotation_weight``).
    """
    ports = np.clip((np.asarray(nonstandard_ratio, float) - 0.1) / 0.5, 0, 1) * np.clip(np.asarray(broadcasts, float) / 3, 0, 1)
    diversity = np.clip((np.asarray(unique_asns, float) - ROTATION_NETWORKS) / 7, 0, 1)
    return 1 - (1 - ports_count * ports) * (1 - rotation_counts * diversity)


def transaction_network_signal(nonstandard_port: np.ndarray, ip_owner_count: np.ndarray, ip_flagged_share: np.ndarray | None = None) -> np.ndarray:
    # A relaying IP shared by many unrelated owners is typical of anonymising infrastructure (one owner with many
    # addresses is not); an IP whose traffic mostly comes from flagged wallets is the operator's.
    value = 1 - (1 - 0.6 * np.asarray(nonstandard_port, float)) * (1 - 0.4 * np.clip((np.asarray(ip_owner_count, float) - 8) / 30, 0, 1))
    if ip_flagged_share is not None:
        value = 1 - (1 - value) * (1 - 0.8 * np.clip(np.asarray(ip_flagged_share, float), 0, 1))
    return value


def group_inherit(values: np.ndarray, codes: np.ndarray, threshold: float = 0.3, full_coverage: float = 0.25) -> tuple[np.ndarray, np.ndarray]:
    """Evidence a group of wallets shares, per row, and the row that supplies it.

    The group's evidence is its strongest member's value scaled by *coverage*: the share of members
    with evidence of their own, reaching 1 when a quarter of the group is affected. A handful of
    tainted deposits therefore never condemns an exchange's thousands of addresses, while a small
    operator cluster in which several wallets are implicated passes the evidence to the rest.
    """
    values = np.asarray(values, dtype=float)
    if values.size == 0:
        return values, np.zeros(0, dtype=np.int64)
    groups = int(codes.max()) + 1
    size = np.bincount(codes, minlength=groups)
    order = np.lexsort((-values, codes))
    first = order[np.searchsorted(codes[order], np.arange(groups))]
    affected = np.bincount(codes, weights=(values >= threshold).astype(float), minlength=groups)
    coverage = np.clip(affected / np.maximum(full_coverage * size, 1.0), 0.0, 1.0)
    return (values[first] * coverage)[codes], first[codes]


def anomaly_weight_alone(extreme: np.ndarray, service: np.ndarray | float = 0.0) -> np.ndarray:
    """Per row: how much the anomaly signal counts without corroboration.

    Large single amounts are ordinary business for a service, so the allowance for extreme values shrinks with
    service-likeness and is gone at 0.5, where an entity counts as a service everywhere else.
    """
    private = 1 - np.clip(np.asarray(service, float) / 0.5, 0, 1)
    return ANOMALY_ALONE + (ANOMALY_EXTREME - ANOMALY_ALONE) * np.clip(np.asarray(extreme, float), 0, 1) * private


def fuse(signals: np.ndarray, weights: np.ndarray, anomaly_alone: float | np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
    """Noisy-OR risk (0-100) and the exact Shapley contribution of each signal (rows x 4).

    With ``anomaly_alone`` set (one value, or one per row), the anomaly weight inside any coalition is
    ``anomaly_alone + (w_anomaly - anomaly_alone) * max(other signals in the coalition)``.
    """
    signals = np.clip(np.asarray(signals, dtype=float), 0, 1)
    weights = np.broadcast_to(np.asarray(weights, dtype=float), signals.shape)
    rows, n = signals.shape
    cache: dict[tuple[int, ...], np.ndarray] = {(): np.zeros(rows)}

    def value(members: tuple[int, ...]) -> np.ndarray:
        found = cache.get(members)
        if found is not None:
            return found
        keep = np.ones(rows)
        for k in members:
            weight = weights[:, k]
            if k == ANOMALY and anomaly_alone is not None:
                others = [signals[:, j] for j in members if j != ANOMALY]
                support = np.max(others, axis=0) if others else 0.0
                weight = anomaly_alone + np.maximum(weight - anomaly_alone, 0.0) * support
            keep = keep * (1 - weight * signals[:, k])
        found = cache[members] = 100 * (1 - keep)
        return found

    contributions = np.zeros_like(signals)
    for k in range(n):
        others = [index for index in range(n) if index != k]
        for size in range(n):
            share = factorial(size) * factorial(n - size - 1) / factorial(n)
            for subset in combinations(others, size):
                contributions[:, k] += share * (value(tuple(sorted(subset + (k,)))) - value(subset))
    return value(tuple(range(n))), contributions


# Fitted by scripts/calibrate_confidence.py: intercept, then one weight per signal in the order of SIGNALS.
CONFIDENCE_MODEL: dict[str, tuple[float, tuple[float, ...]]] = {
    "wallet": (-6.29, (2.88, 8.92, 13.7, 3.05)),
    "transaction": (-5.08, (0.0, 7.61, 9.66, 2.87)),
}


def confidence(signals: np.ndarray, kind: str = "wallet", is_seed: np.ndarray | None = None) -> np.ndarray:
    """Calibrated probability (0.01-0.99) that a lead with these signals is right; only a known illicit seed is certain (1.0)."""
    intercept, weights = CONFIDENCE_MODEL[kind]
    value = np.clip(1 / (1 + np.exp(-(intercept + np.asarray(signals, dtype=float) @ np.array(weights)))), 0.01, 0.99)
    return value if is_seed is None else np.where(np.asarray(is_seed, bool), 1.0, value)


def score_text(value: float, digits: int = 1) -> str:
    """A score as it is shown, rounded like the dashboard does: a half always goes up."""
    return str(Decimal(float(value)).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP))


def shown_points(values: Sequence[float], total: float, digits: int = 1) -> list[float]:
    """``values`` rounded for display so that they still add up to ``total`` as it is shown (largest remainder method)."""
    unit = 10 ** digits
    parts = [max(0.0, float(value)) * unit for value in values]
    shown = [int(part + 1e-6) for part in parts]
    missing = round(float(score_text(total, digits)) * unit) - sum(shown)
    for index in sorted(range(len(parts)), key=lambda index: shown[index] - parts[index])[:max(0, missing)]:
        shown[index] += 1
    return [count / unit for count in shown]


def points_as_shown(lead: dict[str, Any], digits: int = 1) -> tuple[dict[str, float], list[float]]:
    """Points per signal and per reason of a lead for display: the reasons add up to their signal, the signals to the score."""
    signals = dict(zip(SIGNALS, shown_points([lead["contributions"][name] for name in SIGNALS], lead["risk_score"], digits)))
    reasons = [0.0] * len(lead["reasons"])
    for name, points in signals.items():
        own = [index for index, reason in enumerate(lead["reasons"]) if ("taint" if reason["category"] == "seed" else reason["category"]) == name and reason["contribution"] > 0]
        for index, value in zip(own, shown_points([lead["reasons"][index]["contribution"] for index in own], points, digits)):
            reasons[index] = value
    return signals, reasons


def _short(value: str) -> str:
    value = str(value)
    return value if len(value) <= 14 else f"{value[:8]}…{value[-4:]}"


def count_of(number: int | float, singular: str, plural: str | None = None) -> str:
    """``1 hop`` / ``3 hops`` / ``2 entities``."""
    number = int(number)
    return f"{number} {singular if number == 1 else (plural or singular + 's')}"


def top_percent(percentile: float) -> str:
    """``top 2.4%`` for a 0-1 percentile rank; ``top <0.1%`` at the very top."""
    share = max(0.0, 1 - percentile) * 100
    return "top <0.1%" if share < 0.1 else f"top {share:.1f}%"


def amount_text(value: float) -> str:
    """Four significant digits with thousands separators: ``1,110`` / ``0.0312``."""
    value = float(f"{value:.4g}")
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:g}"


# What an off-the-scale value says about a transaction or about the wallets operated together.
EXTREME_TEXT = {
    "total_input": "moves {value} BTC, {ratio} times the typical transaction",
    "fee": "pays a fee of {value} BTC, {ratio} times the typical fee",
    "largest_transfer": "moved {value} BTC in one transfer, {ratio} times what is typical",
}


def extreme_reason(extreme: dict[str, Any], noun: str) -> tuple[str, str]:
    """(label, detail) for a value the extreme-value test found to be alone far above the usual range."""
    text = EXTREME_TEXT.get(extreme["feature"], "has a value of {value}, {ratio} times what is typical")
    ratio = extreme["value"] / extreme["typical"] if extreme["typical"] > 0 else 0.0
    peers = int(extreme["peers"])
    alone = f"No other {noun} in this capture reaches half of it" if peers <= 0 else f"Only {count_of(peers, f'other {noun}')} in this capture reach{'es' if peers == 1 else ''} half of it"
    return ("Extreme value: " + text.format(value=amount_text(extreme["value"]), ratio=amount_text(ratio)),
            f"{alone} (typical value: {amount_text(extreme['typical'])}).")


def rarity_text(item: dict[str, Any]) -> str:
    """How unusual one feature value is by itself: ``top 2.1%``, ``lowest 0.4%`` or ``common on its own``."""
    share = float(item["share"])
    if share > 0.35:
        return "common on its own"
    return top_percent(1 - share) if item["side"] == "high" else top_percent(1 - share).replace("top", "lowest")


PATTERN_ROLE_TEXT = {
    "chain_hop": "Hop wallet in a {hops}-hop peeling chain",
    "chain_exit": "Holds the remainder of a {hops}-hop peeling chain",
    "peel_recipient": "Received a peel from a {hops}-hop peeling chain",
    "layering_source": "Source of a fan-out/fan-in layering structure",
    "layering_intermediate": "Intermediate in a layering structure ({converged} branches reconverge)",
    "layering_sink": "Sink where {converged} layering branches reconverge",
    "layering_change": "Kept the leftover of a layering hop",
    "layering_exit": "Received the funds a layering structure reassembled",
    "pass_through": "Rapid pass-through wallet (forwards {ratio:.0%} after ~{minutes:.0f} min)",
    "pass_through_change": "Kept the dust left by a rapid pass-through wallet",
    "pass_through_recipient": "Receives funds forwarded by a rapid pass-through wallet",
    "coinjoin_input": "Joined a CoinJoin ({equal} equal outputs of {denomination:g} BTC)",
    "coinjoin_output": "Received an equal-value CoinJoin output ({denomination:g} BTC)",
    "coinjoin_change": "Received CoinJoin change",
}


def pattern_text(role: str, pattern: dict[str, Any]) -> str:
    details = pattern.get("details", {})
    values = {
        "hops": details.get("hops", len(pattern.get("txids", []))),
        "converged": details.get("converged_branches", 0),
        "ratio": details.get("median_forward_ratio", 0.0),
        "minutes": details.get("median_minutes", 0.0),
        "equal": details.get("equal_outputs", 0),
        "denomination": details.get("denomination", 0.0),
    }
    return PATTERN_ROLE_TEXT.get(role, f"Part of a {pattern.get('type', 'pattern')}").format(**values)


def transaction_text(pattern: dict[str, Any], tx: Any) -> str:
    """What one transaction does inside a structure, e.g. ``Hop 3 of 9 in a peeling chain: 0.41 BTC peeled off, 12.1 BTC passed on``."""
    kind, roles, details = pattern["type"], pattern["roles"], pattern.get("details", {})
    if kind == "peeling_chain" and tx.txid in pattern["txids"] and len(tx.outputs) == 2:
        peel, rest = sorted(amount for _, amount in tx.outputs)
        return (f"Hop {pattern['txids'].index(tx.txid) + 1} of {len(pattern['txids'])} in a peeling chain: "
                f"{amount_text(peel)} BTC peeled off, {amount_text(rest)} BTC passed on")
    if kind == "layering":
        sink, largest = details.get("sink"), amount_text(max((amount for _, amount in tx.outputs), default=0.0))
        if tx.txid == pattern["txids"][0]:
            return f"Splits {amount_text(tx.total_out)} BTC across {details.get('branches', 0)} fresh addresses: the start of a layering structure"
        if sink in tx.input_addresses:
            return f"Moves {largest} BTC on after {details.get('converged_branches', 0)} layering branches came back together"
        if sink in tx.output_addresses:
            return f"Brings one layering branch, {largest} BTC, to the address where {details.get('converged_branches', 0)} of them meet"
        return f"Passes one layering branch, {largest} BTC, on to a fresh address"
    if kind == "rapid_passthrough":
        minutes = details.get("median_minutes", 0.0)
        wait = f"about {minutes:.0f} min" if minutes >= 1 else "less than a minute"
        if any(roles.get(address) == "pass_through" for address in tx.input_addresses):
            onward = max((amount for address, amount in tx.outputs if address not in tx.input_addresses), default=0.0)
            return f"Passes {amount_text(onward)} BTC on {wait} after it arrived"
        received = sum(amount for address, amount in tx.outputs if roles.get(address) == "pass_through")
        return f"Pays {amount_text(received)} BTC to a wallet that passes it on within {wait}"
    return pattern.get("summary", pattern.get("pattern_id", "Part of a laundering structure"))


def _taint_reason(taint: dict[str, Any], strength: float) -> tuple[str, str]:
    """``share`` is how much of the received value leads back to the source; ``strength`` is what is left of it as evidence."""
    kind = taint.get("kind")
    if kind == "co_owned":
        return (f"Co-owned with seed wallet {_short(taint['seed'])}",
                "Belongs to the same entity as the seed (linked by co-spending, change or a laundering structure).")
    if kind == "downstream":
        return (f"{taint['share']:.0%} of received value traces back to seed {_short(taint['seed'])}",
                f"{taint['tainted_value']:.4f} BTC of {taint['received_value']:.4f} BTC received is downstream of the seed, {count_of(taint['hops'], 'hop')} away. "
                f"As evidence it counts {strength:.0%}: it weakens each time the money changes hands.")
    if kind == "proceeds":
        return (f"{taint['share']:.0%} of received value came out of a laundering structure",
                f"{taint['tainted_value']:.4f} BTC of {taint['received_value']:.4f} BTC received was paid on from structure wallet {_short(taint['seed'])}, "
                f"{count_of(taint['hops'], 'hop')} away. No seed was needed to find this. As evidence it counts {strength:.0%}: less than a trace back to a seed, "
                "and it weakens each time the money changes hands.")
    if kind == "upstream":
        return (f"Sent {taint['fraction']:.0%} of its outgoing value into a laundering structure",
                f"Funds reach pattern wallet {_short(taint['target'])} within {count_of(taint['hops'], 'hop')} (upstream exposure {taint['score']:.2f}).")
    if kind in ("entity", "actor"):
        how = "the same entity (same owner)" if kind == "entity" else "the same actor (operated together)"
        return (f"Operated with tainted wallet {_short(taint['source'])}",
                f"Part of {how} as {_short(taint['source'])}, whose funds are tainted; {taint.get('affected', 0)} of {taint.get('size', 0)} wallets in the group carry such evidence.")
    return "Linked to tainted funds", ""


def transaction_taint_reason(taint: dict[str, Any] | None, address: str, tainted: int, inputs: int, strength: float) -> tuple[str, str]:
    """Where the tainted money a transaction spends comes from, told by ``address``, the input that brings in most of it."""
    kind, spender = (taint or {}).get("kind"), _short(address)
    if kind == "seed":
        label, detail = f"Spends the money of seed wallet {spender}", "Money that leaves a known illicit wallet."
    elif kind == "co_owned":
        label, detail = f"Spends money of whoever owns seed {_short(taint['seed'])}", f"Its input {spender} belongs to the same entity as the seed."
    elif kind == "downstream":
        label = f"Spends money that leads back to seed {_short(taint['seed'])}"
        detail = f"{taint['share']:.0%} of what its input {spender} received comes from there, {count_of(taint['hops'], 'hop')} away."
    elif kind == "proceeds":
        label = "Spends money that came out of a laundering structure"
        detail = (f"{taint['share']:.0%} of what its input {spender} received was paid on from structure wallet {_short(taint['seed'])}, "
                  f"{count_of(taint['hops'], 'hop')} away. No seed was needed to find this.")
    elif kind == "upstream":
        label = "Spent by a wallet that feeds a laundering structure"
        detail = f"{taint['fraction']:.0%} of what its input {spender} sends out reaches structure wallet {_short(taint['target'])} within {count_of(taint['hops'], 'hop')}."
    elif kind in ("entity", "actor"):
        how = "entity (same owner)" if kind == "entity" else "actor (operated together)"
        label, detail = f"Spent by a wallet operated with tainted wallet {_short(taint['source'])}", f"Its input {spender} belongs to the same {how}."
    elif kind == "structure":
        label, detail = "Spends the money of a wallet inside a laundering structure", f"Its input {spender} is part of the structure. No seed was needed to find this."
    else:
        label, detail = "Spends tainted money", "Taint its inputs carried at that moment, weighted by value."
    if inputs > 1 and tainted:
        detail += f" {tainted} of its {inputs} inputs {'carries' if tainted == 1 else 'carry'} taint."
    return label, f"{detail} As evidence it counts {strength:.0%}."


def build_reasons(row: dict[str, Any], patterns: dict[str, dict[str, Any]], attributions: list[dict[str, Any]],
                  taint: dict[str, Any] | None, feature_labels: dict[str, str], kind: str = "wallet") -> list[dict[str, Any]]:
    """Human-readable reasons, each carrying the risk points it accounts for."""
    contributions = row["contributions"]
    signals = row["signals"]
    reasons: list[dict[str, Any]] = []

    # ── taint ───────────────────────────────────────────────────────────────
    if row.get("is_seed"):
        reasons.append({"category": "seed", "label": "Known illicit seed wallet", "detail": "Supplied by the investigator as a known illicit address.",
                        "contribution": round(contributions["taint"], 2)})
    elif taint and signals["taint"] > 0:
        label, detail = _taint_reason(taint, signals["taint"])
        reasons.append({"category": "taint", "label": label, "detail": detail, "contribution": round(contributions["taint"], 2)})

    # ── pattern ─────────────────────────────────────────────────────────────
    if contributions["pattern"] > 0 and signals["pattern"] > 0:
        source = row.get("pattern_evidence") or {}
        refs = sorted(row.get("pattern_refs", []), key=lambda ref: -ref[2])
        if source.get("kind") == "cash_out":
            reasons.append({"category": "pattern", "label": "Cash-out point: dirty funds entering a service",
                            "detail": f"Belongs to a service ({source.get('counterparties', 0)} counterparties) and {source.get('share', 0):.0%} of what it received is "
                                      "seed-tainted or came out of a laundering structure. The service behind it can identify the depositor.",
                            "contribution": round(contributions["pattern"], 2)})
        elif source.get("kind") in ("entity", "actor"):
            how = "Same entity (same owner)" if source["kind"] == "entity" else "Same actor (operated together)"
            pattern = patterns.get(source.get("pattern_id", ""), {})
            reasons.append({"category": "pattern", "label": f"Operated with {pattern_text(source.get('role', ''), pattern).lower()} {_short(source['source'])}",
                            "detail": f"{how} as {_short(source['source'])}; {source.get('affected', 0)} of {source.get('size', 0)} wallets in the group are inside laundering structures.",
                            "pattern_id": source.get("pattern_id"), "contribution": round(contributions["pattern"], 2)})
        elif refs:
            total_weight = sum(ref[2] for ref in refs[:3]) or 1.0
            for pattern_id, role, weight in refs[:3]:
                pattern = patterns.get(pattern_id, {})
                if kind == "wallet":
                    label, detail = pattern_text(role, pattern), pattern.get("summary", "")
                else:  # what this transaction does in the structure comes first, then the structure as a whole
                    label, size = transaction_text(pattern, row["tx"]), len(pattern["txids"])
                    scope = f"One of {size} transactions of {pattern_id}, which" if size > 1 else f"The structure {pattern_id}"
                    detail = (f"{pattern['summary']}. " if label != pattern["summary"] else "") + \
                        f"{scope} involves {count_of(len(pattern['roles']), 'wallet')} (strength {pattern['strength']:.2f})."
                reasons.append({"category": "pattern", "label": label, "detail": detail, "pattern_id": pattern_id,
                                "contribution": round(contributions["pattern"] * weight / total_weight, 2)})

    # ── anomaly ─────────────────────────────────────────────────────────────
    if signals["anomaly"] > 0:
        detectors = row.get("detectors_total", 3)
        flagged = int(round(row.get("anomaly_agreement", 0) * detectors))
        # Lead with values that are rare by themselves; the rest only stand out in combination.
        telling = sorted(attributions, key=lambda item: item["share"] > 0.35)[:3]
        drivers = ", ".join(f"{feature_labels.get(item['feature'], item['feature'])} = {item['value']:g} ({rarity_text(item)})" for item in telling)
        scope = row.get("anomaly_scope")
        subject = f"Behaviour of its actor ({scope}) is a statistical outlier" if scope else "Statistical outlier"
        detail = f"Main drivers: {drivers}." if drivers else "Unusual combination of features."
        extreme = row.get("extreme")
        alone = not any(signals[name] > 0.2 for name in ("pattern", "taint", "network"))
        if extreme:
            label, isolation = extreme_reason(extreme, "transaction" if kind == "transaction" else "operator")
            detail = f"{isolation} {flagged} of {detectors} detectors also rate it a statistical outlier ({top_percent(row['anomaly_percentile'])}). {detail}"
            if alone:
                detail += " Nothing ties it to laundering, so on its own it is rated MEDIUM at most."
            reasons.append({"category": "anomaly", "label": label, "detail": detail, "contribution": round(contributions["anomaly"], 2)})
        else:
            if alone and contributions["anomaly"] < 0.5 * signals["anomaly"] * 100 * 0.6:
                detail += " Counted at a reduced weight because no other evidence corroborates it."
            reasons.append({"category": "anomaly", "label": f"{subject} ({flagged} of {detectors} detectors, {top_percent(row['anomaly_percentile'])})",
                            "detail": detail, "contribution": round(contributions["anomaly"], 2)})

    # ── network ─────────────────────────────────────────────────────────────
    if signals["network"] > 0 and contributions["network"] >= 0.05:   # less than that would be shown as 0.0 points
        if kind == "wallet":
            own = row.get("network_evidence") or {}
            association = row.get("association_evidence") or {}
            parts = []
            if own.get("nonstandard_port_share", 0) > 0.1 and own.get("broadcasts", 0) >= 1:
                parts.append(f"{own['nonstandard_port_share']:.0%} of its actor's broadcasts used non-standard ports")
            if own.get("asns", 0) > ROTATION_NETWORKS:
                parts.append(f"broadcast from {own['asns']} networks in {own.get('countries', 0)} countries ({own.get('ips', 0)} IPs)")
            labels, details = [], []
            if parts:
                labels.append("; ".join(parts))
                details.append(f"Measured over {own.get('broadcasts', 0)} broadcasts by the {count_of(own.get('wallets', 1), 'wallet')} operated together.")
            if association.get("signal", 0) > (0.05 if labels else 0):   # a weak tie is told only when it is all there is
                labels.append(f"shares IP {association['ip']} with flagged wallets")
                details.append(f"{association['ip_flagged_share']:.0%} of the traffic that other operators send from {association['ip']} is flagged "
                               f"({association['flagged_wallets_on_ip']} of their {count_of(association['wallets_on_ip'], 'wallet')} there); "
                               f"{association['share_of_spends']:.0%} of this wallet's spends used it.")
            label = "; ".join(labels) or "Unusual network footprint"
            detail = " ".join(details) or "Network-layer observations correlated with this activity."
            reasons.append({"category": "network", "label": label[0].upper() + label[1:], "detail": detail, "contribution": round(contributions["network"], 2)})
        else:
            parts = []
            if row.get("nonstandard_port"):
                parts.append(f"relayed on non-standard port {row.get('service_port') or row.get('dst_port')}")
            flagged_share = row.get("ip_flagged_share", 0)
            if flagged_share > 0.5:
                parts.append(f"origin IP {row.get('src_ip')} mostly serves flagged wallets ({flagged_share:.0%} of its traffic)")
            elif flagged_share > 0.2 or (flagged_share > 0 and not parts):
                parts.append(f"origin IP {row.get('src_ip')} also serves flagged wallets ({flagged_share:.0%} of its traffic)")
            if row.get("ip_owner_count", 0) > 8:
                parts.append(f"relaying IP shared by {row['ip_owner_count']} unrelated owners")
            label = "; ".join(parts) or "Origin on an unusual network"
            reasons.append({"category": "network", "label": label[0].upper() + label[1:],
                            "detail": f"Broadcast from {row.get('src_ip') or 'an unknown IP'} (origin confidence {row.get('origin_confidence', 0):.0%}).",
                            "contribution": round(contributions["network"], 2)})

    # ── context (no points) ─────────────────────────────────────────────────
    if kind == "wallet":
        if row.get("entity_size", 1) > 1:
            reasons.append({"category": "entity", "label": f"One of {row['entity_size']} addresses controlled by entity {row['entity_id']}",
                            "detail": row.get("entity_link") or "Linked by ownership heuristics (CoinJoins excluded).", "contribution": 0.0})
        if row.get("service_score", 0) >= 0.5:
            who = "The operator behind it" if row.get("service_scope") == "operator" else "Its owner"
            reasons.append({"category": "entity", "label": "Belongs to a service (exchange, merchant or payment processor)",
                            "detail": f"{who} deals with {row.get('counterparties', 0)} distinct counterparties, so behaviour-based signals are discounted "
                                      "and taint is not traced through it.", "contribution": 0.0})
    reasons.sort(key=lambda reason: -reason["contribution"])
    return reasons


__all__ = ["SIGNALS", "WALLET_WEIGHTS", "TRANSACTION_WEIGHTS", "ANOMALY_ALONE", "ANOMALY_EXTREME", "ENTITY_INHERITANCE", "ACTOR_INHERITANCE", "UPSTREAM_WEIGHT",
           "PROCEEDS_WEIGHT", "CASH_OUT_WEIGHT", "SERVICE_DISCOUNT", "NETWORK_SEED", "level_for", "anomaly_signal", "anomaly_weight_alone",
           "wallet_network_signal", "rarity_weight", "port_weight", "rotation_weight", "ROTATION_NETWORKS",
           "transaction_network_signal", "group_inherit", "fuse", "confidence", "CONFIDENCE_MODEL", "build_reasons", "pattern_text", "transaction_text", "transaction_taint_reason", "extreme_reason", "amount_text", "rarity_text",
           "count_of", "top_percent", "score_text", "shown_points", "points_as_shown"]
