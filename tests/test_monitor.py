"""Live monitoring: traffic that arrives in pieces, and alerts for what is new."""

import json
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend.ingestion.service import DatasetBuilder, build_dataset
from backend.monitoring.monitor import RANK, Monitor, load_alerts, load_state
from backend.monitoring.sources import FolderSource, ReplaySource


def _row(number: int, **changes) -> dict:
    return {"timestamp": f"2024-01-01T{number // 60:02d}:{number % 60:02d}:00Z", "src_ip": "8.8.8.8", "dst_ip": "1.1.1.1", "src_port": 40000, "dst_port": 8333,
            "txid": f"tx{number}", "input_addresses": [f"in{number}"], "output_addresses": [f"out{number}"], "input_amounts": [1.0], "output_amounts": [0.9], **changes}


def _settled(source: FolderSource) -> list:
    """Two polls: the first notices a change, the second finds the file at rest."""
    assert source.poll() == []
    return source.poll()


# ── sources ─────────────────────────────────────────────────────────────────
def test_a_watched_folder_yields_each_row_once(tmp_path):
    source = FolderSource(tmp_path)
    assert source.poll() == [] and not source.exhausted
    log = tmp_path / "probe.jsonl"
    log.write_text("".join(json.dumps(_row(n)) + "\n" for n in range(3)), encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not a capture", encoding="utf-8")
    (tmp_path / ".partial.csv").write_text("x", encoding="utf-8")
    first = _settled(source)
    assert [batch.name for batch in first] == ["probe.jsonl"] and [row["txid"] for row in first[0].rows] == ["tx0", "tx1", "tx2"]
    assert source.poll() == []                                      # nothing changed
    with log.open("a", encoding="utf-8") as handle:                 # the probe appends to the same file
        handle.write(json.dumps(_row(3)) + "\n")
    assert [row["txid"] for row in _settled(source)[0].rows] == ["tx3"]
    log.write_text("".join(json.dumps(_row(n)) + "\n" for n in range(10, 16)), encoding="utf-8")  # a new, larger file under the old name
    assert [row["txid"] for row in _settled(source)[0].rows] == [f"tx{n}" for n in range(10, 16)]
    assert log.exists()                                             # files are left alone
    again = FolderSource(tmp_path, json.loads(json.dumps(source.ledger)))
    assert again.poll() == [] and again.poll() == []                # the ledger survives a restart


def test_a_file_that_is_still_being_written_is_left_until_it_rests(tmp_path):
    source, path = FolderSource(tmp_path), tmp_path / "capture.jsonl"
    for n in range(3):
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(_row(n)) + "\n")
        assert source.poll() == []
    assert len(source.poll()[0].rows) == 3


def test_a_damaged_file_is_reported_and_does_not_stop_the_rest(tmp_path):
    source = FolderSource(tmp_path)
    (tmp_path / "a.json").write_text("[" + json.dumps(_row(0)) + ", {broken", encoding="utf-8")
    (tmp_path / "b.jsonl").write_text(json.dumps(_row(1)) + "\n", encoding="utf-8")
    damaged, good = _settled(source)
    assert damaged.problem and [row["txid"] for row in damaged.rows] == ["tx0"]  # what could be read is kept
    assert not good.problem and len(good.rows) == 1
    assert source.poll() == []                                                   # and it is not read over and over again
    missing = FolderSource(tmp_path / "nowhere").poll()
    assert len(missing) == 1 and "cannot be read" in missing[0].problem


def test_a_replay_hands_over_every_row_once_in_time_order(tmp_path):
    path = tmp_path / "capture.jsonl"
    order = [7, 0, 95, 3, 50, 99, 60, 61, 20, 88]
    path.write_text("".join(json.dumps(_row(n)) + "\n" for n in order), encoding="utf-8")
    source = ReplaySource(path, history=0.5, batches=5, interval=0)
    arrivals = []
    while not source.exhausted:
        arrivals += source.poll()
    assert len(arrivals) == source.total and source.poll() == []
    received = [int(row["txid"][2:]) for batch in arrivals for row in batch.rows]
    assert received == sorted(order) and [int(row["txid"][2:]) for row in arrivals[0].rows] == [0, 3, 7, 20]
    slow = ReplaySource(path, interval=60)
    assert slow.poll() and slow.poll() == [] and 0 < slow.seconds_to_next() <= 60
    (tmp_path / "empty.csv").write_text("timestamp,txid\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ReplaySource(tmp_path / "empty.csv")


# ── a capture that grows ────────────────────────────────────────────────────
@pytest.mark.parametrize("satoshi", [False, True])
def test_a_capture_built_in_pieces_equals_one_built_at_once(satoshi):
    scale = 100_000_000 if satoshi else 1
    rows = [_row(n, input_amounts=[n * scale + scale], output_amounts=[n * scale + scale // 2 if satoshi else n + 0.5]) for n in range(1, 30)]
    rows += [_row(n, src_ip="9.9.9.9", timestamp=f"2024-01-01T00:{n:02d}:01Z", input_amounts=rows[n - 1]["input_amounts"],
                  output_amounts=rows[n - 1]["output_amounts"]) for n in range(1, 10)]
    whole, summary = build_dataset(rows)
    builder = DatasetBuilder()
    for start in range(0, len(rows), 9):
        for number, row in enumerate(rows[start:start + 9]):
            builder.add(row, start + number + 1)
        records, pieces = builder.finish()
    assert records == whole and pieces == summary
    assert max(records[-1]["input_amounts"]) < 100 and pieces["conflicting_rows"] == 0
    assert builder.trim(12) == 17 and [record["txid"] for record in builder.finish()[0]] == [f"tx{n}" for n in range(18, 30)]


# ── alerts ──────────────────────────────────────────────────────────────────
@pytest.fixture(scope="module")
def replay(small_world, small_paths, tmp_path_factory):
    """The small capture monitored from 40 % on, in three arrivals; one seed is only used later in the capture."""
    records, _, truth = small_world
    seeds = truth["seed_wallets"]
    first_use = {}
    for record in records:
        for address in (*record["input_addresses"], *record["output_addresses"]):
            first_use.setdefault(address, record["timestamp"])
    cut = records[int(len(records) * 0.5)]["timestamp"]
    late = next(address for address, item in truth["wallets"].items() if first_use[address] > cut and item["illicit"])
    directory = tmp_path_factory.mktemp("monitored")
    monitor = Monitor(ReplaySource(small_paths["csv"], history=0.4, batches=3, interval=0), directory=directory, seeds=[*seeds, late, "never_seen"])
    monitor.prepare()
    before = monitor.status()
    steps = []
    while not monitor.source.exhausted:
        steps.append(monitor.step())
    return monitor, before, steps, late


def test_history_is_known_and_only_new_leads_raise_alerts(replay, small_world):
    monitor, before, steps, _ = replay
    truth = small_world[2]["wallets"]
    assert before["ready"] and before["alert_count"] == 0 and len(monitor.arrivals) == 4 and monitor.arrivals[0]["history"]
    assert len(monitor.investigation.records) == 1500 and [alert for step in steps for alert in step] == monitor.alerts
    alerts = [alert for alert in monitor.alerts if alert["focus_type"] == "wallet" and alert["kind"] != "watchlist"]
    assert len(alerts) >= 5 and [alert["id"] for alert in monitor.alerts] == list(range(1, len(monitor.alerts) + 1))
    for alert in alerts:
        assert RANK[alert["level"]] >= RANK["HIGH"] and alert["title"] and alert["reasons"] and alert["focus_id"] in alert["addresses"]
        assert alert["first_activity"] <= alert["last_activity"] <= alert["capture_time"] and 0 < alert["confidence"] <= 1
    right = [truth[alert["focus_id"]]["illicit"] or bool(truth[alert["focus_id"]].get("cashout_for")) for alert in alerts]
    assert sum(right) / len(right) >= 0.8
    # Nothing is reported twice: a wallet comes back only when its level has risen.
    last: dict[str, int] = {}
    levels = monitor.investigation.wallets["risk_level"]
    for alert in alerts:
        assert alert["focus_id"] not in last or RANK[alert["level"]] > last[alert["focus_id"]]
        last[alert["focus_id"]] = RANK[alert["level"]]
    # Nothing is missed: whatever is HIGH now was history or has been alerted.
    assert {address for address in levels.index if RANK[levels[address]] >= RANK["HIGH"]} <= set(monitor.book.known)


def test_an_alert_counts_the_same_money_only_once(replay):
    """In a chain every hop receives nearly the whole sum again; what the wallets took in from others is the honest figure."""
    monitor = replay[0]
    flows = monitor.investigation.flows
    passed_on = 0
    for alert in (alert for alert in monitor.alerts if alert["focus_type"] == "wallet" and alert["wallets"] == len(alert["addresses"])):
        own, until = set(alert["addresses"]), datetime.fromisoformat(alert["last_activity"]).timestamp() + 1
        from_others = every_hop = 0.0
        for tx in (tx for tx in flows.txs if tx.ts < until):
            amount = sum(amount for address, amount in tx.outputs if address in own)
            every_hop += amount
            from_others += amount if own.isdisjoint(tx.input_addresses) else 0.0
        assert alert["received"] == pytest.approx(from_others, abs=1e-6)
        passed_on += every_hop > from_others * 1.01
    assert passed_on   # the capture has at least one chain in which it makes a difference


def test_new_traffic_is_judged_by_what_was_normal_before(replay):
    monitor, before, _, _ = replay
    assert before["model_transactions"] < 900 and monitor.fitted_on in (before["model_transactions"], *range(1000, 1501))
    assert monitor.investigation.models and monitor.investigation.wallets["anomaly_percentile"].max() > 0.95


def test_a_watched_wallet_raises_an_alert_when_it_appears(replay):
    monitor, before, _, late = replay
    assert set(before["seeds_waiting"]) == {late, "never_seen"} and monitor.status()["seeds_waiting"] == ["never_seen"]
    raised = [alert for alert in monitor.alerts if alert["kind"] == "watchlist"]
    assert [alert["focus_id"] for alert in raised] == [late] and raised[0]["level"] == "CRITICAL"


def test_monitoring_continues_after_a_restart_without_repeating_itself(replay, tmp_path):
    monitor, _, _, _ = replay
    state = load_state(monitor.directory)
    assert state["status"]["alert_count"] == len(monitor.alerts) == len(load_alerts(monitor.directory)) and state["seeds"] == monitor.seeds
    resumed = Monitor(FolderSource(tmp_path), directory=monitor.directory, seeds=state["seeds"])
    resumed.prepare()
    assert resumed.alerts == monitor.alerts and len(resumed.investigation.records) == 1500
    assert resumed.book.next_id == len(monitor.alerts) + 1 and resumed.batches > monitor.alerts[-1]["batch"]
    (tmp_path / "junk.jsonl").write_text('{"txid": ""}\n', encoding="utf-8")
    assert resumed.step() == [] and resumed.step() == [] and resumed.arrivals[-1]["rejected"] == 1


def test_a_failing_monitor_says_so(tmp_path):
    monitor = Monitor(FolderSource(tmp_path), baseline=tmp_path / "missing.csv").start()
    monitor._thread.join(20)
    assert monitor.state == "failed" and "missing.csv" in monitor.status()["error"]


# ── API ─────────────────────────────────────────────────────────────────────
@pytest.fixture
def client():
    from backend.api.main import app

    return TestClient(app)


def _wait(client, dataset_id, done, seconds=90):
    deadline = time.time() + seconds
    while time.time() < deadline:
        status = client.get(f"/monitor/{dataset_id}").json()
        if done(status):
            return status
        time.sleep(0.2)
    raise AssertionError(status)


def test_replay_through_the_api(client, tiny_paths):
    with tiny_paths["csv"].open("rb") as handle:
        dataset_id = client.post("/datasets/upload", files={"file": ("capture.csv", handle, "text/csv")}).json()["dataset_id"]
    seeds = tiny_paths["seeds"].read_text().split()
    assert client.get("/monitor").json()["active"] is None and client.get(f"/monitor/{dataset_id}").status_code == 404
    started = client.post("/monitor", json={"mode": "replay", "dataset_id": dataset_id, "seed_wallets": seeds, "batches": 2, "interval_seconds": 0.2, "history": 0.3, "threshold": "MEDIUM"})
    assert started.status_code == 201 and started.json()["dataset_id"] != dataset_id
    live = started.json()["dataset_id"]
    assert client.get("/monitor").json()["active"]["dataset_id"] == live
    assert client.post("/monitor", json={"mode": "folder"}).status_code == 409   # one at a time
    assert client.delete(f"/datasets/{live}").status_code == 409 and client.post("/analyze", json={"dataset_id": live}).status_code == 409
    _wait(client, live, lambda status: status["ready"])
    assert client.get("/overview", params={"dataset_id": live}).json()["live"] is True    # readable while it is growing
    status = _wait(client, live, lambda status: not status["active"])
    assert status["state"] == "finished" and status["transactions"] == 500 and status["arrival_count"] == 3
    alerts = client.get(f"/monitor/{live}/alerts").json()
    assert len(alerts) == status["alert_count"] > 0 and alerts == sorted(alerts, key=lambda alert: (-alert["batch"], alert["id"]))
    known = alerts[-1]["id"]
    assert client.get(f"/monitor/{live}/alerts", params={"after": known}).json() == [alert for alert in alerts if alert["id"] > known]
    table = client.get(f"/monitor/{live}/alerts.csv")
    assert table.headers["content-type"].startswith("text/csv") and len(table.text.splitlines()) == len(alerts) + 1
    # Afterwards it is an analysed dataset like any other, also after a restart of the service.
    from backend.api import main
    main._cache.clear()
    main._monitor.update(dataset_id=None, monitor=None)
    assert client.get(f"/datasets/{live}").json()["analysis_status"] == "completed"
    assert client.get("/overview", params={"dataset_id": live}).json()["stats"]["transactions"] == 500
    assert client.get(f"/monitor/{live}").json()["state"] == "finished" and client.get(f"/monitor/{live}/alerts").json() == alerts
    assert client.post(f"/monitor/{live}/stop").status_code == 409


def test_watching_the_inbox_through_the_api(client, tmp_path):
    from backend.api import main

    started = client.post("/monitor", json={"mode": "folder", "threshold": "MEDIUM", "seed_wallets": ["in7"]}).json()
    live, inbox = started["dataset_id"], tmp_path / "inbox"
    assert started["folder"] == str(inbox) == client.get("/monitor").json()["inbox"] and inbox.is_dir()
    main._monitor["monitor"].poll_seconds = 0.05
    assert client.get("/overview", params={"dataset_id": live}).status_code == 409          # nothing has arrived yet
    (inbox / "first.jsonl").write_text("".join(json.dumps(_row(n)) + "\n" for n in range(12)), encoding="utf-8")
    status = _wait(client, live, lambda status: status["ready"])
    assert status["transactions"] == 12 and [alert["focus_id"] for alert in client.get(f"/monitor/{live}/alerts").json() if alert["kind"] == "watchlist"] == ["in7"]
    changed = client.put(f"/datasets/{live}/seeds", json={"seed_wallets": ["in7", "in20"]}).json()  # one of them is not in the traffic yet
    assert changed["unknown_seeds"] == ["in20"] and client.get(f"/monitor/{live}").json()["seeds_waiting"] == ["in20"]
    (inbox / "second.jsonl").write_text("".join(json.dumps(_row(n)) + "\n" for n in range(12, 24)), encoding="utf-8")
    status = _wait(client, live, lambda status: status["transactions"] == 24)
    assert client.get(f"/monitor/{live}/alerts").json()[0]["focus_id"] == "in20" and status["seeds_waiting"] == []
    assert client.post(f"/monitor/{live}/stop").json()["state"] == "stopped"
    resumed = client.post("/monitor", json={"mode": "folder", "dataset_id": live}).json()     # goes on where it stopped
    assert resumed["dataset_id"] == live
    status = _wait(client, live, lambda status: status["ready"])
    assert status["transactions"] == 24 and status["seeds"] == 2 and status["alert_count"] == len(client.get(f"/monitor/{live}/alerts").json())
    assert client.post(f"/monitor/{live}/stop").status_code == 200
    assert client.delete(f"/datasets/{live}").json()["deleted"]
    assert client.post("/monitor", json={"mode": "replay"}).status_code == 422
