"""The printable case report: complete, traceable to its source, and safe to open."""

import hashlib
import re
from html.parser import HTMLParser

import pytest

from backend.ingestion.service import file_sha256, load_dataset
from backend.pipeline.investigation import Investigation
from backend.pipeline.orchestrator import AnalysisOrchestrator
from backend.pipeline.report import case_report

VOID = {"meta", "br", "col", "link", "img", "hr", "input"}


class Page(HTMLParser):
    """Collects the tags and the text, and checks that every tag is closed."""

    def __init__(self, html):
        super().__init__()
        self.open, self.tags, self.text = [], [], []
        self.feed(html)
        assert self.open == []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, tag

    def handle_data(self, data):
        self.text.append(data)

    def __str__(self):
        return re.sub(r"\s+", " ", " ".join(self.text))


@pytest.fixture(scope="module")
def run(small_paths, tmp_path_factory):
    out = tmp_path_factory.mktemp("report")
    seeds = small_paths["seeds"].read_text().split()
    result = AnalysisOrchestrator().run(small_paths["csv"], output_dir=str(out), seed_wallets=seeds[:2], persist_graph=False)
    return result.investigation, out, small_paths["csv"], seeds[:2]


def test_the_report_names_its_source_settings_and_seeds(run):
    found, out, source, seeds = run
    page = Page((out / "case_report.html").read_text(encoding="utf-8"))
    text = str(page)
    assert hashlib.sha256(source.read_bytes()).hexdigest() == file_sha256(source)
    assert file_sha256(source) in text and source.name in text
    assert found.provenance["version"] in text and "random state 42" in text
    assert all(seed in text for seed in seeds)
    assert "not proof of identity" in text


def test_the_report_covers_the_riskiest_actors_and_who_can_name_them(run):
    found, _, _, _ = run
    page = Page(case_report(found, {"filename": "x.csv"}, leads=3))
    text = str(page)
    for actor_id in found.actor_frame.sort_values("rank").index[:3]:
        assert f"actor {actor_id} " in text
        top = found.actor_detail(actor_id)["top_wallets"][0]["wallet_id"]
        assert top in text
    assert sum(tag == "section" and attrs.get("class") == "lead" for tag, attrs in page.tags) == 3
    riskiest_ip = next(item for item in found.ip_alerts(50) if item["role"] != "relay node")
    assert riskiest_ip["risk_score"] >= 60 and riskiest_ip["ip"] in text
    cash_out = found.wallets[(found.wallets["pattern_kind"] == "cash_out") & (found.wallets["risk_score"] >= 35)]
    if len(cash_out):
        assert cash_out.sort_values("rank").index[0] in text
    single = Page(case_report(found, {"filename": "x.csv"}, actor_ids=["A2"]))
    assert sum(attrs.get("class") == "lead" for _, attrs in single.tags) == 1


def test_the_points_of_a_lead_add_up_to_its_risk(run):
    found, _, _, _ = run
    actor_id = found.actor_frame.sort_values("rank").index[1]
    alert = found.wallet_alert(found.actor_detail(actor_id)["top_wallets"][0]["wallet_id"])
    assert sum(alert["contributions"].values()) == pytest.approx(alert["risk_score"], abs=0.2)
    assert f"Risk {alert['risk_score']:.0f} of 100" in str(Page(case_report(found, {}, actor_ids=[actor_id])))


def test_text_from_the_traffic_is_never_markup(tmp_path):
    """Addresses, TXIDs and file names are chosen by whoever made the traffic."""
    attack = '<script>alert(1)</script><img src=x onerror="alert(1)">'
    rows = ["timestamp,src_ip,dst_ip,src_port,dst_port,txid,input_addresses,output_addresses,input_amounts,output_amounts,geo_country,asn"]
    addresses = [f"wallet{index}{attack if index % 2 else ''}" for index in range(40)]
    for index in range(39):
        cells = [f"2024-01-01T00:{index:02d}:00Z", "8.8.8.8", "1.1.1.1", "5000", "8333", f"tx{index}{attack}", addresses[index], addresses[index + 1], str(10 - index * .01), str(9.99 - index * .01), "US", "1"]
        rows.append(",".join('"' + cell.replace('"', '""') + '"' for cell in cells))
    path = tmp_path / "attack.csv"
    path.write_text("\n".join(rows), encoding="utf-8")
    records, summary = load_dataset(path, include_summary=True)
    assert records
    found = Investigation.build(records, seeds=[addresses[1]], ingestion=summary)
    html = case_report(found, {"filename": f"{attack}.csv"}, leads=20)
    page = Page(html)
    assert "<script" not in html and "alert(1)" in str(page)
    assert {tag for tag, _ in page.tags}.isdisjoint({"script", "img", "iframe", "a", "link", "object"})
    assert not any(name.startswith("on") for _, attrs in page.tags for name in attrs)


def test_a_capture_without_leads_or_seeds_still_gives_a_report(tmp_path):
    rows = ["timestamp,src_ip,dst_ip,src_port,dst_port,txid,input_addresses,output_addresses,input_amounts,output_amounts"]
    rows += [f"2024-01-{index % 28 + 1:02d}T0{index % 10}:00:00Z,8.8.{index}.8,1.1.1.1,5000,8333,tx{index},from{index},to{index},1.0,0.999" for index in range(30)]
    path = tmp_path / "quiet.csv"
    path.write_text("\n".join(rows), encoding="utf-8")
    records, summary = load_dataset(path, include_summary=True)
    text = str(Page(case_report(Investigation.build(records, ingestion=summary), {})))
    assert "No actor reaches HIGH risk." in text and "Who can identify" not in text
