"""Files the way other programs, and other teams, write them. The same two transactions must come out of every one."""

import codecs
import csv
import gzip
import io
import json
import time

import pytest

from backend.ingestion.readers import read_json, read_rows
from backend.ingestion.schema import clean_address, clean_txid, parse_amount, parse_int, parse_list, split_parties
from backend.ingestion.service import build_dataset, load_dataset

FIRST = {"timestamp": "2026-09-01T10:30:00Z", "src_ip": "8.8.8.8", "dst_ip": "1.1.1.1", "src_port": 40000, "dst_port": 8333, "txid": "t1",
         "input_addresses": ["a", "b"], "output_addresses": ["c", "d"], "input_amounts": [1.0, 0.5], "output_amounts": [1.2, 0.29]}
SECOND = {**FIRST, "timestamp": "2026-09-01T10:40:00Z", "txid": "t2", "input_addresses": ["c"], "output_addresses": ["e"], "input_amounts": [1.2], "output_amounts": [1.19]}
ROWS = [FIRST, SECOND]


def sheet(delimiter=",", lists=json.dumps, columns=None):
    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    writer.writerow(columns or FIRST)
    writer.writerows([lists(value) if isinstance(value, list) else value for value in row.values()] for row in ROWS)
    return out.getvalue()


def element(row, fields_last=False, tag="transaction"):
    """A transaction whose inputs name the transaction they spend, as every node describes them."""
    fields = "".join(f"<{key}>{value}</{key}>" for key, value in row.items() if not isinstance(value, list))
    sides = "".join(f"<{side}s>" + "".join(f"<{side}><txid>earlier</txid><vout>0</vout><address>{address}</address><amount>{amount}</amount></{side}>"
                                          for address, amount in zip(row[f"{side}_addresses"], row[f"{side}_amounts"])) + f"</{side}s>" for side in ("input", "output"))
    return f"<{tag}>{sides + fields if fields_last else fields + sides}</{tag}>"


def read(tmp_path, name, data):
    path = tmp_path / name
    data = data if isinstance(data, bytes) else data.encode("utf-8")
    path.write_bytes(gzip.compress(data) if name.endswith(".gz") else data)
    return load_dataset(path, include_summary=True)


def check(records, summary, rejected=0):
    assert [record["txid"] for record in records] == ["t1", "t2"] and summary["invalid_records"] == rejected, summary["rejected"]
    first, second = records
    assert first["timestamp"] == "2026-09-01T10:30:00+00:00" and (first["src_ip"], first["src_port"], first["dst_port"]) == ("8.8.8.8", 40000, 8333)
    assert (first["input_addresses"], first["input_amounts"]) == (["a", "b"], [1.0, 0.5]) and (first["output_addresses"], first["output_amounts"]) == (["c", "d"], [1.2, 0.29])
    assert (second["input_addresses"], second["output_amounts"]) == (["c"], [1.19]) and first["fee"] == second["fee"] == 0.01


@pytest.mark.parametrize("data", [
    sheet().encode("utf-8-sig"), sheet().encode("utf-16"), sheet().encode("utf-16-le"), sheet().encode("utf-16-be"),       # Windows
    sheet().replace("\n", "\r\n"), sheet().replace("\n", "\r"),
    "\n\n  \n" + sheet(), "sep=;\n" + sheet(";"), "Bitcoin capture of 1 September,,,\n" + sheet(), "# sensor 4\n# 1 September\n" + sheet(), "#" + sheet(),
    sheet("|", lambda items: ";".join(map(str, items))), sheet("\t"),
    sheet(lists=str), sheet(lists=lambda items: "[" + " ".join(map(repr, items)) + "]"), sheet(lists=lambda items: "{" + ",".join(map(str, items)) + "}"),   # Python, NumPy, PostgreSQL
    "\n".join([",".join(FIRST), *(",".join(map(str, row.values())) for row in ROWS)]),                                      # lists without quotes
    sheet(columns=["ts", "id.orig_h", "id.resp_h", "id.orig_p", "id.resp_p", "txid", "vin", "vout", "input_amounts", "output_amounts"]),   # Zeek
])
def test_csv_dialects(tmp_path, data):
    check(*read(tmp_path, "capture.csv", data))


def test_text_encodings_also_inside_gzip(tmp_path):
    check(*read(tmp_path, "capture.csv.gz", sheet().encode("utf-16")))
    check(*read(tmp_path, "capture.json", codecs.BOM_UTF8 + json.dumps(ROWS).encode()))


@pytest.mark.parametrize("data", [
    json.dumps({"meta": {"n": 2}, "transactions": ROWS}), json.dumps({"transactions": ROWS, "meta": {"n": 2}}, indent=2), json.dumps({"capture": ROWS}),
    json.dumps({"result": {"count": 2}, "data": "2026-09-01", "events": [{"type": "start"}], "transactions": ROWS}),       # only one of these is the list
    json.dumps({"status": "ok", "result": {"data": {"transactions": ROWS}}}), json.dumps({"confirmed": [FIRST], "mempool": [SECOND]}),
    json.dumps(FIRST, indent=2) + "\n" + json.dumps(SECOND, indent=2), json.dumps(FIRST) + "\n" + json.dumps(SECOND),
    json.dumps({"transactions": [FIRST]}) + "\n" + json.dumps({"transactions": [SECOND]}),
])
def test_json_layouts(tmp_path, data):
    check(*read(tmp_path, "capture.json", data))


@pytest.mark.parametrize("data, rejected", [
    (json.dumps(FIRST) + "\n" + json.dumps(SECOND) + '\n{"txid": "t3", "timest', 1),                    # the writer was stopped
    ('oops{"txid": 1\n' + json.dumps(FIRST) + "\r\n\r\n" + json.dumps(SECOND), 1),
    (json.dumps(FIRST) + '\n{"note": "log rotated"}\n[]\n17\n' + json.dumps(SECOND), 3),
])
def test_a_damaged_line_costs_one_row_and_not_the_file(tmp_path, data, rejected):
    check(*read(tmp_path, "capture.jsonl", data), rejected)


def test_entries_that_are_no_records_are_counted(tmp_path):
    records, summary = read(tmp_path, "capture.json", json.dumps([FIRST, None, "text", 5, SECOND]))
    check(records, summary, rejected=3)
    assert summary["rejected"] == {"Row is not a record": 3} and summary["rows"] == 5


def test_nodes_and_explorers_put_address_and_amount_on_different_levels(tmp_path):
    common = {"time": 1788258600, "src_ip": "8.8.8.8", "dst_ip": "1.1.1.1", "src_port": 40000, "dst_port": 8333}
    core = {**common, "txid": "t1", "vin": [{"txid": "p", "prevout": {"scriptpubkey_address": "a", "value": 1.0}}, {"txid": "q", "prevout": {"scriptpubkey_address": "b", "value": 0.5}}],
            "vout": [{"value": 1.2, "n": 0, "scriptPubKey": {"address": "c"}}, {"value": 0.29, "n": 1, "scriptPubKey": {"addresses": ["d"]}}, {"value": 0, "n": 2, "scriptPubKey": {"type": "nulldata"}}]}
    check(*read(tmp_path, "capture.json", json.dumps([core, SECOND])))


@pytest.mark.parametrize("data", [
    f"<transactions>{element(FIRST)}{element(SECOND)}</transactions>", f"<transactions>{element(FIRST, True)}{element(SECOND, True)}</transactions>",
    f'<records hash="checksum of the file">{element(FIRST, tag="tx")}{element(SECOND, tag="tx")}</records>',
    f"<capture><meta><hash>checksum</hash></meta><list>{element(FIRST)}{element(SECOND)}</list></capture>",
    f'<?xml version="1.0" encoding="UTF-16"?><transactions>{element(FIRST)}{element(SECOND)}</transactions>'.encode("utf-16"),
])
def test_xml_inputs_belong_to_the_transaction_around_them(tmp_path, data):
    check(*read(tmp_path, "capture.xml", data))


@pytest.mark.parametrize("data, complaint", [
    ('[{"txid": "a" "b"}]', "near character 15: Expecting ',' delimiter"), ('[{"txid": "t1"', "near character 15"), ("[" * 100_000, "nested too deeply"),
    ('{"data":' * 100_000, "nested too deeply"), ('{"a": 1}', "does not contain a 'transactions' list"), ("42", "Expected a list"), ('{"a": 1', "not closed"),
])
def test_broken_json_is_refused_with_the_place(tmp_path, data, complaint):
    (tmp_path / "broken.json").write_text(data, encoding="utf-8")
    with pytest.raises(ValueError, match=complaint):
        list(read_json(tmp_path / "broken.json"))


def test_large_files_take_time_in_proportion(tmp_path):
    """A list inside an object used to be decoded again with every megabyte read, and one id in every row compared with all rows before."""
    many = [{**FIRST, "txid": f"t{index}", "note": "x" * 300} for index in range(12_000)]
    (tmp_path / "big.json").write_text(json.dumps({"meta": 1, "capture": many}), encoding="utf-8")
    started = time.perf_counter()
    assert sum(1 for _ in read_rows(tmp_path / "big.json")) == 12_000
    records, summary = build_dataset([{**FIRST, "src_port": index} for index in range(12_000)] * 2)
    assert len(records) == 1 and (summary["observations"], summary["duplicates"]) == (12_000, 12_000)
    assert time.perf_counter() - started < 10  # about 1.5 s; minutes before


# ── what stands for "nothing" ───────────────────────────────────────────────
def test_placeholders_are_not_values():
    """Read as an id, "N/A" would be one transaction seen thousands of times; read as a wallet, one that deals with everybody."""
    records, summary = build_dataset([FIRST, {**SECOND, "txid": "N/A"}, {**SECOND, "txid": "nan"}, {**SECOND, "txid": None}, {**SECOND, "geo_country": "NA", "asn": "null", "fee": "-"}])
    check(records, summary, rejected=3)
    assert records[1]["geo_country"] == "NA" and records[1]["asn"] == 0  # Namibia is a country
    (mined,), _ = build_dataset([{**SECOND, "input_addresses": ["coinbase"], "input_amounts": [1.19]}])
    assert mined["input_addresses"] == [] and mined["output_addresses"] == ["e"] and mined["fee"] == 0


def test_what_nobody_can_see_is_no_part_of_an_id():
    address = "bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"
    copies = (address.upper(), f"\ufeff{address}\n", f"{address[:8]}\u200b{address[8:]}")                             # from a QR code, a file, a web page
    assert [clean_address(copy) for copy in copies] == [address] * 3 and clean_txid("AB" * 32) == "ab" * 32
    assert clean_address("1BoatSLRHtKNngkdXEeobR76b53LETtpyT") == "1BoatSLRHtKNngkdXEeobR76b53LETtpyT"              # older addresses tell capitals apart
    assert clean_txid("Tx\t7\r\nA") == "Tx 7 A" and clean_address("wallet  7") == "wallet  7"
    records, summary = build_dataset([{**FIRST, "txid": "\u200b"}, {**FIRST, "behavior_type": "peeling\ud800 chain", "no\ud800te": 1, **{f"extra {number}": 1 for number in range(120)}}])
    assert summary["rejected"] == {"No transaction id": 1} and records[0]["behavior_type"] == "peeling chain"
    assert summary["unmapped_columns"][:2] == ["note", "extra 0"] and summary["unmapped_columns"][-1] == "… and 21 more"
    json.dumps([records, summary], ensure_ascii=False).encode("utf-8")                                              # half a character would stop this


def test_an_unnamed_wallet_leaves_the_other_amounts_where_they_belong():
    (record,), summary = build_dataset([{**FIRST, "output_addresses": ["c", "N/A", "d"], "output_amounts": [1.2, 0.09, 0.2]}])
    assert (record["output_addresses"], record["output_amounts"], record["fee"]) == (["c", "d"], [1.2, 0.2], 0.01)  # what the unnamed one got is not a fee
    assert summary["warnings"] == {"Some wallets have no address in the file (left out; their amounts still count for the fee)": 1}


def test_odd_values_cost_a_field_or_a_row_and_never_the_import():
    odd = [("src_port", "Infinity"), ("src_port", "1e999"), ("dst_port", float("inf")), ("asn", "Infinity"), ("src_port", "²"), ("src_ip", "1.2.3.4:²"),
           ("input_addresses", "[" * 100_000 + "]" * 100_000), ("script_type", ["P2PKH", "P2TR", "P2PKH"])]
    records, summary = build_dataset([{**FIRST, "txid": f"{key}{index}", key: value} for index, (key, value) in enumerate(odd)] + [{**FIRST, "timestamp": "0001-01-01T00:00:00+05:30"}])
    assert len(records) == len(odd) and summary["invalid_records"] == 1
    assert records[0]["src_port"] == 0 and records[3]["asn"] == 0 and records[-1]["script_type"] == "P2PKH, P2TR"
    assert summary["warnings"]["Source port out of range (set to 0)"] == 3


def test_a_failure_while_reading_a_row_is_contained(monkeypatch):
    import backend.ingestion.service as service

    original = service.normalize_row
    monkeypatch.setattr(service, "normalize_row", lambda raw, mapping: 1 / 0 if raw["txid"] == "t2" else original(raw, mapping))
    records, summary = build_dataset(ROWS)
    assert [record["txid"] for record in records] == ["t1"] and summary["rejected"] == {"Row could not be interpreted": 1}


def test_lists_and_numbers():
    assert parse_list("['a' 'b'\n 'c']") == ["a", "b", "c"] and parse_list("[0.5 0.25]") == ["0.5", "0.25"] and parse_list("{a,b}") == ["a", "b"] and parse_list("{'b', 'a'}") == ["b", "a"]
    assert split_parties("[{'address': 'a', 'amount': 2}]") == (["a"], [2]) and split_parties([["a"], ["b"]]) == (["a", "b"], None)
    assert parse_amount("1,234,567") == 1234567 and parse_amount("1,234.5") == 1234.5 and parse_amount("0,25 BTC") == 0.25
    assert parse_int("AS15169 Google LLC") == 15169 and parse_int(float("nan")) == 0 and parse_int("8333.0") == 8333
    with pytest.raises(ValueError):
        parse_int(float("inf"))
