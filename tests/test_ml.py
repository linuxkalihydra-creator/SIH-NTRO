from dataclasses import asdict
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd
import pytest
from scipy.sparse.csgraph import connected_components

from backend.correlation.flows import build_flow_index
from backend.correlation.network import build_network_correlation
from backend.ml.anomaly import DETECTORS, AnomalyEnsemble, ExtremeValueTest
from backend.ml.entities import (LINK_CHANGE_ELIMINATION, LINK_CHANGE_ONLY_NEW, LINK_CHANGE_SCRIPT, LINK_STRUCTURE, change_output, cluster_entities,
                                 common_input_ownership, deepwalk_embeddings, detect_communities, embed_entities, entity_graph, likely_same_owner, link_actors,
                                 script_types_identify_wallets)
from backend.ml.patterns import (chain_speed_factor, detect_all, detect_coinjoins, detect_layering, detect_peeling_chains, detect_rapid_passthrough,
                                 discount_collections)
from backend.ml.propagation import propagate_exposure, propagate_network_association, propagate_proceeds, propagate_risk
from backend.ml.scoring import (ANOMALY_ALONE, ANOMALY_EXTREME, WALLET_WEIGHTS, anomaly_weight_alone, confidence, extreme_reason, fuse, group_inherit, level_for,
                                points_as_shown, rarity_text, score_text, shown_points, transaction_taint_reason, transaction_text)

START = datetime(2024, 1, 1, tzinfo=timezone.utc)
# Syntactically valid-looking addresses of two script types (prefix decides the type).
SEGWIT = ["bc1q" + f"{index:038d}" for index in range(40)]
LEGACY = ["1" + f"{index:033d}" for index in range(40)]


def tx(txid, minutes, inputs, outputs, dst_port=8333, src_ip="8.8.8.8"):
    """inputs/outputs: lists of (address, amount)."""
    return {
        "timestamp": (START + timedelta(minutes=minutes)).isoformat(), "txid": txid, "src_ip": src_ip, "dst_ip": "1.1.1.1",
        "src_port": 40000, "dst_port": dst_port,
        "input_addresses": [a for a, _ in inputs], "input_amounts": [v for _, v in inputs],
        "output_addresses": [a for a, _ in outputs], "output_amounts": [v for _, v in outputs],
        "fee": round(sum(v for _, v in inputs) - sum(v for _, v in outputs), 8),
    }


def peeling_chain(hops=8, start=10.0, gap=30):
    records, balance, current = [], start, "hop_0"
    records.append(tx("fund", 0, [("funder", start + 0.01)], [(current, start)]))
    for index in range(hops):
        peel = round(balance * 0.08, 8)
        remainder = round(balance - peel - 0.0001, 8)
        records.append(tx(f"peel_{index}", gap * (index + 1), [(current, balance)], [(f"hop_{index + 1}", remainder), (f"recipient_{index}", peel)]))
        current, balance = f"hop_{index + 1}", remainder
    return records


def coinjoin(participants=6, denomination=0.1):
    inputs = [(f"cj_in_{i}", 0.13 + i * 0.01) for i in range(participants)]
    outputs = [(f"cj_out_{i}", denomination) for i in range(participants)]
    outputs += [(f"cj_change_{i}", round(0.13 + i * 0.01 - denomination - 0.0002, 8)) for i in range(participants)]
    return tx("coinjoin", 5, inputs, outputs)


# ── patterns ────────────────────────────────────────────────────────────────
def test_peeling_chain_is_detected_with_roles():
    flows = build_flow_index(peeling_chain(hops=8))
    chains = detect_peeling_chains(flows, set())
    assert len(chains) == 1
    chain = chains[0]
    assert chain.details["hops"] == 8 and chain.details["recipients"] == 8
    assert chain.roles["hop_3"] == "chain_hop" and chain.roles["recipient_3"] == "peel_recipient"
    assert 0.6 < chain.strength <= 1.0
    # The last remainder is where the bulk ended up, not a proven hop, and is not merged into the owner.
    assert chain.roles["hop_8"] == "chain_exit" and chain.owner_groups == [[f"hop_{index}" for index in range(8)]]


def test_a_short_chain_must_move_fast_to_count():
    assert detect_peeling_chains(build_flow_index(peeling_chain(hops=2, gap=5)), set()) == []
    quick = detect_peeling_chains(build_flow_index(peeling_chain(hops=3, gap=20)), set())
    assert len(quick) == 1 and quick[0].strength < 0.5                                              # found, but weak evidence
    assert detect_peeling_chains(build_flow_index(peeling_chain(hops=3, gap=60 * 24)), set()) == []   # three bills paid on three days


def test_a_slow_chain_is_weaker_than_a_fast_one():
    fast = detect_peeling_chains(build_flow_index(peeling_chain(hops=6, gap=20)), set())[0]
    slow = detect_peeling_chains(build_flow_index(peeling_chain(hops=6, gap=60 * 10)), set())[0]  # a payment every ten hours
    assert slow.strength < 0.7 * fast.strength
    assert detect_peeling_chains(build_flow_index(peeling_chain(hops=6, gap=60 * 40)), set()) == []  # the pace of ordinary spending
    assert chain_speed_factor(30) == 1.0 and chain_speed_factor(72 * 60) == pytest.approx(0.3)


def test_coinjoin_is_detected_and_excluded_from_common_input_ownership():
    records = [coinjoin(), tx("spend", 60, [("cj_out_0", 0.1)], [("shop", 0.0999)])]
    flows = build_flow_index(records)
    found = detect_coinjoins(flows)
    assert len(found) == 1 and found[0].details["equal_outputs"] == 6
    naive = common_input_ownership(flows, set())
    careful = common_input_ownership(flows, {found[0].txids[0]})
    assert naive.size("cj_in_0") == 6          # the heuristic's classic failure mode
    assert careful.size("cj_in_0") == 1        # CoinJoin inputs are different owners
    assert careful.excluded_coinjoins == 1


def test_batch_payouts_are_not_coinjoins():
    outputs = [(f"customer_{i}", 0.01 * (i + 1)) for i in range(8)]
    flows = build_flow_index([tx("batch", 0, [("hot", 5.0)], outputs + [("hot", 4.6)])])
    assert detect_coinjoins(flows) == []
    # Many round withdrawals repeat, but the other payouts are far too many to be the participants' change.
    outputs = [(f"round_{i}", 0.1) for i in range(8)] + [(f"other_{i}", 0.05 + 0.01 * i) for i in range(16)]
    flows = build_flow_index([tx("payout", 0, [(f"coin_{i}", 0.4) for i in range(8)], outputs)])
    assert detect_coinjoins(flows) == []


def test_small_coinjoins_must_be_proven_by_their_amounts():
    assert len(detect_coinjoins(build_flow_index([coinjoin(participants=3)]))) == 1  # everyone takes back exactly their surplus
    one_payer = tx("three_gifts", 0, [("a", 0.2), ("b", 0.1), ("c", 0.08)], [("x", 0.1), ("y", 0.1), ("z", 0.1), ("change", 0.0798)])
    assert detect_coinjoins(build_flow_index([one_payer])) == []


def test_a_payroll_is_not_a_coinjoin():
    coins = [0.08, 0.11, 0.09, 0.13, 0.12, 0.07, 0.1]  # seven receipts collected to pay five equal salaries, one change output
    salaries = tx("payroll", 0, [(f"receipt_{i}", value) for i, value in enumerate(coins)], [(f"employee_{i}", 0.12) for i in range(5)] + [("change", 0.0998)])
    assert detect_coinjoins(build_flow_index([salaries])) == []


def layering_records():
    records = [tx("split", 0, [("source", 4.0)], [(f"mid_{i}", 0.99) for i in range(4)])]
    for i in range(4):
        records.append(tx(f"hop_{i}", 60 + i, [(f"mid_{i}", 0.99)], [(f"mid2_{i}", 0.96), (f"left_{i}", 0.025)]))
        records.append(tx(f"join_{i}", 300 + i, [(f"mid2_{i}", 0.96)], [("sink", 0.955)]))
    records.append(tx("cash_out", 900, [("sink", 3.82)], [("deposit", 3.81)]))
    return records


def test_layering_fan_out_fan_in_is_detected():
    found = detect_layering(build_flow_index(layering_records()), set())
    assert len(found) == 1
    pattern = found[0]
    assert pattern.roles["sink"] == "layering_sink" and pattern.details["converged_branches"] == 4
    assert pattern.roles["mid_0"] == "layering_intermediate" and pattern.roles["mid2_3"] == "layering_intermediate"
    assert pattern.roles["left_0"] == "layering_change" and pattern.roles["deposit"] == "layering_exit"
    assert "cash_out" in pattern.txids and pattern.details["value_reaching_sink"] > 0.9
    owners = set(pattern.owner_groups[0])
    assert {"source", "mid_0", "mid2_0", "sink"} <= owners and not owners & {"left_0", "deposit"}


def test_the_sink_is_where_branches_first_meet_not_where_the_funds_go_next():
    # Every branch reaches "sink" and then, together, "deposit": both are reached by four branches.
    pattern = detect_layering(build_flow_index(layering_records()), set())[0]
    assert pattern.details["sink"] == "sink"


def test_a_service_sweep_is_not_layering():
    # Three fresh deposit addresses are funded by one payout and later swept, each together with other customers' funds.
    records = [tx("payout", 0, [("payer", 3.1)], [("dep_0", 1.0), ("dep_1", 1.0), ("dep_2", 1.0)])]
    for i in range(3):
        records.append(tx(f"other_{i}", 5 + i, [(f"customer_{i}", 9.0)], [(f"other_dep_{i}", 8.9)]))
        records.append(tx(f"sweep_{i}", 60 + i, [(f"dep_{i}", 1.0), (f"other_dep_{i}", 8.9)], [("hot_wallet", 9.89)]))
    assert detect_layering(build_flow_index(records), set()) == []


def test_rapid_pass_through_needs_a_quick_near_total_forward():
    records = [
        tx("pay_mule", 0, [("boss", 1.0)], [("mule", 0.99)]),
        tx("forward", 8, [("mule", 0.99)], [("exchange_deposit", 0.975), ("mule_change", 0.0149)]),
        tx("pay_user", 0, [("employer", 1.0)], [("user", 0.99)]),
        tx("user_buys", 9, [("user", 0.99)], [("shop", 0.3), ("user_change", 0.6899)]),  # ordinary payment + change
    ]
    found = detect_rapid_passthrough(build_flow_index(records), set())
    assert [pattern.roles for pattern in found] == [{"mule": "pass_through", "exchange_deposit": "pass_through_recipient", "mule_change": "pass_through_change"}]
    assert found[0].details["forward_txids"] == ["forward"] and found[0].owner_groups == []


def test_payment_processing_for_unrelated_customers_counts_half():
    records = []
    for i in range(6):  # six invoices, each paid by somebody else and forwarded to one account within minutes
        records += [tx(f"paid_{i}", 100 * i, [(f"payer_{i}", 1.0)], [(f"invoice_{i}", 0.999)]), tx(f"on_{i}", 100 * i + 5, [(f"invoice_{i}", 0.999)], [("account", 0.998)])]
    flows = build_flow_index(records)
    before = {pattern.pattern_id: pattern.strength for pattern in detect_all(flows)}
    found = detect_all(flows)
    assert discount_collections(found, flows, {f"payer_{i}": f"operator_{i}" for i in range(6)}) == 6
    assert all(pattern.strength == pytest.approx(before[pattern.pattern_id] / 2) for pattern in found)
    assert found[0].details["collector"] == "account" and "payment processing, or a collection point" in found[0].summary
    # One operator paying six forwarding wallets from six addresses is running mules, not buying from a shop.
    found = detect_all(flows)
    assert discount_collections(found, flows, {f"payer_{i}": "operator" for i in range(6)}) == 0
    assert all(pattern.strength == before[pattern.pattern_id] for pattern in found)


def test_a_sweep_of_two_deposits_is_not_a_pass_through():
    records = [
        tx("deposit_a", 0, [("customer_a", 1.0)], [("dep_a", 0.99)]),
        tx("deposit_b", 1, [("customer_b", 5.0)], [("dep_b", 4.99)]),
        tx("sweep", 10, [("dep_a", 0.99), ("dep_b", 4.99)], [("hot_wallet", 5.979)]),
    ]
    assert detect_rapid_passthrough(build_flow_index(records), set()) == []


# ── entity clustering ───────────────────────────────────────────────────────
def test_common_input_ownership_is_transitive():
    records = [tx("a", 0, [("x", 1), ("y", 1)], [("z", 1.9)]), tx("b", 10, [("y2", 1), ("x", 0.5)], [("w", 1.4)])]
    clustering = common_input_ownership(build_flow_index(records), set())
    assert clustering.entity_of["x"] == clustering.entity_of["y"] == clustering.entity_of["y2"]
    assert clustering.size("z") == 1 and clustering.evidence["y"][0] == "co-spend"


def test_change_is_the_only_new_address_among_the_outputs():
    payer, shop, change = SEGWIT[0], SEGWIT[1], SEGWIT[2]
    records = [tx("earlier", 0, [("someone", 1.0)], [(shop, 0.99)]), tx("pay", 10, [(payer, 1.0)], [(shop, 0.3), (change, 0.6999)])]
    flows = build_flow_index(records)
    assert change_output(flows, flows.txs[1]) == (change, LINK_CHANGE_ONLY_NEW)
    clustering = cluster_entities(flows, set())
    assert clustering.entity_of[payer] == clustering.entity_of[change] != clustering.entity_of[shop]
    assert clustering.evidence[change] == [LINK_CHANGE_ONLY_NEW, "pay"]
    assert common_input_ownership(flows, set()).entity_of[payer] != common_input_ownership(flows, set()).entity_of[change]


def test_change_is_the_only_output_matching_the_input_script_type():
    payer, change, payee = SEGWIT[0], SEGWIT[1], LEGACY[0]   # both outputs are new, only one matches the spender's type
    flows = build_flow_index([tx("pay", 0, [(payer, 1.0)], [(payee, 0.3), (change, 0.6999)])])
    assert change_output(flows, flows.txs[0]) == (change, LINK_CHANGE_SCRIPT)


def test_ambiguous_change_is_not_linked():
    payer = SEGWIT[0]
    both_new_same_type = build_flow_index([tx("pay", 0, [(payer, 1.0)], [(SEGWIT[1], 0.3), (SEGWIT[2], 0.6999)])])
    assert change_output(both_new_same_type, both_new_same_type.txs[0]) is None
    reuse = build_flow_index([tx("pay", 0, [(payer, 1.0)], [(SEGWIT[1], 0.3), (payer, 0.6999)])])   # the spender reuses its own address
    assert change_output(reuse, reuse.txs[0]) is None
    received_again = build_flow_index([tx("pay", 0, [(payer, 1.0)], [(LEGACY[0], 0.3), (SEGWIT[1], 0.6999)]),
                                       tx("later", 5, [("other", 1.0)], [(SEGWIT[1], 0.9)])])                # not a one-time change address
    assert change_output(received_again, received_again.txs[0]) is None
    unknown_types = build_flow_index([tx("pay", 0, [("wallet_a", 1.0)], [("wallet_b", 0.3), ("wallet_c", 0.6999)])])
    assert change_output(unknown_types, unknown_types.txs[0]) is None
    assert cluster_entities(both_new_same_type, set()).size(payer) == 1


def exchange(customers=70):
    """An exchange: every customer pays into a deposit address of their own, and deposits are swept together into a hot wallet."""
    records = [tx(f"deposit_{index}", index, [(f"customer_{index}", 1.0)], [(f"dep_{index}", 0.999)]) for index in range(customers)]
    for batch in range(0, customers, 10):
        swept = [(f"dep_{index}", 0.999) for index in range(batch, min(batch + 10, customers))]
        swept.append(("dep_0", 0.0001) if batch else ("hot", 0.0001))   # every sweep shares an input with the first: one cluster
        records.append(tx(f"sweep_{batch}", 500 + batch, swept, [("hot", round(sum(value for _, value in swept) - 0.0005, 8))]))
    return records


def test_change_is_the_new_output_that_was_not_a_payment_to_a_service():
    payer, deposit, change = SEGWIT[0], SEGWIT[1], SEGWIT[2]            # both outputs are new, one-time and of the spender's type
    pay = tx("pay", 300, [(payer, 2.0)], [(deposit, 1.5), (change, 0.4999)])
    sweep = tx("sweep_new", 900, [(deposit, 1.5), ("dep_0", 0.0001)], [("hot", 1.5)])   # the exchange later sweeps the deposit
    flows = build_flow_index(exchange() + [pay, sweep])
    assert change_output(flows, flows.txs[flows.by_txid["pay"]]) is None
    clustering = cluster_entities(flows, set())
    assert clustering.entity_of[change] == clustering.entity_of[payer] != clustering.entity_of[deposit]
    assert clustering.entity_of[deposit] == clustering.entity_of["dep_5"]
    assert clustering.evidence[change] == [LINK_CHANGE_ELIMINATION, "pay"] and clustering.link_counts[LINK_CHANGE_ELIMINATION] == 1
    assert cluster_entities(flows, set(), use_elimination=False).size(payer) == 1

    # A payee that is not a service proves nothing: both new outputs could be the change.
    small = build_flow_index([pay, tx("sweep_new", 900, [(deposit, 1.5), ("friend", 0.5)], [("friend2", 1.99)])])
    assert cluster_entities(small, set()).size(payer) == 1
    # Three new outputs with only one paid to the service: two candidates remain, nothing is linked.
    three = tx("pay", 300, [(payer, 2.0)], [(deposit, 1.0), (change, 0.4999), (SEGWIT[3], 0.5)])
    assert cluster_entities(build_flow_index(exchange() + [three, sweep]), set()).size(payer) == 1
    # A remaining output that is later spent together with someone else's addresses is theirs, not the change.
    spent_elsewhere = tx("other_wallet", 950, [(change, 0.4999), ("stranger", 1.0)], [("stranger2", 1.49)])
    taken = cluster_entities(build_flow_index(exchange() + [pay, sweep, spent_elsewhere]), set())
    assert taken.entity_of[change] == taken.entity_of["stranger"] != taken.entity_of[payer]


def test_a_laundering_structure_makes_its_wallets_one_entity():
    flows = build_flow_index(peeling_chain(hops=8))
    chain = detect_peeling_chains(flows, set())[0]
    clustering = cluster_entities(flows, set(), structures=[(chain.pattern_id, group) for group in chain.owner_groups])
    assert len({clustering.entity_of[f"hop_{index}"] for index in range(8)}) == 1
    assert clustering.entity_of["hop_8"] != clustering.entity_of["hop_0"]          # the exit is not assumed to be the owner
    assert clustering.entity_of["recipient_2"] != clustering.entity_of["hop_0"]
    assert clustering.evidence["hop_5"] == [LINK_STRUCTURE, chain.pattern_id] and clustering.link_counts[LINK_STRUCTURE] == 7


def test_actors_need_a_shared_ip_and_a_direct_payment():
    records = [
        tx("a_pays_b", 0, [("a", 1.0)], [("b", 0.99)], src_ip="5.5.5.5"),
        tx("b_spends", 10, [("b", 0.99)], [("shop", 0.98)], src_ip="5.5.5.5"),        # same IP as a, and a paid b: one actor
        tx("c_spends", 20, [("c", 1.0)], [("shop2", 0.99)], src_ip="5.5.5.5"),        # same IP but no payment with a or b
        tx("a_pays_d", 30, [("a2", 1.0)], [("d", 0.99)], src_ip="5.5.5.5"),
        tx("d_spends", 40, [("d", 0.99)], [("shop3", 0.98)], src_ip="7.7.7.7"),       # paid by the actor but broadcasts elsewhere
    ]
    flows = build_flow_index(records)
    network = build_network_correlation(flows)
    clustering = cluster_entities(flows, set())
    actors = link_actors(flows, network.origins, clustering.entity_of)
    actor = lambda address: actors.actor_of[clustering.entity_of[address]]  # noqa: E731
    assert actor("a") == actor("b")
    assert len({actor("a"), actor("c"), actor("d"), actor("shop")}) == 4
    assert actors.evidence[clustering.entity_of["b"]] == {"kind": "payment", "ip": "5.5.5.5", "txid": "a_pays_b", "with": clustering.entity_of["a"]}
    assert actors.link_counts == {"payment": 1}
    # Services and widely shared IPs carry no ownership information.
    as_service = link_actors(flows, network.origins, clustering.entity_of, service={clustering.entity_of["a"]: 0.9})
    assert as_service.actor_of[clustering.entity_of["a"]] != as_service.actor_of[clustering.entity_of["b"]]
    crowded = link_actors(flows, network.origins, clustering.entity_of, max_entities_per_ip=2)
    assert crowded.skipped_ips == ["5.5.5.5"] and crowded.actor_of[clustering.entity_of["a"]] != crowded.actor_of[clustering.entity_of["b"]]


def test_an_owner_keeps_its_number_while_the_capture_grows():
    """What a case file calls A3 must still be A3 after the next hour of traffic, however large the newcomers are."""
    def numbers(records):
        flows = build_flow_index(records)
        entity_of = cluster_entities(flows, set()).entity_of
        actor_of = link_actors(flows, build_network_correlation(flows).origins, entity_of).actor_of
        return {address: (entity, actor_of[entity]) for address, entity in entity_of.items()}

    early = [tx("one", 0, [("a", 1.0)], [("shop", 0.99)], src_ip="5.5.5.1"), tx("two", 10, [("b", 1.0)], [("shop2", 0.99)], src_ip="5.5.5.2")]
    late = [tx("sweep", 20, [(f"big_{index}", 1.0) for index in range(20)], [("shop3", 19.9)], src_ip="5.5.5.3")]
    before, after = numbers(early), numbers(early + late)
    assert before == {"a": ("E1", "A1"), "shop": ("E2", "A2"), "b": ("E3", "A3"), "shop2": ("E4", "A4")}
    assert {address: after[address] for address in before} == before
    assert after["big_7"] == ("E5", "A5")
    # Two owners that turn out to be one go on under the older number.
    merged = numbers(early + [tx("together", 30, [("a", 0.1), ("b", 0.1)], [("shop4", 0.19)], src_ip="5.5.5.1")])
    assert merged["b"] == merged["a"] == before["a"] and merged["shop2"] == before["shop2"]


def test_a_structure_keeps_its_name_while_the_capture_grows():
    chain = peeling_chain(hops=8)
    mules = [tx("pay_two", 5000, [("boss", 2.0)], [("mule_a", 1.0), ("mule_b", 0.999)]),
             tx("on_a", 5008, [("mule_a", 1.0)], [("desk_a", 0.999)]), tx("on_b", 5009, [("mule_b", 0.999)], [("desk_b", 0.998)])]
    names = lambda records: {pattern.pattern_id: set(pattern.wallets) for pattern in detect_all(build_flow_index(records))}
    early, grown = names(mules), names(chain + mules)
    assert sorted(early) == ["passthrough-1", "passthrough-1.2"]                      # one payment, two mules
    later = [tx("pay_three", 9000, [("boss2", 1.0)], [("mule_c", 0.999)]), tx("on_c", 9005, [("mule_c", 0.999)], [("desk_c", 0.998)])]
    whole = names(chain + mules + later)
    assert {name: whole[name] for name in grown} == grown and len(whole) == len(grown) + 1


def test_actor_groups_grow_as_an_ip_pool_is_discovered():
    records = [
        tx("t1", 0, [("a", 3.0)], [("b", 2.99)], src_ip="5.5.5.1"),
        tx("t2", 10, [("b", 2.99)], [("c", 2.98)], src_ip="5.5.5.2"),   # b has not used a's IP yet ...
        tx("t3", 20, [("c", 2.98)], [("d", 1.0), ("b", 1.97)], src_ip="5.5.5.2"),
        tx("t4", 30, [("b", 1.97)], [("e", 1.96)], src_ip="5.5.5.1"),   # ... until here, which links a-b, then b-c through 5.5.5.2
    ]
    flows = build_flow_index(records)
    clustering = cluster_entities(flows, set())
    actors = link_actors(flows, build_network_correlation(flows).origins, clustering.entity_of)
    assert len({actors.actor_of[clustering.entity_of[address]] for address in ("a", "b", "c")}) == 1


def test_taint_fades_faster_once_it_is_spent_by_uninvolved_wallets():
    records = [
        tx("s1", 0, [("seed", 10.0)], [("hop", 10.0)]),
        tx("s2", 10, [("hop", 10.0)], [("shop", 10.0)]),          # the launderer pays a shop
        tx("s3", 20, [("shop", 10.0)], [("supplier", 10.0)]),     # the shop pays its supplier
    ]
    flows = build_flow_index(records)
    plain = propagate_risk(flows, ["seed"])
    careful = propagate_risk(flows, ["seed"], launderers={"hop"}, spent_decay=0.5)
    assert careful.wallets["hop"].score == pytest.approx(0.9) and careful.wallets["shop"].score == pytest.approx(0.81)
    assert plain.wallets["supplier"].score == pytest.approx(0.729)
    assert careful.wallets["supplier"].score == pytest.approx(0.405)   # two steps from the crime
    proceeds, _ = propagate_proceeds(flows, {"hop": 1.0}, launderers={"hop"}, spent_decay=0.5)
    assert proceeds["shop"].score == pytest.approx(0.9) and proceeds["supplier"].score == pytest.approx(0.45)


def test_wallets_funding_the_same_deposit_address_are_one_actor_with_a_second_clue():
    records = exchange() + [
        tx("a_deposits", 300, [("a", 1.0)], [("dep_3", 0.99)], src_ip="5.5.5.5"),
        tx("b_deposits", 310, [("b", 1.0)], [("dep_3", 0.99)], src_ip="5.5.5.5"),     # same deposit address and same IP as a
        tx("c_deposits", 320, [("c", 1.0)], [("dep_3", 0.99)], src_ip="7.7.7.7"),     # same deposit address only
        tx("d_pays_e", 330, [("d", 2.0)], [("e", 1.99)], src_ip="9.9.9.1"),
        tx("d_deposits", 340, [("d2", 1.0)], [("dep_7", 0.99)], src_ip="9.9.9.1"),
        tx("link_d", 341, [("d", 0.5), ("d2", 0.5)], [("d3", 0.99)], src_ip="9.9.9.1"),
        tx("e_deposits", 350, [("e", 1.99)], [("dep_7", 1.98)], src_ip="9.9.9.2"),    # paid by d and funds d's deposit address: no IP needed
    ]
    flows = build_flow_index(records)
    network = build_network_correlation(flows)
    clustering = cluster_entities(flows, set())
    entity = clustering.entity_of
    counterparties = {entity["dep_3"]: 1.0}                                         # the exchange cluster is a service
    assert entity["dep_3"] == entity["dep_7"]
    actors = link_actors(flows, network.origins, entity, service=counterparties)
    actor = lambda address: actors.actor_of[entity[address]]  # noqa: E731
    assert actor("a") == actor("b") != actor("c")
    assert actors.evidence[entity["b"]] == {"kind": "deposit", "ip": "5.5.5.5", "txid": "a_deposits", "address": "dep_3", "with": entity["a"]}
    assert actor("d") == actor("e") and actor("d") != actor("a")
    assert actors.evidence[entity["e"]] == {"kind": "payment+deposit", "ip": "", "txid": "d_pays_e", "address": "dep_7", "with": entity["d"]}
    assert actors.link_counts == {"payment+deposit": 1, "deposit": 1}
    # An address that many entities pay is a public payment address, not one customer's account.
    assert link_actors(flows, network.origins, entity, service=counterparties, max_depositors=2).actor_of[entity["a"]] != \
        link_actors(flows, network.origins, entity, service=counterparties, max_depositors=2).actor_of[entity["b"]]
    # Without knowing that the payee is a service, paying the same address is no tie at all.
    plain = link_actors(flows, network.origins, entity)
    assert plain.actor_of[entity["a"]] != plain.actor_of[entity["b"]]


def test_embeddings_and_communities_separate_disconnected_groups():
    records = []
    for group in ("a", "b"):
        for i in range(30):
            records.append(tx(f"{group}_{i}", i, [(f"{group}{i % 6}", 1.0)], [(f"{group}{(i * 7 + 3) % 6}", 0.9), (f"{group}_leaf{i}", 0.09)]))
    flows = build_flow_index(records)
    clustering = common_input_ownership(flows, set())
    entities, adjacency = entity_graph(flows, clustering)
    embedding = deepwalk_embeddings(adjacency, dimensions=8)
    assert embedding.shape == (len(entities), 8) and np.isfinite(embedding).all()
    communities = detect_communities(flows, clustering)
    group_a = {communities[clustering.entity_of[f"a{i}"]] for i in range(6)}
    group_b = {communities[clustering.entity_of[f"b{i}"]] for i in range(6)}
    assert group_a.isdisjoint(group_b - {-1}) or -1 in group_a


def test_a_service_does_not_join_unrelated_groups_into_one_community():
    records, groups = [], 8
    for group in range(groups):  # groups that only deal among themselves, except that everybody also pays the exchange
        for i in range(24):
            who, other = f"g{group}w{i % 8}", f"g{group}w{(i * 5 + 3) % 8}"
            records.append(tx(f"in{group}_{i}", 100 * group + 2 * i, [(who, 1.0)], [(other, 0.9), (f"g{group}new{i}", 0.09)]))
            records.append(tx(f"ex{group}_{i}", 100 * group + 2 * i + 1, [(f"g{group}w{(i + 1) % 8}", 1.0)], [("exchange", 0.9)]))
    flows = build_flow_index(records)
    clustering = common_input_ownership(flows, set())
    exchange = clustering.entity_of["exchange"]
    _, everything = entity_graph(flows, clustering)
    entities, without = entity_graph(flows, clustering, exclude={exchange})
    assert connected_components(everything, directed=False)[0] == 1
    assert connected_components(without, directed=False)[0] == groups + 1      # the exchange keeps its row, on its own
    communities = detect_communities(flows, clustering, service={exchange: 1.0})
    assert communities[exchange] == -1 and set(communities) == set(entities)
    home = [{communities[clustering.entity_of[f"g{group}w{i}"]] for i in range(8)} - {-1} for group in range(groups)]
    assert sum(len(found) for found in home) == len(set().union(*home)) >= 4  # no community holds wallets of two groups


def test_wallets_spent_together_at_random_are_not_merged_into_one_owner():
    rng = np.random.default_rng(5)
    pool = [f"w{i}" for i in range(120)]
    records = []
    for index in range(600):  # payments between random wallets: whoever is spent together is together by chance
        names = rng.choice(120, 5, replace=False)
        records.append(tx(f"t{index}", index, [(pool[names[0]], 0.5), (pool[names[1]], 0.5)], [(pool[names[2]], 0.6), (pool[names[3]], 0.399)]))
    flows = build_flow_index(records)
    assert common_input_ownership(flows, set()).size("w0") > 100     # the textbook heuristic merges nearly everybody
    clustering = cluster_entities(flows, set())
    assert max(len(members) for members in clustering.members.values()) < 20
    assert clustering.collapsed and clustering.collapsed[0]["addresses"] > 100 and clustering.collapsed[0]["self_paying"] > 0.5


def test_a_real_owner_with_many_co_spends_stays_one_owner():
    records = [tx(f"in{i}", i, [(f"customer{i}", 1.0)], [(f"till{i}", 0.99)]) for i in range(40)]
    records += [tx(f"sweep{i}", 100 + i, [(f"till{4 * i + k}", 0.99) for k in range(4)] + ([("hub", 0.5)]), [(f"supplier{i}", 4.4)]) for i in range(10)]
    clustering = cluster_entities(build_flow_index(records), set())
    assert clustering.size("hub") == 41 and clustering.collapsed == []


def test_address_types_are_ignored_when_they_do_not_identify_wallets():
    def capture(change_like_input: bool):
        records = []
        for i in range(30):  # the payer's change is spent again with the payer's other coin, which proves whose it is
            change = f"{'bc1q' if change_like_input or i % 2 else '3'}change{i}"
            records.append(tx(f"pay{i}", 10 * i, [(f"bc1qpayer{i}", 1.0)], [(f"3shop{i}", 0.4), (change, 0.599)]))
            records.append(tx(f"next{i}", 10 * i + 5, [(change, 0.599), (f"bc1qpayer{i}", 0.3)], [(f"3shop2{i}", 0.8)]))
        return build_flow_index(records)
    assert script_types_identify_wallets(capture(True), set()) and not script_types_identify_wallets(capture(False), set())


def test_fragments_of_one_wallet_are_suggested_but_not_merged():
    records = []
    for i in range(8):  # two addresses of one person pay the same shops and never spend together
        for k, name in enumerate(("mine_a", "mine_b")):
            records.append(tx(f"{name}{i}", 20 * i + k, [(name, 1.0)], [(f"shop{i}", 0.4), (name, 0.599)], src_ip="5.5.5.5"))
        records.append(tx(f"other{i}", 20 * i + 9, [(f"stranger{i}", 1.0)], [(f"elsewhere{i}", 0.4), (f"stranger{i}", 0.599)], src_ip=f"6.6.6.{i + 1}"))
    flows = build_flow_index(records)
    network, clustering = build_network_correlation(flows), cluster_entities(flows, set())
    embedding = embed_entities(flows, clustering)
    actors = link_actors(flows, network.origins, clustering.entity_of)
    a, b = clustering.entity_of["mine_a"], clustering.entity_of["mine_b"]
    pairs = likely_same_owner(flows, network.origins, clustering.entity_of, actors.actor_of, embedding)
    assert a != b and [{pair["a"], pair["b"]} for pair in pairs] == [{a, b}]
    assert pairs[0]["ip"] == "5.5.5.5" and pairs[0]["similarity"] >= 0.95 and pairs[0]["on_ip"] == 2


# ── reasons for transactions ────────────────────────────────────────────────
def test_each_transaction_of_a_structure_is_told_what_it_does_there():
    flows = build_flow_index(peeling_chain(hops=6) + layering_records())
    by_type = {pattern.type: pattern for pattern in detect_all(flows)}
    chain, layering = asdict(by_type["peeling_chain"]), asdict(by_type["layering"])
    texts = [transaction_text(chain, flows.txs[flows.by_txid[txid]]) for txid in chain["txids"]]
    assert [text.split(":")[0] for text in texts] == [f"Hop {hop} of 6 in a peeling chain" for hop in range(1, 7)]
    assert all("BTC peeled off" in text and "BTC passed on" in text for text in texts) and len(set(texts)) == 6
    texts = [transaction_text(layering, flows.txs[flows.by_txid[txid]]) for txid in layering["txids"]]
    assert texts[0].startswith("Splits ") and "across 4 fresh addresses" in texts[0]
    assert sum(text.startswith("Brings one layering branch") for text in texts) == layering["details"]["converged_branches"] == 4
    assert sum(text.startswith("Passes one layering branch") for text in texts) == 4 and texts[-1].endswith("after 4 layering branches came back together")


def test_a_transaction_names_where_its_tainted_money_comes_from():
    seed = {"kind": "seed", "seed": "seedwallet"}
    label, detail = transaction_taint_reason(seed, "seedwallet", 1, 1, 0.98)
    assert label == "Spends the money of seed wallet seedwallet" and detail.endswith("As evidence it counts 98%.")
    label, detail = transaction_taint_reason({"kind": "downstream", "seed": "seedwallet", "share": 0.5, "hops": 2}, "payer", 1, 3, 0.4)
    assert label == "Spends money that leads back to seed seedwallet" and "50% of what its input payer received comes from there, 2 hops away. 1 of its 3 inputs carries taint." in detail
    assert "No seed was needed" in transaction_taint_reason({"kind": "structure"}, "hop", 1, 1, 0.4)[1]
    assert transaction_taint_reason(None, "x", 0, 1, 0.1)[0] == "Spends tainted money"


# ── anomaly ensemble ────────────────────────────────────────────────────────
def test_anomaly_ensemble_ranks_an_injected_outlier_first_and_explains_it():
    rng = np.random.default_rng(0)
    frame = pd.DataFrame({"amount": rng.lognormal(0, 0.3, 400), "count": rng.poisson(5, 400).astype(float), "ratio": rng.uniform(0.4, 0.6, 400)})
    frame.loc[len(frame)] = [1.0, 400.0, 0.5]  # ordinary amount and ratio, extreme count
    model = AnomalyEnsemble(contamination=0.05).fit(frame)
    scores = model.score(frame)
    assert scores["ensemble_percentile"].idxmax() == len(frame) - 1
    assert scores.loc[len(frame) - 1, "agreement"] == 1.0
    assert set(f"{name} percentile" for name in DETECTORS) <= set(scores.columns)
    attributions = model.attributions(frame.iloc[[-1]])[0]
    assert attributions[0]["feature"] == "count" and attributions[0]["side"] == "high" and attributions[0]["share"] == pytest.approx(1 / 401, abs=1e-4)
    assert pytest.approx(sum(item["contribution"] for item in attributions), abs=0.01) == 1.0


def test_rarity_is_measured_on_the_side_the_value_lies_and_ties_count():
    frame = pd.DataFrame({"flag": [0.0] * 90 + [1.0] * 10, "size": np.arange(100, dtype=float)})
    model = AnomalyEnsemble().fit(frame)
    assert model.rarity("flag", 1.0) == ("high", pytest.approx(0.10))   # every tenth row has it: top 10 %, not top 0.1 %
    assert model.rarity("size", 0.0) == ("low", pytest.approx(0.01))
    assert rarity_text({"side": "high", "share": 0.1}) == "top 10.0%" and rarity_text({"side": "low", "share": 0.01}) == "lowest 1.0%"
    assert rarity_text({"side": "high", "share": 0.6}) == "common on its own"


def test_a_lone_extreme_value_is_found_but_a_crowd_of_large_values_is_not():
    rng = np.random.default_rng(1)
    ordinary = rng.lognormal(-1, 1.2, 5000)
    test = ExtremeValueTest(["amount"])
    assert (test.score(pd.DataFrame({"amount": ordinary}))["extreme"] > 0.5).sum() <= 2      # the tail of ordinary traffic is not extreme
    alone = test.score(pd.DataFrame({"amount": np.append(ordinary, 2000.0)})).iloc[-1]
    assert alone["extreme"] == 1.0 and alone["extreme_feature"] == "amount" and alone["extreme_peers"] == 0
    crowd = test.score(pd.DataFrame({"amount": np.append(ordinary, rng.uniform(1500, 2500, 120))}))
    assert crowd["extreme"].iloc[-120:].max() == 0.0                                         # 120 like it: a habit of this dataset
    label, detail = extreme_reason({"feature": "total_input", "value": 2000.0, "typical": 0.4, "peers": 0}, "transaction")
    assert label == "Extreme value: moves 2,000 BTC, 5,000 times the typical transaction" and detail.startswith("No other transaction")


# ── risk propagation ────────────────────────────────────────────────────────
def test_haircut_taint_is_value_weighted_time_respecting_and_traceable():
    records = [
        tx("early", 0, [("clean", 1.0)], [("mixer", 0.5)]),            # before any taint exists
        tx("dirty", 10, [("seed", 1.0)], [("mixer", 0.5), ("hop", 0.4999)]),
        tx("onward", 20, [("hop", 0.4999)], [("cashout", 0.4998)]),
        tx("backwards", 30, [("cashout", 0.4998)], [("clean", 0.4997)]),
    ]
    result = propagate_risk(build_flow_index(records), ["seed", "unknown"])
    assert result.seeds == ["seed"]
    assert result.wallets["mixer"].score == pytest.approx(0.45, abs=1e-6)  # half its value is tainted, 0.9 decay
    assert result.wallets["hop"].score == pytest.approx(0.9)
    assert result.wallets["cashout"].score == pytest.approx(0.81)
    assert result.wallets["cashout"].hops == 2 and result.wallets["cashout"].to_dict()["share"] == 1.0   # all of it leads back, however weak the evidence
    assert result.wallets["mixer"].to_dict()["share"] == 0.5
    assert [step["wallet_id"] for step in result.path("cashout")] == ["cashout", "hop", "seed"]
    assert "early" not in result.transactions


def test_seed_expands_to_co_owned_addresses():
    records = [tx("cospend", 0, [("seed", 1.0), ("sibling", 1.0)], [("out", 1.99)])]
    flows = build_flow_index(records)
    result = propagate_risk(flows, ["seed"], common_input_ownership(flows, set()))
    assert result.wallets["sibling"].reason == "co_owned" and result.co_owned == ["sibling"]


def test_taint_does_not_decay_inside_one_entity_and_is_discounted_through_services():
    flows = build_flow_index(peeling_chain(hops=8))
    chain = detect_peeling_chains(flows, set())[0]
    per_hop = propagate_risk(flows, ["funder"])
    assert per_hop.wallets["hop_6"].score == pytest.approx(0.9 ** 7)
    clustering = cluster_entities(flows, set(), structures=[(chain.pattern_id, group) for group in chain.owner_groups])
    owned = propagate_risk(flows, ["funder"], clustering)
    assert owned.wallets["hop_6"].score == pytest.approx(0.9)            # one decay leaving the seed's entity, none along the owner's own chain
    assert owned.wallets["recipient_6"].score == pytest.approx(0.81)     # and one more to a different party
    through_service = propagate_risk(flows, ["funder"], service={"hop_1": 1.0})
    assert "hop_2" not in through_service.wallets                        # a service's payouts are not traced as the criminal's money


def test_an_operation_that_pays_an_outsider_taints_them_less_than_its_own_wallets():
    records = [
        tx("peel", 0, [("chain", 10.0)], [("seller", 0.5), ("remainder", 9.4999)]),
        tx("deposit", 5, [("remainder", 9.4999)], [("exchange_deposit", 0.4), ("rest", 9.0998)]),
        tx("spend", 60, [("seller", 0.5)], [("landlord", 0.4999)]),
    ]
    flows = build_flow_index(records)
    result = propagate_risk(flows, ["chain"], launderers={"chain", "remainder"}, spent_decay=0.6, payments={("peel", "seller")})
    assert result.wallets["remainder"].score == pytest.approx(0.9)                    # still being laundered
    assert result.wallets["seller"].score == pytest.approx(0.6)                       # paid, not taking part
    assert result.wallets["landlord"].score == pytest.approx(0.36)                    # and so on, with every honest hand
    assert result.wallets["exchange_deposit"].score == pytest.approx(0.81)            # cashed out: not a payment to somebody else
    assert {result.wallets[name].to_dict()["share"] for name in ("remainder", "seller", "landlord", "exchange_deposit")} == {1.0}


def test_proceeds_of_a_structure_are_followed_without_any_seed():
    records = [
        tx("pay_mule", 0, [("chain_hop", 2.0)], [("mule", 1.0), ("next_hop", 0.99)]),
        tx("forward", 8, [("mule", 1.0)], [("deposit", 0.98)]),
        tx("clean_deposit", 9, [("customer", 1.0)], [("deposit", 0.98)]),
    ]
    flows = build_flow_index(records)
    wallets, transactions = propagate_proceeds(flows, {"chain_hop": 1.0, "mule": 0.8})
    assert "chain_hop" not in wallets and "mule" not in wallets                  # sources are scored by their pattern, not by this
    assert wallets["next_hop"].score == pytest.approx(0.9) and wallets["next_hop"].reason == "downstream"
    assert wallets["deposit"].score == pytest.approx(0.8 * 0.9 * 0.5)            # half of what it received came from the mule
    assert transactions["forward"] == pytest.approx(0.8) and "clean_deposit" not in transactions


def test_upstream_exposure_stops_before_ordinary_payers():
    records = [
        tx("victim_pays", 0, [("victim", 2.0)], [("collection", 1.5), ("victim_change", 0.4999)]),
        tx("consolidate", 10, [("collection", 1.5)], [("vault", 1.4999)]),
        tx("into_chain", 20, [("vault", 1.4999)], [("chain_start", 1.4998)]),
    ]
    exposure = propagate_exposure(build_flow_index(records), {"chain_start": 1.0})
    assert exposure["vault"].hops == 1 and exposure["vault"].fraction == pytest.approx(1.0)
    assert exposure["collection"].hops == 2 and exposure["collection"].target == "chain_start"
    assert "victim" not in exposure
    assert "vault" not in propagate_exposure(build_flow_index(records), {"chain_start": 1.0}, service={"vault": 1.0})


def test_network_association_marks_wallets_on_dirty_infrastructure_only():
    records = [tx(f"dirty_{index}", index, [(f"flagged_{index}", 1.0)], [(f"out_{index}", 0.99)], src_ip="6.6.6.6") for index in range(4)]
    records.append(tx("quiet", 10, [("unflagged", 1.0)], [("x", 0.99)], src_ip="6.6.6.6"))         # shares the operator's IP
    records += [tx(f"crowd_{index}", 20 + index, [(f"bystander_{index}", 1.0)], [(f"y_{index}", 0.99)], src_ip="9.9.9.9") for index in range(30)]
    records.append(tx("one_bad_apple", 60, [("flagged_vpn_user", 1.0)], [("z", 0.99)], src_ip="9.9.9.9"))   # one flagged wallet on a busy exit
    network = build_network_correlation(build_flow_index(records))
    direct = {**{f"flagged_{index}": 1.0 for index in range(4)}, "flagged_vpn_user": 1.0}
    result = propagate_network_association(network, direct)
    assert result.signal["unflagged"] == pytest.approx(4 / 5)                    # 4 flagged of the 4 other broadcasts, smoothed by one
    assert result.evidence["unflagged"]["ip"] == "6.6.6.6" and result.evidence["unflagged"]["flagged_wallets_on_ip"] == 4
    assert result.signal["bystander_3"] < 0.1                                    # a shared exit stays clean
    assert result.ip_dirtiness["6.6.6.6"] > 0.7 > 0.2 > result.ip_dirtiness["9.9.9.9"]
    assert result.signal["flagged_0"] < 1.0                                      # a wallet's own traffic never counts for itself
    # When the four are known to be one operator, their shared IP tells nothing new about them - only about the stranger on it.
    one_operator = propagate_network_association(network, direct, operator_of={f"flagged_{index}": "gang" for index in range(4)})
    assert one_operator.signal["flagged_0"] < 0.3 < one_operator.signal["unflagged"]
    assert one_operator.evidence["unflagged"]["wallets_on_ip"] == 4 and one_operator.evidence["flagged_0"]["flagged_wallets_on_ip"] == 0


# ── fusion ──────────────────────────────────────────────────────────────────
def test_points_add_up_to_the_score_as_they_are_shown():
    """Rounding each part on its own can give 96.7 next to a score of 96.5, which looks like a mistake in a case file."""
    assert shown_points([16.26, 36.75, 35.25, 8.25], 96.51) == [16.3, 36.8, 35.2, 8.2] and score_text(96.25) == "96.3" and score_text(62.5, 0) == "63"
    generator = np.random.default_rng(4)
    for _ in range(2000):
        values = generator.dirichlet(np.ones(4)) * generator.uniform(0, 100)
        values[generator.integers(0, 4)] = 0.0
        risk = round(float(values.sum()), 2)
        for digits in (0, 1):
            shown = shown_points(values, risk, digits)
            assert sum(shown) == pytest.approx(float(score_text(risk, digits))) and np.abs(np.array(shown) - values).max() < 10 ** -digits + 1e-9
            assert all(part == 0 for part, value in zip(shown, values) if value == 0)
    lead = {"risk_score": 60.0, "contributions": {"anomaly": 0.0, "pattern": 30.05, "taint": 29.95, "network": 0.0},
            "reasons": [{"category": "pattern", "contribution": 15.03}, {"category": "pattern", "contribution": 15.02}, {"category": "seed", "contribution": 29.95},
                        {"category": "entity", "contribution": 0.0}]}
    signals, reasons = points_as_shown(lead)
    assert sum(signals.values()) == pytest.approx(60.0) and sum(reasons[:2]) == pytest.approx(signals["pattern"]) and reasons[2:] == [signals["taint"], 0.0]


def test_fusion_contributions_are_exact_shapley_values():
    signals = np.array([[1.0, 0.0, 0.0, 0.0], [0.8, 0.9, 0.5, 0.2], [0.0, 0.0, 0.0, 0.0]])
    weights = np.array([0.55, 0.7, 0.9, 0.35])
    risk, contributions = fuse(signals, weights)
    assert risk[0] == pytest.approx(55.0) and contributions[0, 0] == pytest.approx(55.0)
    assert np.allclose(contributions.sum(axis=1), risk)
    assert risk[2] == 0 and (risk <= 100).all()
    assert [level_for(value) for value in (85, 65, 40, 5)] == ["CRITICAL", "HIGH", "MEDIUM", "LOW"]


def test_anomaly_counts_in_full_only_when_corroborated():
    alone = np.array([[1.0, 0.0, 0.0, 0.0]])
    backed = np.array([[1.0, 0.9, 0.0, 0.0]])
    risk_alone, contributions_alone = fuse(alone, WALLET_WEIGHTS, ANOMALY_ALONE)
    risk_backed, contributions_backed = fuse(backed, WALLET_WEIGHTS, ANOMALY_ALONE)
    assert risk_alone[0] == pytest.approx(100 * ANOMALY_ALONE) and level_for(risk_alone[0]) == "LOW"   # odd behaviour alone is a weak lead
    assert fuse(alone, WALLET_WEIGHTS)[0][0] == pytest.approx(100 * WALLET_WEIGHTS[0])                 # without gating it would be MEDIUM
    always_low = WALLET_WEIGHTS.copy()
    always_low[0] = ANOMALY_ALONE
    pattern_only = fuse(np.array([[0.0, 0.9, 0.0, 0.0]]), WALLET_WEIGHTS, ANOMALY_ALONE)[0][0]
    # Corroborated by a strong pattern, the anomaly adds far more than it would at its stand-alone weight ...
    assert risk_backed[0] - pattern_only > 2 * (fuse(backed, always_low)[0][0] - pattern_only)
    # ... but never more than its full weight allows.
    assert risk_backed[0] <= fuse(backed, WALLET_WEIGHTS)[0][0]
    assert np.allclose(contributions_backed.sum(axis=1), risk_backed) and np.allclose(contributions_alone.sum(axis=1), risk_alone)
    assert (contributions_backed >= 0).all() and contributions_backed[0, 2] == 0 and contributions_backed[0, 3] == 0


def test_an_extreme_value_is_medium_on_its_own_unless_a_service_moved_it():
    alone = anomaly_weight_alone(np.array([0.0, 1.0, 1.0]), np.array([0.0, 0.0, 0.6]))
    assert alone.tolist() == [ANOMALY_ALONE, ANOMALY_EXTREME, ANOMALY_ALONE]
    risk, _ = fuse(np.array([[1.0, 0, 0, 0]] * 3), WALLET_WEIGHTS, alone)
    assert [level_for(score) for score in risk] == ["LOW", "MEDIUM", "LOW"]


def test_group_evidence_needs_coverage():
    codes = np.array([0, 0, 0, 0] + [1] * 40)
    values = np.array([0.9, 0.0, 0.0, 0.0] + [0.9] + [0.0] * 39)
    shared, source = group_inherit(values, codes)
    assert shared[1] == pytest.approx(0.9) and source[1] == 0          # a small group in which one wallet is implicated
    assert shared[10] == pytest.approx(0.9 * 0.1) and source[10] == 4  # one deposit does not condemn a 40-address service
    assert group_inherit(np.array([]), np.array([], dtype=int))[0].size == 0


@pytest.mark.parametrize("kind", ["wallet", "transaction"])
def test_confidence_is_a_probability_that_grows_with_the_evidence(kind):
    unusual_only, pattern, pattern_and_money, nothing = confidence(
        np.array([[1.0, 0.0, 0.0, 0.0], [0.3, 0.8, 0.0, 0.0], [0.3, 0.8, 0.7, 0.2], [0.0, 0.0, 0.0, 0.0]]), kind)
    assert nothing < 0.05 and unusual_only < 0.1  # rare is not the same as illicit
    assert unusual_only < 0.5 < pattern < pattern_and_money <= 0.99
    assert confidence(np.zeros((1, 4)), kind, np.array([True]))[0] == 1.0  # a known illicit seed
    # No signal may ever speak for innocence: more evidence never lowers the figure.
    base = np.full((1, 4), 0.4)
    assert all(confidence(base + 0.3 * np.eye(4)[[signal]], kind)[0] >= confidence(base, kind)[0] for signal in range(4))
