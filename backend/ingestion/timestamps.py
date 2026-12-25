"""Read the times that capture tools write.

Each way of writing a time is recognised by its shape, so one text is never read in two ways:

* digits only: a compact date (``20260901``, ``20260901103000``) or a Unix epoch in seconds, milliseconds,
  microseconds or nanoseconds. Their lengths differ, so the length tells them apart;
* ISO-8601, with or without an offset;
* day, month and year as numbers, with ``-``, ``/`` or ``.`` between them and a 24- or 12-hour clock;
* month names: ``1 Sep 2026``, ``Sep  1, 2026 10:30:00.123456 IST`` (Wireshark),
  ``Tue, 01 Sep 2026 10:30:00 +0530`` (mail headers), ``Tue Sep  1 10:30:00 2026`` (C, ``date``).

``01/02/2026`` is the 1st of February in India and the 2nd of January in the United States. One row cannot tell,
so :func:`month_comes_first` settles it once for the whole file; reading each row for itself would put the first
twelve days of every month in the wrong place and the others in the right one.

A time without an offset is taken as UTC. A time before Bitcoin existed, or after this century, is refused: the
rows of a probe whose clock fell back to 1970 would otherwise stretch the capture over half a century.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

EARLIEST, LATEST = 1_230_000_000.0, 4_102_444_800.0  # 2008-12-23 (just before the genesis block) .. 2100-01-01
MAX_LENGTH = 80  # no written time is longer; keeps the patterns below away from arbitrary text
_COMPACT = {8: "%Y%m%d", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}  # no epoch between 2009 and 2100 has these lengths
_MONTHS = {name: number for number, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), start=1)}
# Offsets in minutes. IST is India's, not Ireland's or Israel's.
_ZONES = {"z": 0, "utc": 0, "gmt": 0, "coordinated universal time": 0, "ist": 330, "india standard time": 330, "bst": 60, "cet": 60, "cest": 120,
          "msk": 180, "sgt": 480, "jst": 540, "est": -300, "edt": -240, "cst": -360, "cdt": -300, "mst": -420, "mdt": -360, "pst": -480, "pdt": -420}
_CLOCK = r"(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2})(?:[.,](?P<fraction>\d{1,12}))?)?(?:\s*(?P<half>[ap])\.?m\.?)?"
_ZONE = r"\s*(?:\(?(?P<zone>[a-z][a-z ]*?)?\s*(?P<offset>[+-]\d{1,2}(?::?\d{2})?)?\)?)?"
_NUMERIC = re.compile(rf"(?P<a>\d{{1,4}})(?P<sep>[-/.])(?P<b>\d{{1,2}})(?P=sep)(?P<c>\d{{1,4}})(?:(?:\s*[T,]\s*|\s+){_CLOCK})?{_ZONE}", re.IGNORECASE)
_NAMED = re.compile(rf"(?:[a-z]{{3,9}}\.?,?\s+)??(?:(?P<day>\d{{1,2}})(?:st|nd|rd|th)?[-/\s]\s*(?P<month>[a-z]{{3,9}})\.?[-/,\s]\s*(?P<year>\d{{4}}|\d{{2}})"
                    rf"|(?P<month2>[a-z]{{3,9}})\.?\s+(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<year2>\d{{4}}))(?:[\s,T:]\s*{_CLOCK})?{_ZONE}", re.IGNORECASE)
_CTIME = re.compile(rf"[a-z]{{3}}\s+(?P<month>[a-z]{{3}})\s+(?P<day>\d{{1,2}})\s+{_CLOCK}\s+(?:(?P<zone>[a-z]{{1,5}})\s+)?(?P<year>\d{{4}})", re.IGNORECASE)
# A file is asked for its date order until this many rows agree, and not at all when its first rows are written another way.
_VOTES, _OTHER_STYLE = 3, 20


def from_epoch(number: float) -> datetime | None:
    """A Unix epoch in seconds, milliseconds, microseconds or nanoseconds, whichever falls into the lifetime of Bitcoin."""
    for scale in (1.0, 1e3, 1e6, 1e9):
        if EARLIEST <= number / scale <= LATEST:  # also false for NaN and infinity
            return datetime.fromtimestamp(number / scale, tz=timezone.utc)
    return None


def _utc(when: datetime | None) -> datetime | None:
    """In UTC, or ``None`` when it lies outside the lifetime of Bitcoin."""
    if when is None:
        return None
    try:
        when = when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
        return when if EARLIEST <= when.timestamp() <= LATEST else None
    except (OverflowError, ValueError):  # the first or last day of the calendar, moved beyond it by an offset
        return None


def _digits(text: str) -> datetime | None:
    if len(text) == 17:  # YYYYMMDDHHMMSS and milliseconds
        when = _digits(text[:14])
        return when and when + timedelta(milliseconds=int(text[14:]))
    pattern = _COMPACT.get(len(text))
    if pattern is None:
        return from_epoch(float(text))
    try:
        return _utc(datetime.strptime(text, pattern))
    except ValueError:
        return None


def _offset(match: re.Match[str]) -> timezone | None:
    """The time zone written behind the time; UTC when there is none. ``None``: a name this module does not know."""
    minutes = _ZONES.get(re.sub(r"\s+", " ", match["zone"].strip().lower())) if match["zone"] else 0
    written = match.groupdict().get("offset")
    if written:
        digits = written[1:].replace(":", "")
        hours, rest = (int(digits), 0) if len(digits) <= 2 else (int(digits[:-2]), int(digits[-2:]))
        minutes = None if minutes is None or hours > 14 or rest > 59 else minutes + (hours * 60 + rest) * (-1 if written[0] == "-" else 1)
    return None if minutes is None else timezone(timedelta(minutes=minutes))


def _build(match: re.Match[str], year: int, month: int, day: int) -> datetime | None:
    hour, minute, second = (int(match[name] or 0) for name in ("hour", "minute", "second"))
    if match["half"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match["half"].lower() == "p" else 0)
    zone = _offset(match)
    if zone is None:
        return None
    try:
        return datetime(year, month, day, hour, minute, second, int(f"{match['fraction'] or '0':0<6.6}"), tzinfo=zone)
    except ValueError:
        return None


def _numbers(match: re.Match[str]) -> tuple[int, int, int] | None:
    """(first, second, year) of a date that does not begin with the year."""
    return None if len(match["a"]) > 2 or len(match["c"]) not in (2, 4) else (int(match["a"]), int(match["b"]), int(match["c"]) + (2000 if len(match["c"]) == 2 else 0))


def _numeric(match: re.Match[str], month_first: bool | None) -> datetime | None:
    if len(match["a"]) == 4:
        return _build(match, int(match["a"]), int(match["b"]), int(match["c"]))
    numbers = _numbers(match)
    if numbers is None:
        return None
    first, second, year = numbers
    if month_first is None:  # nobody looked at the whole file: read what can only be read one way, and take the day first otherwise
        month_first = second > 12
    return _build(match, year, *((first, second) if month_first else (second, first)))


def parse_timestamp(value: Any, month_first: bool | None = None) -> datetime | None:
    """An aware UTC time, or ``None`` when the value is not a time in the life of Bitcoin.

    ``month_first``: what :func:`month_comes_first` found for the file. A row that contradicts it is refused.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return _utc(value)
    if isinstance(value, int):
        value = str(value) if 0 < value < 10**20 else ""  # 20260901 is a date also when it is given as a number
    if isinstance(value, float):
        return _digits(str(int(value))) if value.is_integer() else from_epoch(value)
    text = str(value).strip()
    if not text or len(text) > MAX_LENGTH:
        return None
    if text.isascii() and text.isdecimal():
        return _digits(text)
    try:
        return _utc(datetime.fromisoformat(text))
    except ValueError:
        pass
    match = _NUMERIC.fullmatch(text)
    if match:
        return _utc(_numeric(match, month_first))
    match = _NAMED.fullmatch(text) or _CTIME.fullmatch(text)
    if match:
        parts = match.groupdict()
        month = _MONTHS.get((parts["month"] or parts["month2"])[:3].lower())
        year = int(parts["year"] or parts["year2"])
        return _utc(_build(match, year + (2000 if year < 100 else 0), month, int(parts["day"] or parts["day2"]))) if month else None
    try:
        return from_epoch(float(text))  # "1756722600.25", "1.7567226e9"
    except ValueError:
        return None


def month_comes_first(values: Iterable[Any]) -> bool | None:
    """Whether a file writes the month before the day; ``None`` when it does not write dates as ``1/2/2026``.

    A day after the 12th settles it. Without one, the reading that makes the capture shorter is taken: the first days of a
    September, read the other way round, would be the 9th of January, February, March ... Failing that, the day comes first.
    """
    votes = other = 0
    ranges: list[list[int]] = []  # earliest and latest day, reading the day first and reading the month first
    for value in values:
        match = _NUMERIC.fullmatch(value.strip()) if isinstance(value, str) and len(value) <= MAX_LENGTH else None
        numbers = _numbers(match) if match else None
        if numbers is None:
            other += value not in (None, "")
            if other >= _OTHER_STYLE and not ranges:
                return None
            continue
        first, second, year = numbers
        try:
            days = date(year, second, first).toordinal() if second <= 12 else 0, date(year, first, second).toordinal() if first <= 12 else 0
        except ValueError:  # 31/02: no date in either order
            continue
        if all(days):
            ranges = [[min(low, day), max(high, day)] for (low, high), day in zip(ranges, days)] or [[day, day] for day in days]
            continue
        votes += 1 if days[1] else -1
        ranges = ranges or [[0, 0], [0, 0]]
        if abs(votes) >= _VOTES:
            break
    if not ranges:
        return None
    if votes:
        return votes > 0
    day_first, month_first = (high - low for low, high in ranges)
    return month_first < day_first


def format_timestamp(when: datetime) -> str:
    """Canonical ISO-8601 UTC text; sub-second precision is kept only when present."""
    return when.isoformat(timespec="milliseconds" if when.microsecond else "seconds")


__all__ = ["parse_timestamp", "format_timestamp", "month_comes_first", "from_epoch", "EARLIEST", "LATEST"]
