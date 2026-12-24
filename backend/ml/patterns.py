"""Laundering-pattern detectors over the transaction flow graph.

Each detector returns ``Pattern`` objects that say which transactions and wallets
form the structure, what role each wallet plays, how strong the evidence is (0-1)
and why, in words an investigator can check against the raw transactions.

* **CoinJoin** - many inputs and outputs with several outputs of exactly the same value.
  Rounds of three or four people are accepted only when the amounts prove it: every
  input must equal the shared value plus one participant's own change.
* **Peeling chain** - a large balance repeatedly split into a small "peel" and a
  large remainder that moves to a fresh address and is peeled again. Strength
  grows with the number of hops and with speed: a wallet that pays a few bills over
  a week produces the same shape, but slowly. Three hops are enough when they follow
  each other within hours; a slow chain has to be much longer to count.
* **Layering** - funds fanned out to fresh addresses, each of which forwards
  nearly everything it holds, reconverging on one address that ends up with most
  of the original value. A hop only counts when the branch's own funds make up the
  spend, so service sweeps that merge dozens of unrelated deposits never qualify.
* **Rapid pass-through** - a wallet that moves on nearly everything it receives
  within minutes, the signature of a money mule or hop wallet. The receipt itself
  must fund the onward transaction.

Besides roles, peeling chains and layering structures list ``owner_groups``:
addresses the structure itself shows to be controlled by one party (the hops a
remainder travels through, and the source, legs and sink of a fan-out/fan-in).
Entity clustering merges them, so the structure is scored as one actor.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from backend.correlation.flows import FlowIndex, Tx

HOUR = 3600.0
# Weakest peeling chain worth reporting. Innocent look-alikes (a person paying bills and keeping the change) move about once
# a day; at this value a three-hop chain has to move within about four hours per hop and a five-hop chain within a day.
MIN_CHAIN_STRENGTH = 0.35
# This many wallets forwarding to one address for unrelated payers may just as well be a payment processor (see discount_collections).
COLLECTION_SIZE = 5
COLLECTION_DISCOUNT = 0.5


@dataclass
class Pattern:
    pattern_id: str
    type: str
    strength: float
    txids: list[str]
    roles: dict[str, str]
    summary: str
    start_ts: float
    end_ts: float
    total_value: float
    details: dict[str, Any] = field(default_factory=dict)
    owner_groups: list[list[str]] = field(default_factory=list)

    @property
    def wallets(self) -> list[str]:
        return list(self.roles)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pattern_id": self.pattern_id,
            "type": self.type,
            "strength": round(self.strength, 4),
            "txids": self.txids,
            "roles": self.roles,
            "summary": self.summary,
            "start_ts": self.start_ts,
            "end_ts": self.end_ts,
            "total_value": round(self.total_value, 8),
            "details": self.details,
        }


def _short(value: str) -> str:
    return value if len(value) <= 14 else f"{value[:8]}…{value[-4:]}"


# ── CoinJoin ────────────────────────────────────────────────────────────────
def _is_small_round(tx: Tx, value: float, equal: int, dust: float = 0.05, slack: float = 0.005) -> bool:
    """A CoinJoin of three or four people, proven by its amounts.

    Paying three people the same amount also gives three equal outputs, so the shape alone is not enough
    for a small transaction. In a CoinJoin every participant brings one input that covers the shared value
    and takes its own surplus back: each input must match "shared value + one other output" (up to the fee),
    or exceed the shared value by no more than ``dust`` of it, and no output may be left unexplained.
    """
    if not 3 <= len(tx.inputs) == equal == len(set(tx.input_addresses)):
        return False
    change = sorted(amount for _, amount in tx.outputs if round(amount, 8) != value)
    tolerance = tx.fee + slack * value + 1e-8
    for _, amount in sorted(tx.inputs, key=lambda item: item[1]):
        surplus = amount - value
        if surplus < -1e-8:
            return False  # nobody can take out more than they brought
        match = next((index for index, left in enumerate(change) if -1e-8 <= surplus - left <= tolerance), None)
        if match is not None:
            change.pop(match)
        elif surplus > dust * value:
            return False
    return not change


def is_coinjoin(tx: Tx, min_inputs: int = 5, min_equal: int = 3) -> tuple[bool, float, int]:
    """Return (is CoinJoin, equal output value, number of equal outputs)."""
    if len(tx.inputs) < 3 or len(tx.outputs) < 3:
        return False, 0.0, 0
    counts = Counter(round(amount, 8) for _, amount in tx.outputs)
    value, equal = counts.most_common(1)[0]
    if equal < min_equal or value <= 0:
        return False, 0.0, 0
    if len(tx.inputs) < min_inputs or len(tx.outputs) < min_inputs:
        return _is_small_round(tx, value, equal), value, equal
    distinct_inputs = len(set(tx.input_addresses))
    if equal < 0.3 * len(tx.outputs) or distinct_inputs < equal:
        return False, value, equal
    # Whatever is not an equal share is some participant's change, so there cannot be more of it than inputs (an exchange
    # paying out a batch has far more). A lone change output next to many equal ones is how one payer's payroll looks:
    # then every participant must at least have brought enough for their own share.
    others = len(tx.outputs) - equal
    if others > distinct_inputs:
        return False, value, equal
    if 0 < others < equal / 2 and sum(amount >= value for _, amount in tx.inputs) < equal:
        return False, value, equal
    return True, value, equal


def detect_coinjoins(flows: FlowIndex) -> list[Pattern]:
    patterns = []
    for tx in flows.txs:
        ok, value, equal = is_coinjoin(tx)
        if not ok:
            continue
        equal_share = equal * value / tx.total_out if tx.total_out else 0.0
        strength = min(1.0, equal / 10) ** 0.5 * min(1.0, equal_share + 0.3)
        roles = {address: "coinjoin_input" for address in tx.input_addresses}
        for address, amount in tx.outputs:
            roles.setdefault(address, "coinjoin_output" if round(amount, 8) == value else "coinjoin_change")
        patterns.append(Pattern(
            pattern_id=f"coinjoin-{len(patterns) + 1}", type="coinjoin", strength=strength, txids=[tx.txid], roles=roles,
            summary=f"CoinJoin: {len(tx.inputs)} inputs, {equal} equal outputs of {value:g} BTC",
            start_ts=tx.ts, end_ts=tx.ts, total_value=tx.total_out,
            details={"inputs": len(tx.inputs), "outputs": len(tx.outputs), "equal_outputs": equal, "denomination": value, "equal_value_share": round(equal_share, 4)},
        ))
    return patterns


# ── Peeling chains ──────────────────────────────────────────────────────────
def _peel_split(flows: FlowIndex, tx: Tx, coinjoins: set[str]) -> tuple[str, float, str, float] | None:
    """(remainder address, remainder, peel address, peel) when ``tx`` looks like one peel step."""
    if tx.txid in coinjoins or not 1 <= len(tx.inputs) <= 2 or len(tx.outputs) != 2:
        return None
    (a_addr, a_amt), (b_addr, b_amt) = sorted(tx.outputs, key=lambda item: -item[1])
    total = a_amt + b_amt
    if total <= 0 or b_amt / total > 0.3 or not flows.is_fresh_output(a_addr, tx):
        return None
    return a_addr, a_amt, b_addr, b_amt


def chain_speed_factor(median_gap_minutes: float) -> float:
    """1.0 for hops up to an hour apart, falling to 0.3 at three days: launderers peel fast, shoppers do not."""
    hours = median_gap_minutes / 60
    if hours <= 1:
        return 1.0
    return max(0.3, 1.0 - 0.7 * math.log(hours) / math.log(72))


def chain_length_factor(hops: int) -> float:
    """0.46 for three hops, 0.61 for four, 0.71 for five, 0.94 for ten: every further peel makes chance less likely."""
    return 1 - math.exp(-(hops - 1) / 3.2)


def detect_peeling_chains(flows: FlowIndex, coinjoins: set[str], min_hops: int = 3, max_gap_hours: float = 72.0,
                          min_strength: float = MIN_CHAIN_STRENGTH) -> list[Pattern]:
    steps: dict[int, tuple[str, float, str, float]] = {}
    for tx in flows.txs:
        split = _peel_split(flows, tx, coinjoins)
        if split:
            steps[tx.index] = split
    successor: dict[int, int] = {}
    has_predecessor: set[int] = set()
    for index, (remainder, _, _, _) in steps.items():
        tx = flows.txs[index]
        nxt = flows.next_spend(remainder, tx)
        if nxt is not None and nxt.index in steps and nxt.ts - tx.ts <= max_gap_hours * HOUR and remainder in nxt.input_addresses:
            successor[index] = nxt.index
            has_predecessor.add(nxt.index)
    patterns = []
    for start in sorted(steps):
        if start in has_predecessor:
            continue
        chain = [start]
        while chain[-1] in successor and len(chain) < 500:
            chain.append(successor[chain[-1]])
        if len(chain) < min_hops:
            continue
        txs = [flows.txs[index] for index in chain]
        gaps = [(b.ts - a.ts) / 60 for a, b in zip(txs, txs[1:])]
        median_gap = median(gaps) if gaps else 0.0
        strength = chain_length_factor(len(chain)) * chain_speed_factor(median_gap)
        if strength < min_strength:  # short and slow: how anyone who pays a few bills from one coin looks
            continue
        roles: dict[str, str] = {}
        peeled = 0.0
        recipients = []
        for tx in txs:
            for address in tx.input_addresses:  # every spender after the first is a remainder that was peeled again
                roles[address] = "chain_hop"
            _, _, peel_address, peel = steps[tx.index]
            roles.setdefault(peel_address, "peel_recipient")
            recipients.append(peel_address)
            peeled += peel
        # The last remainder is where the bulk ended up. Nothing shows it is still the chain's owner
        # (it may be an exchange deposit), so it is flagged but not treated as a hop.
        roles.setdefault(steps[chain[-1]][0], "chain_exit")
        start_value = txs[0].total_in
        patterns.append(Pattern(
            pattern_id=f"peeling-{len(patterns) + 1}", type="peeling_chain", strength=strength,
            txids=[tx.txid for tx in txs], roles=roles,
            summary=f"Peeling chain: {len(chain)} hops peel {peeled:.4f} of {start_value:.4f} BTC to {len(set(recipients))} recipients",
            start_ts=txs[0].ts, end_ts=txs[-1].ts, total_value=start_value,
            details={"hops": len(chain), "start_value": round(start_value, 8), "end_value": round(steps[chain[-1]][1], 8),
                     "peeled_value": round(peeled, 8), "recipients": len(set(recipients)), "median_gap_minutes": round(median_gap, 1)},
            owner_groups=[[address for address, role in roles.items() if role == "chain_hop"]],
        ))
    return patterns


# ── Layering (fan-out / fan-in) ─────────────────────────────────────────────
def detect_layering(flows: FlowIndex, coinjoins: set[str], min_branches: int = 3, max_hops: int = 3, window_hours: float = 96.0,
                    min_forward: float = 0.8, min_conservation: float = 0.5) -> list[Pattern]:
    patterns = []
    used: set[str] = set()
    for tx in flows.txs:
        if tx.txid in coinjoins or tx.txid in used or len(tx.outputs) < min_branches:
            continue
        sources = set(tx.input_addresses)
        fresh = [(address, amount) for address, amount in tx.outputs if flows.is_fresh_output(address, tx)]
        if len(fresh) < min_branches:
            continue
        # Each branch is followed while it keeps forwarding its own funds: (hop, from, to, forwarded value).
        branches: list[list[tuple[Tx, str, str, float]]] = []
        for address, amount in fresh:
            current, value, hop, steps = address, amount, tx, []
            for _ in range(max_hops):
                nxt = flows.next_spend(current, hop)
                if nxt is None or nxt.ts - tx.ts > window_hours * HOUR or nxt.txid in coinjoins:
                    break
                own = sum(spent for spender, spent in nxt.inputs if spender == current)
                if own < min_forward * nxt.total_in:  # a sweep that merges other funds is not this branch forwarding
                    break
                onward = [(target, forwarded) for target, forwarded in nxt.outputs if target != current]
                if not onward:
                    break
                target, forwarded = max(onward, key=lambda item: item[1])
                if forwarded < min_forward * value:  # an intermediate passes the funds on, it does not spend them
                    break
                steps.append((nxt, current, target, forwarded))
                current, value, hop = target, forwarded, nxt
            if steps:
                branches.append(steps)
        # The sink is where the most branches meet; among equals, the address they reach first
        # (the funds usually move on together afterwards, e.g. to an exchange deposit).
        hits: Counter = Counter()
        depth: Counter = Counter()
        for steps in branches:
            reached: set[str] = set()
            for position, step in enumerate(steps):
                if step[2] not in reached and step[2] not in sources:
                    reached.add(step[2])
                    hits[step[2]] += 1
                    depth[step[2]] += position
        if not hits:
            continue
        sink = min(hits, key=lambda target: (-hits[target], depth[target] / hits[target], target))
        converged = hits[sink]
        if converged < min_branches:
            continue
        member_txs = [tx]
        roles = {address: "layering_source" for address in tx.input_addresses}
        legs = list(tx.input_addresses)
        reaching = 0.0
        for steps in branches:
            position = next((index for index, step in enumerate(steps) if step[2] == sink), None)
            if position is None:
                continue
            reaching += steps[position][3]
            for hop, origin, target, _ in steps[: position + 1]:
                member_txs.append(hop)
                roles.setdefault(origin, "layering_intermediate")
                legs.append(origin)
                for leftover, _ in hop.outputs:
                    # What a hop does not forward is most likely its owner's change, but it could be a small
                    # payment, so it gets a role without being merged into the owner's entity.
                    if leftover not in (target, origin) and flows.is_fresh_output(leftover, hop):
                        roles.setdefault(leftover, "layering_change")
        conservation = min(1.0, reaching / max(tx.total_out, 1e-12))
        if conservation < min_conservation:
            continue
        roles[sink] = "layering_sink"
        legs.append(sink)
        last = max(member_txs, key=lambda item: item.index)
        exit_tx = flows.next_spend(sink, last)
        if exit_tx is not None and exit_tx.ts - last.ts <= window_hours * HOUR and exit_tx.txid not in coinjoins:
            member_txs.append(exit_tx)  # where the reassembled funds go next: usually the cash-out
            onward = [(target, amount) for target, amount in exit_tx.outputs if target != sink]
            if onward:
                roles.setdefault(max(onward, key=lambda item: item[1])[0], "layering_exit")
        txids = list(dict.fromkeys(item.txid for item in sorted(member_txs, key=lambda item: item.index)))
        used.update(txids)
        strength = min(1.0, converged / 5) ** 0.5 * (0.5 + 0.5 * conservation)
        end_ts = max(item.ts for item in member_txs)
        patterns.append(Pattern(
            pattern_id=f"layering-{len(patterns) + 1}", type="layering", strength=strength, txids=txids, roles=roles,
            summary=f"Layering: split across {len(fresh)} fresh addresses, {converged} branches reconverge on {_short(sink)} with {conservation:.0%} of the value",
            start_ts=tx.ts, end_ts=end_ts, total_value=tx.total_out,
            details={"branches": len(fresh), "converged_branches": converged, "sink": sink, "value_reaching_sink": round(conservation, 4),
                     "duration_hours": round((end_ts - tx.ts) / HOUR, 1)},
            owner_groups=[list(dict.fromkeys(legs))],
        ))
    return patterns


# ── Rapid pass-through ──────────────────────────────────────────────────────
def detect_rapid_passthrough(flows: FlowIndex, coinjoins: set[str], max_minutes: float = 30.0, min_forward: float = 0.9) -> list[Pattern]:
    events: dict[str, list[tuple[Tx, Tx, float, float, str]]] = defaultdict(list)
    for address, receipts in flows.received.items():
        if address not in flows.spent:
            continue
        for index in receipts:
            received_tx = flows.txs[index]
            if received_tx.txid in coinjoins:
                continue
            amount = sum(value for output, value in received_tx.outputs if output == address)
            spend = flows.next_spend(address, received_tx)
            if spend is None or spend.index == index or spend.txid in coinjoins or amount <= 0:
                continue
            minutes = (spend.ts - received_tx.ts) / 60
            if minutes > max_minutes:
                continue
            # The receipt itself must fund the onward transaction: a sweep of many deposits is a service consolidating.
            if amount < min_forward * spend.total_in:
                continue
            onward = [(output, value) for output, value in spend.outputs if output not in spend.input_addresses]
            if not onward:
                continue
            target, forwarded = max(onward, key=lambda item: item[1])
            # Nearly all of the value moves on in one output and anything else is dust-sized:
            # an ordinary payment leaves a sizeable second output (the payment or the change).
            if forwarded >= min_forward * amount and spend.total_out - forwarded < 0.03 * amount:
                events[address].append((received_tx, spend, minutes, forwarded / amount, target))
    patterns = []
    for address, items in sorted(events.items(), key=lambda item: (item[1][0][0].ts, item[0])):
        minutes = median(item[2] for item in items)
        ratio = median(item[3] for item in items)
        receipts = len(flows.received.get(address, []))
        strength = math.exp(-minutes / 45) * min(1.0, ratio) * (0.6 + 0.4 * min(1.0, len(items) / max(receipts, 1)))
        txids = list(dict.fromkeys(txid for received_tx, spend, _, _, _ in items for txid in (received_tx.txid, spend.txid)))
        roles = {address: "pass_through"}
        for _, spend, _, _, target in items:
            roles.setdefault(target, "pass_through_recipient")
            for leftover, _ in spend.outputs:
                # The dust a forwarding wallet does not pass on is most likely its own change (it could also be
                # a tiny payment, so it is flagged at a lower weight and never merged into the owner's entity).
                if leftover != target and leftover not in spend.input_addresses and flows.is_fresh_output(leftover, spend):
                    roles.setdefault(leftover, "pass_through_change")
        patterns.append(Pattern(
            pattern_id=f"passthrough-{len(patterns) + 1}", type="rapid_passthrough", strength=strength, txids=txids, roles=roles,
            summary=f"Rapid pass-through: forwards {ratio:.0%} of received value after a median {minutes:.0f} min ({len(items)} of {receipts} receipts)",
            start_ts=items[0][0].ts, end_ts=items[-1][1].ts, total_value=sum(item[1].total_out for item in items),
            details={"events": len(items), "receipts": receipts, "median_minutes": round(minutes, 1), "median_forward_ratio": round(ratio, 4),
                     "forward_txids": [spend.txid for _, spend, _, _, _ in items]},
        ))
    return patterns


def discount_collections(patterns: list[Pattern], flows: FlowIndex, operator_of: dict[str, str]) -> int:
    """Halve the strength of pass-through wallets that may simply be a payment processor's invoice addresses.

    A processor gives every invoice its own address and sends what arrives on to the merchant's account within
    minutes. So does a collection point for money mules; from the outside only the payers tell them apart. When
    ``COLLECTION_SIZE`` or more pass-through wallets feed one address, each paid by a different operator, and those
    payers are not part of a chain or layering structure, both readings are possible: the finding stays, says so,
    and counts half. Run it once operators are known (``operator_of``: address -> actor), because one criminal
    paying many mules from many addresses looks like many payers until then. Returns how many were discounted.
    """
    launderers = {address for pattern in patterns if pattern.type in ("peeling_chain", "layering")
                  for address, role in pattern.roles.items() if role in HOP_ROLES}
    feeding: dict[str, list[tuple[Pattern, frozenset[str]]]] = defaultdict(list)
    for pattern in patterns:
        if pattern.type != "rapid_passthrough":
            continue
        wallet = next(address for address, role in pattern.roles.items() if role == "pass_through")
        part_of = set(pattern.txids)
        payers = {payer for index in flows.received.get(wallet, ()) if flows.txs[index].txid in part_of for payer in flows.txs[index].input_addresses}
        if payers & launderers:
            continue
        for target in (address for address, role in pattern.roles.items() if role == "pass_through_recipient"):
            feeding[target].append((pattern, frozenset(operator_of.get(payer, payer) for payer in payers)))
    discounted = 0
    for target, group in feeding.items():
        if len(group) < COLLECTION_SIZE or len({payers for _, payers in group}) < 0.8 * len(group):
            continue
        for pattern, _ in group:
            if "collector" in pattern.details:
                continue
            pattern.strength *= COLLECTION_DISCOUNT
            pattern.details.update(collector=target, collector_feeders=len(group))
            pattern.summary += (f". It is one of {len(group)} addresses that forward to {_short(target)} for unrelated payers: "
                                "automated payment processing, or a collection point")
            discounted += 1
    return discounted


# Weight of each role in the wallet's pattern signal. Wallets that move the money count
# (almost) fully; recipients and CoinJoin participants may be unwitting or privacy-minded.
ROLE_WEIGHTS = {
    "chain_hop": 1.0,
    "chain_exit": 0.5,
    "layering_source": 0.9,
    "layering_intermediate": 1.0,
    "layering_sink": 1.0,
    "layering_change": 0.6,
    "layering_exit": 0.4,
    "pass_through": 0.8,
    "pass_through_change": 0.5,
    "peel_recipient": 0.35,
    "pass_through_recipient": 0.3,
    "coinjoin_input": 0.35,
    "coinjoin_output": 0.25,
    "coinjoin_change": 0.2,
}
# Roles in which the wallet itself moves the money (it is part of the structure, not a counterparty).
HOP_ROLES = frozenset({"chain_hop", "layering_source", "layering_intermediate", "layering_sink", "pass_through"})
# Weight of each pattern type in a transaction's pattern signal.
TYPE_WEIGHTS = {"peeling_chain": 1.0, "layering": 1.0, "rapid_passthrough": 0.8, "coinjoin": 0.45}


def detect_all(flows: FlowIndex) -> list[Pattern]:
    """Every structure in the capture. Each is numbered by the position of its earliest transaction, so it keeps its name while a monitored capture grows."""
    coinjoins = detect_coinjoins(flows)
    coinjoin_txids = {pattern.txids[0] for pattern in coinjoins}
    found = (detect_peeling_chains(flows, coinjoin_txids) + detect_layering(flows, coinjoin_txids)
             + detect_rapid_passthrough(flows, coinjoin_txids) + coinjoins)
    names: Counter = Counter()
    for pattern in found:
        name = f"{pattern.pattern_id.rpartition('-')[0]}-{min(flows.by_txid[txid] for txid in pattern.txids) + 1}"
        names[name] += 1  # one payment can start two pass-throughs: the second becomes passthrough-7.2
        pattern.pattern_id = name if names[name] == 1 else f"{name}.{names[name]}"
    return found


__all__ = ["Pattern", "is_coinjoin", "detect_coinjoins", "detect_peeling_chains", "detect_layering", "detect_rapid_passthrough", "discount_collections", "detect_all",
           "chain_length_factor", "chain_speed_factor", "MIN_CHAIN_STRENGTH", "COLLECTION_SIZE", "ROLE_WEIGHTS", "HOP_ROLES", "TYPE_WEIGHTS"]
