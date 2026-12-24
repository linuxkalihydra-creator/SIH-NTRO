"""Captures unlike ours: another network's ports, senders on ever new IPs, a coarse clock, ids full of odd characters."""

import copy
import json
import random

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.correlation.flows import build_flow_index
from backend.graph.neo4j_client import Neo4jClient
from backend.ingestion.schema import clean_address
from backend.ml.scoring import port_weight, rarity_weight, rotation_weight, wallet_network_signal
from backend.pipeline.exports import safe_name
from backend.pipeline.orchestrator import AnalysisOrchestrator
from scripts.stress_test import Capture, analyse


@pytest.fixture(scope="module")
def capture():
    """People paying each other, with two peeling chains, a layering structure and a mule among them."""
    capture = Capture(5)
    capture.background("utxo", 700)
    for hops in (5, 7):
        capture.peeling_chain(hops)
    capture.layering(6)
    capture.mule(4)
    return capture.finish()


def _changed(capture, change):
    rows = copy.deepcopy(capture.rows)
    for row in rows:
        change(row)
    return rows


def _planted(capture):
    return {address for item in capture.planted for address in item["wallets"]}


def _touched(capture):
    """The planted wallets and whoever was paid by them or paid into them: a flag on one of these is no false alarm."""
    planted = {txid for item in capture.planted for txid in (*item["txids"], *item["funding"])}
    return {address for row in capture.rows if row["txid"] in planted for address in (*row["input_addresses"], *row["output_addresses"])}


def _high(found):
    return set(found.wallets.index[found.wallets["risk_score"] >= 60])


def _said_about(found, wallets):
    return " | ".join(reason["label"] for wallet in wallets for reason in found.wallet_alert(wallet)["reasons"])


# ── what everybody does marks nobody ────────────────────────────────────────
def test_a_habit_counts_only_while_it_is_the_exception():
    assert [rarity_weight(share) for share in (0.0, 0.03, 0.25, 0.375, 0.5, 1.0)] == [1.0, 1.0, 1.0, 0.5, 0.0, 0.0]
    assert port_weight(np.array([])) == 1.0 and port_weight(np.array([1, 0, 0, 0])) == 1.0 and port_weight(np.array([1, 1, 0])) == 0.0
    assert rotation_weight(np.array([9, 9, 9]), np.array([8, 8, 1])) == 1.0             # two of three operators are no majority of a capture
    assert rotation_weight(np.full(40, 9), np.array([8] * 30 + [1] * 10)) == 0.0
    assert rotation_weight(np.array([2] * 40), np.array([2] * 40)) == 1.0               # nobody broadcasts often enough to show the habit
    odd = (np.array([1.0]), np.array([10]), np.array([12]))
    assert wallet_network_signal(*odd)[0] > 0.9 and wallet_network_signal(*odd, 0.0, 0.0)[0] == 0.0


@pytest.mark.parametrize("port", [None, 18333], ids=["random", "testnet"])
def test_ports_that_are_the_rule_mark_nobody(capture, port):
    rng = random.Random(1)
    found = analyse(_changed(capture, lambda row: row.update(dst_port=port or rng.randrange(1024, 65535))))
    high = _high(found)
    assert _planted(capture) <= high <= _touched(capture)
    assert found.overview["network"]["ports_count"] == 0
    ip = found.ip_alerts(1)[0]["ip"]
    actor = found.wallets["actor_id"].iloc[0]
    said = _said_about(found, sorted(high)) + str(found.actor_detail(actor)["reasons"]) + str(found.ip_detail(ip)["reasons"])
    assert "non-standard port" not in said.lower()
    assert "non-standard port" not in str(found.transaction_alert(capture.planted[0]["txids"][0])["reasons"]).lower()


def test_the_same_port_is_evidence_where_others_do_not_use_it(capture):
    chain = capture.planted[0]
    rows = _changed(capture, lambda row: row.update(dst_port=9050) if row["txid"] in chain["txids"] else None)
    found = analyse(rows)
    assert found.overview["network"]["ports_count"] == 1
    assert "non-standard port" in _said_about(found, chain["wallets"]).lower()


# ── a coarse clock ──────────────────────────────────────────────────────────
def _payment(txid, inputs, outputs, when="2026-09-01T10:00:00Z"):
    return {"timestamp": when, "txid": txid, "input_addresses": inputs, "output_addresses": outputs,
            "input_amounts": [1.0] * len(inputs), "output_amounts": [0.9] * len(outputs)}


def test_payments_at_the_same_moment_are_read_in_the_order_the_money_moves():
    chain = [_payment("z", ["a"], ["b"]), _payment("m", ["b"], ["c"]), _payment("a", ["c"], ["d"])]
    for order in (chain, chain[::-1]):
        flows = build_flow_index(order)
        assert [tx.txid for tx in flows.txs] == ["z", "m", "a"]
        assert flows.next_spend("b", flows.txs[0]).txid == "m"
    strangers = [_payment(txid, [f"{txid}1"], [f"{txid}2"]) for txid in ("t3", "t1", "t2")]
    assert [tx.txid for tx in build_flow_index(strangers).txs] == ["t1", "t2", "t3"]    # nothing to go by: a fixed order
    circle = [_payment("c", ["x"], ["y"]), _payment("b", ["y"], ["x"]), _payment("a", ["y"], ["w"])]
    assert sorted(tx.txid for tx in build_flow_index(circle).txs) == ["a", "b", "c"]    # money in a circle: nothing is lost or repeated
    later = [_payment("a", ["b"], ["c"], "2026-09-01T09:00:00Z"), _payment("z", ["a"], ["b"])]
    assert [tx.txid for tx in build_flow_index(later).txs] == ["a", "z"]                # a known order is never changed


def test_structures_are_found_when_the_clock_shows_only_the_hour(capture):
    found = analyse(_changed(capture, lambda row: row.update(timestamp=row["timestamp"][:14] + "00:00Z")))
    planted, high = _planted(capture), _high(found)
    assert len(planted & high) >= 0.9 * len(planted) and high <= _touched(capture)


# ── ids an adversary, or a foreign tool, may write ──────────────────────────
ODD_IDS = ("N/A/{}", "../../etc/{}", "бумажник-{}", "a b\t{}", 'q"uote\r\n{}', "%2F{}", "wallet?x=1#{}", "=1+{}")


def test_ids_with_odd_characters_can_be_reported_and_opened(capture, tmp_path, monkeypatch):
    names = {address: ODD_IDS[number % len(ODD_IDS)].format(number) for number, address in enumerate(sorted(_planted(capture)))}
    rows = _changed(capture, lambda row: row.update({side: [names.get(address, address) for address in row[side]] for side in ("input_addresses", "output_addresses")}))
    path = tmp_path / "odd.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    result = AnalysisOrchestrator().run(path, output_dir=str(tmp_path / "out"), persist_graph=False)
    reports = [item for item in (tmp_path / "out" / "reports").iterdir()]
    assert len(reports) >= len(names) and all(item.is_file() and item.name.isascii() for item in reports)
    assert not [item for item in tmp_path.rglob("*") if item.is_dir() and item.name in ("N", "etc")]

    from backend.api import main
    monkeypatch.setattr(main, "_investigation", lambda dataset_id: result.investigation)
    client = TestClient(main.app)
    from urllib.parse import quote
    shown = {clean_address(name) for name in names.values()}  # on one line, otherwise as written
    assert shown <= set(result.investigation.wallets.index)
    for name in shown:
        if "%" in name:  # the test client decodes a path twice, a real server once
            continue
        detail = client.get(f"/api/wallets/{quote(name, safe='')}", params={"dataset_id": "d"})
        assert detail.status_code == 200 and detail.json()["wallet_id"] == name, name
        sheet = client.get(f"/api/report/wallet/{quote(name, safe='')}", params={"dataset_id": "d"})
        assert sheet.status_code == 200 and "\n" not in sheet.headers["content-disposition"], name


def test_a_seed_is_recognised_however_it_was_copied(capture):
    found = analyse(capture.rows)
    seed = next(address for address in found.wallets.index if address.startswith("bc1"))
    assert found.rescore([f"\u200b{seed.upper()}\n"]) == [] and found.seeds == [seed]


def test_a_file_name_made_from_an_id_is_safe_everywhere():
    assert safe_name("bc1qok") == "bc1qok" and safe_name("N/A/0") == "N-A-0" and safe_name("..") == "--" and safe_name("") == "-"
    assert safe_name("кошелёк") == "-------" and len(safe_name("a" * 500)) == 40


# ── an optional part that breaks ────────────────────────────────────────────
def test_a_graph_database_that_fails_midway_does_not_cost_the_analysis(monkeypatch):
    def fail(*_args, **_kwargs):
        raise RuntimeError("out of disk space")

    monkeypatch.setattr(Neo4jClient, "connect", lambda self: None)
    monkeypatch.setattr(Neo4jClient, "persist_investigation", fail)
    written, message = AnalysisOrchestrator()._persist_graph(object(), "d")
    assert written is False and "out of disk space" in message and "everything else is unaffected" in message
