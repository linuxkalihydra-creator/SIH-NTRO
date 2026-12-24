from __future__ import annotations

import csv
import gzip
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from backend.pipeline.investigation import SNAPSHOT_VERSION, Investigation, label_groups
from backend.pipeline.orchestrator import AnalysisOrchestrator

SIGNAL_NAMES = ("anomaly", "pattern", "taint", "network")
OUTPUT_FILES = ("analysis_summary.json", "wallet_risk_scores.json", "wallet_features.csv", "wallet_clusters.csv", "investigative_leads.json",
                "transaction_alerts.json", "actor_leads.json", "ip_leads.json", "patterns.json", "leads_wallets.csv", "leads_transactions.csv",
                "leads_actors.csv", "leads_ips.csv", "leads_patterns.csv")


def _run(path, tmp_path, **kwargs):
    return AnalysisOrchestrator().run(str(path), output_dir=str(tmp_path / "out"), persist_graph=False, **kwargs)


@pytest.fixture(scope="module")
def csv_result(small_paths, tmp_path_factory):
    seeds = small_paths["seeds"].read_text().split()
    stages = []
    result = AnalysisOrchestrator().run(str(small_paths["csv"]), output_dir=str(tmp_path_factory.mktemp("out")), persist_graph=False, seed_wallets=seeds,
                                        progress=lambda label, fraction: stages.append((label, fraction)))
    result.progress_log = stages
    return result


def test_the_result_does_not_depend_on_the_computer(small_paths, tmp_path):
    """Case reports say that the same capture gives the same result. Python's hash seed changes with every start, and the number of
    threads and the instructions used for sorting and linear algebra with every computer. None of them may decide anything."""
    computers = {"one": {"PYTHONHASHSEED": "1", "OMP_NUM_THREADS": "2"},
                 "other": {"PYTHONHASHSEED": "2", "OMP_NUM_THREADS": "1", "OPENBLAS_CORETYPE": "Nehalem", "NPY_DISABLE_CPU_FEATURES": "X86_V3 X86_V4"}}
    code = ("import sys; from backend.pipeline.orchestrator import AnalysisOrchestrator; "
            "AnalysisOrchestrator().run(sys.argv[1], output_dir=sys.argv[3], persist_graph=False, seed_wallets=open(sys.argv[2]).read().split())")
    running = [subprocess.Popen([sys.executable, "-W", "ignore", "-c", code, small_paths["csv"], small_paths["seeds"], tmp_path / name],
                                cwd=Path(__file__).parents[1], env={**os.environ, **settings}) for name, settings in computers.items()]
    assert [process.wait(timeout=180) for process in running] == [0, 0]
    # The summary holds the time of the analysis; everything else must be the same to the last byte.
    names = [name for name in OUTPUT_FILES if name != "analysis_summary.json"]
    assert [name for name in names if (tmp_path / "one" / name).read_bytes() != (tmp_path / "other" / name).read_bytes()] == []


def test_pipeline_produces_every_model_output(csv_result):
    overview = csv_result.overview
    stats = overview["stats"]
    assert stats["transactions"] == 1500 and stats["observations"] > 1500
    assert stats["actors"] <= stats["entities"] < stats["wallets"]
    assert overview["patterns"]["peeling_chain"] >= 1 and overview["patterns"]["coinjoin"] >= 1
    assert overview["seeds"] and overview["risk_distribution"]["CRITICAL"] >= len(overview["seeds"])
    families = {model["family"] for model in overview["models"]}
    assert families == {"anomaly detection", "entity clustering", "pattern detection", "network correlation", "risk propagation", "risk scoring"}
    wallets = csv_result.investigation.wallets
    assert {"risk_score", "confidence", "entity_id", "actor_id", "cluster_id", "signal_taint", "contrib_anomaly"} <= set(wallets.columns)
    contributions = wallets[[f"contrib_{name}" for name in SIGNAL_NAMES]].sum(axis=1)
    assert (abs(contributions - wallets["risk_score"]) < 0.05).all()
    transactions = csv_result.investigation.transactions
    assert (abs(transactions[[f"contrib_{name}" for name in SIGNAL_NAMES]].sum(axis=1) - transactions["risk_score"]) < 0.05).all()
    assert sum(overview["actor_risk_distribution"].values()) == stats["actors"]
    assert overview["network"]["attributed_share"] > 0.8 and overview["network"]["relay_nodes"] > 0
    assert overview["entity_links"]["co-spend"] > 0 and any(name.startswith("change") for name in overview["entity_links"])
    assert overview["timeline"] and sum(bucket["transactions"] for bucket in overview["timeline"]) == 1500
    assert overview["geography"]["countries"] and overview["ingestion"]["rows"] == stats["observations"]


def test_progress_is_reported_in_order(csv_result):
    fractions = [fraction for _, fraction in csv_result.progress_log]
    assert fractions == sorted(fractions) and fractions[-1] == 1.0 and len(fractions) >= 8
    assert set(csv_result.stage_seconds) == {"ingest", "enrich", "analyse", "graph", "outputs"}


def test_pipeline_evaluates_against_synthetic_labels(csv_result):
    evaluation = csv_result.evaluation
    assert evaluation["labels_available"] is True
    illicit, ordinary = evaluation["illicit"], evaluation["ordinary"]
    assert illicit["reached"] >= 0.85 * illicit["transactions"] and ordinary["reached"] <= 0.02 * ordinary["transactions"]
    by_label = {row["label"]: row for row in evaluation["labels"]}
    # Whoever pays a ransom is a victim: most of these payments are not findings, but the wallets that collect them are.
    assert by_label["RANSOMWARE"]["flagged"] < 0.5 * by_label["RANSOMWARE"]["transactions"] <= by_label["RANSOMWARE"]["reached"]
    assert sum(row["transactions"] for row in evaluation["labels"]) == csv_result.overview["stats"]["transactions"]
    detectors = {item["detector"]: item for item in evaluation["detectors"]}
    assert detectors["coinjoin"]["precision"] == 1.0
    assert detectors["peeling_chain"]["recall"] > 0.9


def test_pipeline_writes_output_files(csv_result):
    out = Path(csv_result.output_dir)
    for name in OUTPUT_FILES:
        assert (out / name).exists(), name
    leads = json.loads((out / "investigative_leads.json").read_text())
    assert leads[0]["reasons"] and next(lead for lead in leads if not lead["is_seed"])["rank"] == 1
    with (out / "leads_ips.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert rows and {"ip", "risk_score", "role", "flagged_wallets"} <= set(rows[0])
    reports = list((out / "reports").glob("wallet_*.md"))
    assert reports and "## Why flagged" in reports[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("key", ["json", "xml"])
def test_formats_are_equivalent(small_paths, tmp_path, csv_result, key):
    result = _run(small_paths[key], tmp_path)
    assert result.overview["stats"] == csv_result.overview["stats"]
    assert result.overview["patterns"] == csv_result.overview["patterns"]


def test_gzip_input_gives_the_same_analysis(small_paths, tmp_path, csv_result):
    packed = tmp_path / "transactions.csv.gz"
    with small_paths["csv"].open("rb") as source, gzip.open(packed, "wb") as target:
        shutil.copyfileobj(source, target)
    result = _run(packed, tmp_path)
    assert result.overview["stats"] == csv_result.overview["stats"] and result.ingestion_statistics["format"] == "csv (gzip)"


def test_pipeline_is_deterministic(small_paths, tmp_path, csv_result):
    again = _run(small_paths["csv"], tmp_path, seed_wallets=small_paths["seeds"].read_text().split()).investigation
    for name in ("wallets", "transactions"):
        first, second = getattr(csv_result.investigation, name), getattr(again, name)
        assert first["risk_score"].equals(second["risk_score"]) and first["confidence"].equals(second["confidence"]), name


def test_pipeline_runs_on_the_minimum_problem_statement_fields(minimal_csv_path, tmp_path):
    result = _run(minimal_csv_path, tmp_path)
    assert result.overview["stats"]["transactions"] == 1500
    assert result.evaluation["labels_available"] is False
    assert result.overview["risk_distribution"] and result.overview["patterns"]["peeling_chain"] >= 1
    assert result.overview["geo_sources"] == {"unresolved": 1500}  # no GeoIP database and no country column


def test_snapshot_restores_the_same_analysis_without_refitting(csv_result):
    investigation = csv_result.investigation
    snapshot = json.loads(json.dumps(investigation.to_snapshot(), default=str))
    assert snapshot["version"] == SNAPSHOT_VERSION
    restored = Investigation.from_snapshot(snapshot)
    assert restored.wallets["risk_score"].tolist() == investigation.wallets["risk_score"].tolist()
    assert restored.transactions["risk_score"].tolist() == investigation.transactions["risk_score"].tolist()
    assert restored.overview["risk_distribution"] == investigation.overview["risk_distribution"]
    lead = investigation.wallet_alerts(1)[0]["wallet_id"]
    assert restored.wallet_detail(lead)["reasons"] == investigation.wallet_detail(lead)["reasons"]
    with pytest.raises(ValueError):
        Investigation.from_snapshot({**snapshot, "version": SNAPSHOT_VERSION - 1})


def test_a_corrected_origin_is_explained_and_survives_storing(csv_result):
    investigation = csv_result.investigation
    assert investigation.overview["network"]["revised_origins"] == len(investigation.revised_origins) > 0
    txid, position = next(iter(investigation.revised_origins.items()))
    restored = Investigation.from_snapshot(json.loads(json.dumps(investigation.to_snapshot(), default=str)))
    for analysis in (investigation, restored):
        detail = analysis.transaction_detail(txid)
        origin, sightings = detail["origin"], detail["observations"]
        assert detail["src_ip"] == origin["ip"] == sightings[position]["src_ip"] != sightings[0]["src_ip"]
        assert (sightings[0]["role"], sightings[position]["role"]) == ("relay heard first", "origin, heard late")
        assert origin["attributed"] and origin["late_seconds"] > 0 and origin["explanation"].startswith("Heard ")


def test_changing_seeds_only_rescores(csv_result, small_paths):
    investigation = csv_result.investigation
    seeds = small_paths["seeds"].read_text().split()
    anomaly = investigation.wallets["anomaly_percentile"].copy()
    with_seeds = investigation.overview["risk_distribution"]
    assert investigation.rescore([]) == [] and investigation.seeds == []
    assert not investigation.wallets["is_seed"].any()
    without = investigation.overview["risk_distribution"]
    assert without["CRITICAL"] + without["HIGH"] < with_seeds["CRITICAL"] + with_seeds["HIGH"]
    assert without["CRITICAL"] + without["HIGH"] > 0                       # structures are found without any seed
    assert investigation.rescore(seeds + ["not_in_dataset"]) == ["not_in_dataset"]
    assert investigation.overview["risk_distribution"] == with_seeds and investigation.wallets["anomaly_percentile"].equals(anomaly)


def test_pipeline_rejects_missing_empty_and_unsupported_input(tmp_path):
    with pytest.raises(FileNotFoundError):
        _run(tmp_path / "missing.csv", tmp_path)
    empty = tmp_path / "empty.csv"
    empty.write_text("timestamp,txid\n", encoding="utf-8")
    with pytest.raises(ValueError):
        _run(empty, tmp_path)
    other = tmp_path / "data.txt"
    other.write_text("x", encoding="utf-8")
    with pytest.raises(ValueError):
        _run(other, tmp_path)


def test_a_tiny_dataset_still_produces_leads(tmp_path):
    rows = [
        {"timestamp": f"2024-01-01T00:0{index}:00Z", "src_ip": "8.8.8.8", "dst_ip": "1.1.1.1", "src_port": 40000, "dst_port": 8333, "txid": f"t{index}",
         "input_addresses": [f"w{index}"], "output_addresses": [f"w{index + 1}", f"c{index}"], "input_amounts": [1.0], "output_amounts": [0.9, 0.0999]}
        for index in range(6)
    ]
    path = tmp_path / "tiny.json"
    path.write_text(json.dumps(rows), encoding="utf-8")
    result = _run(path, tmp_path, seed_wallets=["w0"])
    assert result.overview["stats"]["transactions"] == 6
    top = result.investigation.wallet_alerts(3)
    assert top[0]["wallet_id"] == "w0" and top[0]["is_seed"] and top[1]["signals"]["taint"] > 0


def test_a_laundering_operator_is_never_called_a_service(csv_result):
    """An operator that many people pay looks like a service by its counterparties alone; its structures say otherwise."""
    investigation = csv_result.investigation
    actors = [investigation.actor_alert(actor_id) for actor_id in investigation.actor_frame.index]
    services = [actor for actor in actors if actor["service"]]
    assert services and all(actor["service_score"] >= 0.5 and not actor["patterns"] for actor in services)


@pytest.mark.parametrize("labels, expected", [
    (["RANSOMWARE", "NORMAL", "MIXING_LIKE", ""], ["illicit", "ordinary", "other"]),
    (["Illicit", "licit", "unknown"], ["illicit", "ordinary", "other"]),
    (["non-illicit", "Not Suspicious", "Money Laundering"], ["ordinary", "ordinary", "illicit"]),
    (["1", "0"], ["illicit", "ordinary"]), (["1", "2"], ["illicit", "ordinary"]),  # yes/no, and the Elliptic dataset
    (["1", "2", "3"], ["other"] * 3), (["1"], ["other"]),                          # class numbers nobody explained
])
def test_labels_of_other_datasets_are_understood(labels, expected):
    groups = label_groups(labels)
    assert [groups[label] for label in labels if label] == expected


def test_foreign_labels_do_not_make_the_detectors_look_wrong(small_paths, tmp_path):
    with small_paths["csv"].open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    column = next(name for name in rows[0] if name in ("behavior_type", "label"))
    for row in rows:
        row[column] = {"NORMAL": "licit", "EXCHANGE_LIKE": "licit", "MIXING_LIKE": "unknown"}.get(row[column], "illicit")
    path = tmp_path / "foreign.csv"
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, rows[0])
        writer.writeheader()
        writer.writerows(rows)
    evaluation = _run(path, tmp_path).evaluation
    assert evaluation["detectors"] == [] and evaluation["illicit"]["transactions"] and evaluation["transaction_auc"] > 0.9
