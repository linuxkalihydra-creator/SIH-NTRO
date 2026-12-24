"""Every way of writing a time that capture tools are known for, and the ones that must not be guessed at."""

import random
from datetime import datetime, timedelta, timezone

import pytest

from backend.monitoring.monitor import Monitor
from backend.monitoring.sources import Batch, FolderSource, ReplaySource
from backend.ingestion.service import build_dataset, load_dataset
from backend.ingestion.timestamps import month_comes_first, parse_timestamp

MOMENT = datetime(2026, 9, 1, 10, 30, tzinfo=timezone.utc)
MIDNIGHT = MOMENT.replace(hour=0, minute=0)


@pytest.mark.parametrize("value", [
    # ISO-8601 and its relatives
    "2026-09-01T10:30:00Z", "2026-09-01 10:30", "2026-09-01T16:00:00+05:30", "2026-09-01 16:00:00 +0530", "2026-09-01 10:30:00 UTC", "2026-09-01 16:00:00 IST",
    "2026-09-01 10:30:00,000", "2026/09/01 10:30:00", "2026.09.01 10:30", "2026-9-1 10:30", "20260901T103000Z",
    # digits only: compact dates and epochs of every size
    "20260901103000", "202609011030", "20260901103000000", "1788258600", "1788258600000", "1788258600000000", "1788258600000000000", 1788258600, 1788258600000,
    20260901103000, 1788258600.0, "1788258600.0", "1.7882586e9",
    # numbers with the year last, and a 12-hour clock
    "01/09/2026 10:30", "01-09-2026 10:30:00", "1.9.2026 10:30", "01/09/26 10:30", "01/09/2026, 10:30:00 AM", "01/09/2026 04:00:00 PM IST",
    # month names: Wireshark, mail headers, C, web servers, people
    "Sep  1, 2026 10:30:00.000000000 UTC", "Sep  1, 2026 16:00:00.000000000 India Standard Time", "Tue, 01 Sep 2026 16:00:00 +0530", "Tue Sep  1 10:30:00 2026",
    "Tue Sep  1 16:00:00 IST 2026", "01/Sep/2026:16:00:00 +0530", "01-Sep-2026 10:30:00", "1st September 2026 10:30",
])
def test_one_moment_in_many_notations(value):
    assert parse_timestamp(value) == MOMENT


def test_details_of_a_time_are_kept():
    assert parse_timestamp("20260901") == parse_timestamp("01/09/2026") == parse_timestamp("Sep 1, 2026") == parse_timestamp("2026-09-01") == MIDNIGHT
    assert parse_timestamp("Sep  1, 2026 10:30:00.123456789 UTC") == parse_timestamp("2026-09-01T10:30:00.123456789Z") == MOMENT.replace(microsecond=123456)
    assert parse_timestamp(1788258600.5) == parse_timestamp("1788258600500") == parse_timestamp("01/09/2026 10:30:00.5") == MOMENT + timedelta(milliseconds=500)
    assert parse_timestamp("01/09/2026 12:30 AM") == MIDNIGHT + timedelta(minutes=30) and parse_timestamp("01/09/2026 12:30 p.m.") == MOMENT + timedelta(hours=2)


def test_epochs_are_exact_in_every_unit():
    """Read as a date with a time behind it, one epoch in 200 used to end up in the Middle Ages."""
    rng = random.Random(1)
    for _ in range(3000):
        seconds = rng.randrange(1_300_000_000, 4_000_000_000)
        expected = datetime.fromtimestamp(seconds, tz=timezone.utc)
        assert all(parse_timestamp(str(seconds * unit)) == expected for unit in (1, 10**3, 10**6, 10**9)), seconds


@pytest.mark.parametrize("value", [
    None, "", True, "yesterday", "12:30", -5, 0, "2026", "2026-13-01", "31/02/2026", "Foo 1, 2026", "01/09/2026 25:00", "01/09/2026 13:30 PM", "2026-09-01 10:30 XYZ", "²",
    "1970-01-01T00:00:00Z", "2008-01-01", "2150-01-01", "0001-01-01T00:00:00+05:30", "9999-12-31T23:59:59-05:30",  # no Bitcoin then
    float("inf"), float("nan"), "1e999", 10**400, "1" * 5000, "a" * 5000, [1], {},
])
def test_what_is_no_time_in_the_life_of_bitcoin_is_refused(value):
    assert parse_timestamp(value) is None


def _days(pattern, first, count):
    return [(datetime(2026, 9, first) + timedelta(days=day)).strftime(pattern) for day in range(count)]


@pytest.mark.parametrize("values, expected", [
    (_days("%d/%m/%Y %H:%M", 1, 30), False), (_days("%m/%d/%Y %H:%M", 1, 30), True),
    (_days("%m/%d/%Y", 1, 10), True),                                      # ten days in a row, not the 9th of ten different months
    (_days("%d/%m/%Y", 1, 10), False), (["09/01/2026"] * 5, False),        # nothing to go by: the day comes first
    (["13/09/2026", *_days("%m/%d/%Y", 1, 30)], True),                     # one wrong row does not decide
    (["", None, "x", *_days("%m/%d/%Y %I:%M %p", 1, 30)], True),
    (_days("%Y-%m-%d", 1, 30), None), ([1788258600] * 50, None), ([], None),
])
def test_the_file_as_a_whole_decides_whether_the_month_comes_first(values, expected):
    assert month_comes_first(values) is expected


def test_a_file_in_american_notation_keeps_its_days_in_order(tmp_path):
    path = tmp_path / "us.csv"
    path.write_text("timestamp,txid,input_addresses,output_addresses,input_amounts,output_amounts\n"
                    + "".join(f"{stamp},t{number},a{number},b{number},1,0.9\n" for number, stamp in enumerate(_days("%m/%d/%Y %H:%M", 1, 30))), encoding="utf-8")
    records, summary = load_dataset(path, include_summary=True)
    assert summary["invalid_records"] == 0
    assert [record["timestamp"][:10] for record in records] == _days("%Y-%m-%d", 1, 30)
    contradiction, summary = build_dataset([{"timestamp": stamp, "txid": stamp, "input_addresses": "a", "output_addresses": "b"} for stamp in [*_days("%m/%d/%Y", 1, 30), "30/09/2026"]])
    assert len(contradiction) == 30 and summary["invalid_records"] == 1  # refused, not read the other way round


def test_a_replay_and_a_monitor_keep_the_order_the_whole_file_uses(tmp_path):
    path = tmp_path / "us.csv"
    path.write_text("timestamp,txid,input_addresses,output_addresses,input_amounts,output_amounts\n"
                    + "".join(f"{stamp},t{number},a{number},b{number},1,0.9\n" for number, stamp in enumerate(_days("%m/%d/%Y %H:%M", 1, 30))), encoding="utf-8")
    source = ReplaySource(path, history=0.0, batches=30, interval=0)
    monitor = Monitor(source)
    assert source.month_first is True and monitor.builder.month_first is True  # the first slice, 09/01/2026, could not tell
    order = [row["txid"] for batch in source.slices for row in batch.rows]
    assert order == [f"t{number}" for number in range(30)]


def test_a_watched_folder_learns_the_order_from_what_arrives(tmp_path):
    monitor = Monitor(FolderSource(tmp_path))
    rows = [{"timestamp": stamp, "txid": f"t{number}", "input_addresses": "a", "output_addresses": "b", "input_amounts": "1", "output_amounts": "0.9"}
            for number, stamp in enumerate(_days("%m/%d/%Y", 1, 30))]
    monitor._analyse = lambda *_: []
    monitor._take([Batch("one.csv", rows)])
    assert monitor.builder.invalid == 0
    assert [record["timestamp"][:10] for record in monitor.builder.records.values()] == _days("%Y-%m-%d", 1, 30)
