"""Streaming dataset readers: one raw ``dict`` per input row, in file order.

Rows are yielded as they are parsed, so a multi-gigabyte capture never has to be
held in memory as a parsed document:

* **CSV / TSV** - the delimiter (``,`` tab ``;`` ``|``) is taken from the header line,
  which may follow a title, comments or a ``sep=;`` line;
* **JSON** - a top-level array, an object wrapping a ``transactions`` (or
  ``records`` / ``data`` / ...) list, or JSON Lines (one object per line), decoded
  incrementally with ``JSONDecoder.raw_decode``;
* **XML** - ``iterparse`` with elements released as soon as they are converted.
  Any element that carries a transaction id is a record, whatever its tag or depth,
  except the inputs and outputs inside a transaction (they name the transaction they spend);
  list fields may be nested elements, repeated tags or attribute-only elements.

Every format may be gzip-compressed (``.csv.gz``, ``.json.gz``, ``.xml.gz``), and text may be
UTF-8 or UTF-16 (what Windows tools write). An entry that is no record at all, such as a cut-off
line of JSON Lines, is yielded as it is, so that the import can count it.
"""

from __future__ import annotations

import codecs
import csv
import gzip
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import IO, Any, Generator, Iterator

from backend.ingestion.schema import ALIASES, clean_key, map_columns

SUFFIX_FORMATS = {".csv": "csv", ".tsv": "csv", ".json": "json", ".jsonl": "json", ".ndjson": "json", ".xml": "xml"}
SUPPORTED_SUFFIXES = tuple(SUFFIX_FORMATS) + tuple(f"{suffix}.gz" for suffix in SUFFIX_FORMATS)
WRAPPER_KEYS = ("transactions", "records", "observations", "data", "rows", "items", "results", "result", "txs", "events")
_TXID_KEYS = frozenset(ALIASES["txid"])
_PARTY_KEYS = frozenset((*ALIASES["input_addresses"], *ALIASES["output_addresses"], "prevout", "prev_out", "outpoint", "previous_output"))
HEADER_SEARCH = 30  # so many lines may stand above the header of a CSV file
MAX_WRAPPERS = 4    # and so many JSON objects around the list of transactions
# A compressed capture that unpacks to more than this is not a capture (real ones shrink 5- to 30-fold).
MAX_EXPANSION, EXPANSION_FLOOR = 200, 256 << 20
_WHITESPACE = re.compile(r"[ \t\r\n]*")
_DELIMITERS = (",", "\t", ";", "|")


def dataset_suffix(path: str | Path) -> tuple[str, bool]:
    """(format suffix, is gzip) for ``transactions.csv`` / ``capture.json.gz`` ..."""
    suffixes = [suffix.lower() for suffix in Path(path).suffixes]
    gzipped = bool(suffixes) and suffixes[-1] == ".gz"
    if gzipped:
        suffixes = suffixes[:-1]
    return (suffixes[-1] if suffixes else ""), gzipped


def detect_format(path: str | Path) -> str:
    """Return ``csv`` / ``json`` / ``xml`` from the file extension."""
    suffix, _ = dataset_suffix(path)
    if suffix not in SUFFIX_FORMATS:
        raise ValueError(f"Unsupported dataset format for path: {path}")
    return SUFFIX_FORMATS[suffix]


def is_supported(path: str | Path) -> bool:
    return dataset_suffix(path)[0] in SUFFIX_FORMATS


class _GuardedGzip(gzip.GzipFile):
    """A gzip stream that stops when a small file unpacks without end (a decompression bomb)."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, "rb")
        self._left = max(EXPANSION_FLOOR, MAX_EXPANSION * path.stat().st_size)

    def _count(self, data: bytes) -> bytes:
        self._left -= len(data)
        if self._left < 0:
            raise ValueError(f"The compressed file unpacks to more than {MAX_EXPANSION} times its size and was refused.")
        return data

    def read(self, size: int | None = -1) -> bytes:
        return self._count(super().read(size))

    def read1(self, size: int = -1) -> bytes:
        return self._count(super().read1(size))


def _open_binary(path: Path) -> IO[bytes]:
    return _GuardedGzip(path) if dataset_suffix(path)[1] else path.open("rb")


def _open_text(path: Path) -> IO[str]:
    handle = _open_binary(path)
    start = handle.peek(4)[:4]
    if start[:2] in (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE):
        encoding = "utf-16"
    elif len(start) == 4 and b"\x00" in start:  # UTF-16 without a mark: every other byte of plain text is zero
        encoding = "utf-16-be" if start[0] == 0 else "utf-16-le"
    else:
        encoding = "utf-8-sig"
    return io.TextIOWrapper(handle, encoding=encoding, errors="replace", newline="")


# ── CSV ─────────────────────────────────────────────────────────────────────
def _sniff_delimiter(header: str) -> str:
    counts = dict.fromkeys(_DELIMITERS, 0)
    quoted = False
    for char in header:
        if char == '"':
            quoted = not quoted
        elif not quoted and char in counts:
            counts[char] += 1
    best = max(_DELIMITERS, key=lambda delimiter: counts[delimiter])
    return best if counts[best] else ","


def _split(line: str) -> tuple[str, list[str]]:
    """Delimiter and cells of one line."""
    delimiter = _sniff_delimiter(line)
    return delimiter, [cell.strip() for cell in next(csv.reader([line], delimiter=delimiter), [])]


def _header(handle: IO[str]) -> tuple[str, list[str]] | None:
    """Delimiter and column names, and the handle placed behind them; ``None`` for an empty file.

    The header is the first line in which at least two columns are known, so a title, comments or ``sep=;`` above it do no
    harm, nor does a ``#`` in front of it. When no line qualifies the first one is taken, and the import then says what is missing.
    """
    first, behind_first = None, None
    seekable = handle.seekable()
    for _ in range(HEADER_SEARCH):
        line = handle.readline()
        if not line:
            break
        if not line.strip():
            continue
        delimiter, cells = _split(line)
        if len(map_columns(cells).source) < 2 and line.lstrip().startswith("#"):
            delimiter, cells = _split(line.lstrip().lstrip("#"))
        if len(map_columns(cells).source) >= 2:
            return delimiter, cells
        if first is None:
            first, behind_first = (delimiter, cells), handle.tell() if seekable else None
    if first is not None and behind_first is not None:
        handle.seek(behind_first)
    return first


def _rejoin(values: list[str], delimiter: str) -> list[str]:
    """Put together again what was split inside a list written without quotes: ``..., [a, b], ...`` between commas."""
    joined: list[str] = []
    parts: list[str] = []
    for value in values:
        if parts or (value.lstrip().startswith("[") and not value.rstrip().endswith("]")):
            parts.append(value)
            if value.rstrip().endswith("]"):
                joined.append(delimiter.join(parts))
                parts = []
        else:
            joined.append(value)
    return joined + parts


def read_csv(path: str | Path) -> Iterator[dict[str, Any]]:
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file does not exist: {csv_path}")
    csv.field_size_limit(min(sys.maxsize, 2**31 - 1))  # very wide transactions (thousands of inputs) exceed the default 128 KiB
    with _open_text(csv_path) as handle:
        header = _header(handle)
        if header is None:
            return
        delimiter, columns = header
        for values in csv.reader(handle, delimiter=delimiter):
            if not values or (len(values) == 1 and not values[0].strip()):
                continue
            yield dict(zip(columns, values if len(values) <= len(columns) else _rejoin(values, delimiter)))


# ── JSON ────────────────────────────────────────────────────────────────────
class _JsonStream:
    """Incremental JSON value reader over a text stream."""

    CHUNK = 1 << 20

    def __init__(self, handle: IO[str]) -> None:
        self.handle = handle
        self.buffer = ""
        self.position = 0
        self.dropped = 0  # characters of the file that are no longer in the buffer
        self.finished = False
        self.decoder = json.JSONDecoder()

    def _fill(self) -> bool:
        """Read on; at least as much as is waiting already, so that a long value is not decoded again and again."""
        if self.finished:
            return False
        chunk = self.handle.read(max(self.CHUNK, len(self.buffer) - self.position))
        if not chunk:
            self.finished = True
            return False
        self.dropped += self.position
        self.buffer = self.buffer[self.position:] + chunk
        self.position = 0
        return True

    def error(self, problem: str, position: int | None = None) -> ValueError:
        return ValueError(f"Invalid JSON near character {self.dropped + (self.position if position is None else position) + 1:,}: {problem}")

    def peek(self) -> str | None:
        """The next non-whitespace character, or None at end of input."""
        while True:
            self.position = _WHITESPACE.match(self.buffer, self.position).end()
            if self.position < len(self.buffer):
                return self.buffer[self.position]
            if not self._fill():
                return None

    def take(self, char: str) -> None:
        if self.peek() != char:
            raise self.error(f"Expecting '{char}'")
        self.position += 1

    def value(self) -> Any:
        if self.peek() is None:
            raise self.error("the file ends in the middle of a value")
        while True:
            try:
                decoded, end = self.decoder.raw_decode(self.buffer, self.position)
            except json.JSONDecodeError as exc:
                # Cut off by the end of the buffer, or wrong? A mistake in the middle stays one, however much is read.
                cut = exc.pos >= len(self.buffer) - 16 or exc.msg.startswith("Unterminated string")
                if not cut or not self._fill():
                    raise self.error(exc.msg, exc.pos) from exc
                continue
            except RecursionError as exc:
                raise self.error("nested too deeply") from exc
            # A bare number that ends exactly at the buffer end may be cut off ("12" of "123").
            if end == len(self.buffer) and not isinstance(decoded, (dict, list, str)) and self._fill():
                continue
            self.position = end
            return decoded

    def array_items(self) -> Iterator[Any]:
        """The items of the array that begins here, one by one."""
        self.take("[")
        while True:
            char = self.peek()
            if char is None:
                raise self.error("the list is not closed")
            if char == "]":
                self.position += 1
                return
            if char == ",":
                self.position += 1
                continue
            yield self.value()

    def keys(self) -> Iterator[str]:
        """The keys of the object that begins here. The caller reads each value before it asks for the next key."""
        self.take("{")
        while (char := self.peek()) != "}":
            if char == ",":
                self.position += 1
                continue
            if char != '"':
                raise self.error("the object is not closed" if char is None else "Expecting a key in double quotes")
            key = self.value()
            self.take(":")
            yield key
        self.position += 1

    def lines(self) -> Iterator[str]:
        """The rest of the input, line by line."""
        while True:
            end = self.buffer.find("\n", self.position)
            if end < 0 and self._fill():
                continue
            line = self.buffer[self.position:] if end < 0 else self.buffer[self.position:end]
            self.position = len(self.buffer) if end < 0 else end + 1
            if line.strip():
                yield line.strip()
            if end < 0:
                return


def _is_record(value: Any) -> bool:
    return isinstance(value, dict) and any(clean_key(key) in _TXID_KEYS for key in value)


def _document(stream: _JsonStream, depth: int = 0) -> Generator[Any, None, dict[str, Any] | None]:
    """Yield the transactions in the object that begins here, and return the object when there are none in it.

    A list whose first item is a transaction is handed over item by item, whatever its key, so that it never has to fit into
    memory. Without one the object may be a transaction itself, or hold a list of rows that lack a transaction id.
    """
    document: dict[str, Any] = {}
    unwrapped = False
    for key in stream.keys():
        start = None if clean_key(key) in _PARTY_KEYS or _is_record(document) else stream.peek()
        if start == "[":
            items = stream.array_items()
            first = next(items, None)
            if _is_record(first):
                yield first
                yield from items
                unwrapped = True
            else:
                document[key] = [] if first is None else [first, *items]
        elif start == "{" and depth < MAX_WRAPPERS and key.lower() in WRAPPER_KEYS:  # {"result": {"transactions": [...]}}
            inside = yield from _document(stream, depth + 1)
            unwrapped = unwrapped or inside is None
            document[key] = inside
        else:
            document[key] = stream.value()
    if unwrapped:
        return None
    if _is_record(document):
        yield document
        return None
    lowered = {key.lower(): value for key, value in document.items()}
    for value in (*(lowered.get(name) for name in WRAPPER_KEYS), *document.values()):
        if isinstance(value, list) and (any(isinstance(item, dict) for item in value) or value is lowered.get(WRAPPER_KEYS[0])):
            yield from value
            return None
    return document


def _line(text: str) -> Iterator[Any]:
    """What one line of JSON Lines holds: a transaction, a batch of them, or text that is no JSON (cut off, damaged)."""
    try:
        found = json.loads(text)
    except (ValueError, RecursionError):
        yield text[:200]  # counted as rejected; the next line is not affected
        return
    if isinstance(found, dict) and not _is_record(found):
        found = yield from _document(_JsonStream(io.StringIO(text)))
    if found is not None:
        yield found


def _is_object(line: str) -> bool:
    try:
        return isinstance(json.loads(line), dict)
    except (ValueError, RecursionError):
        return False


def _is_line_based(stream: _JsonStream, path: Path) -> bool:
    """JSON Lines: the first line is a complete object and others follow. In a ``.jsonl`` file one good line among the first is enough."""
    lines = [line for line in stream.buffer[stream.position:].split("\n", 50)[:50] if line.strip()]
    if len(lines) < 2:
        return False
    return any(map(_is_object, lines if dataset_suffix(path)[0] in (".jsonl", ".ndjson") else lines[:1]))


def read_json(path: str | Path) -> Iterator[Any]:
    json_path = Path(path)
    if not json_path.exists():
        raise FileNotFoundError(f"JSON file does not exist: {json_path}")
    with _open_text(json_path) as handle:
        stream = _JsonStream(handle)
        first = stream.peek()
        if first is None:
            return
        if first == "[":
            yield from stream.array_items()
            return
        if first != "{" and dataset_suffix(json_path)[0] == ".json":
            raise ValueError("Unsupported JSON structure. Expected a list or a dict with a transactions list.")
        if first != "{" or _is_line_based(stream, json_path):
            for line in stream.lines():
                yield from _line(line)
            return
        left = yield from _document(stream)
        if left is not None:
            raise ValueError("JSON object does not contain a 'transactions' list.")
        while stream.peek() is not None:  # several objects, one after the other
            left = yield from _document(stream)
            if left is not None:
                yield left


# ── XML ─────────────────────────────────────────────────────────────────────
def _local(tag: Any) -> str:
    text = str(tag)
    return text.rsplit("}", 1)[-1] if text.startswith("{") else text


def _xml_value(element: ET.Element) -> Any:
    children = list(element)
    if not children:
        text = (element.text or "").strip()
        return dict(element.attrib) if element.attrib and not text else text
    simple = all(len(child) == 0 and not child.attrib for child in children)
    if simple and len({_local(child.tag) for child in children}) == 1:
        return [text for text in ((child.text or "").strip() for child in children) if text]  # <addresses><address>..</address>..</addresses>
    if simple and not element.attrib:
        return {_local(child.tag): (child.text or "").strip() for child in children}       # <input><address/><amount/></input>
    values = [_xml_value(child) for child in children]
    return values if all(isinstance(value, dict) for value in values) else {**element.attrib, **{_local(child.tag): value for child, value in zip(children, values)}}


def _names_transaction(key: str) -> int:
    """2 for a name that can only be a transaction id, 1 for a word that also has other uses (the checksum of a file is a "hash" too)."""
    return 0 if key not in _TXID_KEYS else 1 if key in ("hash", "tx") else 2


def _xml_record(element: ET.Element) -> dict[str, Any]:
    names = [_local(child.tag) for child in element]
    record: dict[str, Any] = dict(element.attrib)
    repeated: set[str] = set()
    for name, child in zip(names, element):
        value = _xml_value(child)
        if name not in record:
            record[name] = value
        elif name in repeated:
            record[name].append(value)
        else:  # the same tag twice: <input .../><input .../> directly under the transaction
            record[name] = [record[name], value]
            repeated.add(name)
    return record


def read_xml(path: str | Path) -> Iterator[dict[str, Any]]:
    xml_path = Path(path)
    if not xml_path.exists():
        raise FileNotFoundError(f"XML file does not exist: {xml_path}")
    with _open_binary(xml_path) as handle:
        stack: list[ET.Element] = []
        named: list[int] = []  # per element of the stack: 2 when an attribute or a child names a transaction, 1 when it may (a "hash"), else 0
        try:
            for event, element in ET.iterparse(handle, events=("start", "end")):
                tag = clean_key(_local(element.tag))
                if event == "start":
                    stack.append(element)
                    named.append(max((_names_transaction(clean_key(name)) for name in element.attrib), default=0))
                    continue
                stack.pop()
                names_transaction = named.pop()
                if named and len(element) == 0 and (element.text or "").strip():
                    named[-1] = max(named[-1], _names_transaction(tag))
                # <input><txid>...</txid></input> names the transaction it spends; it is a part of the one around it.
                if not names_transaction or tag in _PARTY_KEYS or 2 in named:
                    continue
                record = _xml_record(element)
                if names_transaction == 1 and len(map_columns(record).source) < 2:  # a checksum and nothing else: not a transaction
                    continue
                yield record
                element.clear()
                if stack:
                    stack[-1].remove(element)  # release the parsed record so memory stays flat
        except ET.ParseError as exc:
            raise ValueError(f"Invalid XML: {exc}") from exc
        except RecursionError as exc:
            raise ValueError("Invalid XML: nested too deeply") from exc


READERS = {"csv": read_csv, "json": read_json, "xml": read_xml}


def read_rows(path: str | Path) -> Iterator[Any]:
    """Yield raw rows from a CSV, JSON or XML dataset (optionally gzip-compressed): dicts, or whatever else stood in the place of one."""
    return READERS[detect_format(path)](path)


__all__ = ["SUFFIX_FORMATS", "SUPPORTED_SUFFIXES", "dataset_suffix", "detect_format", "is_supported", "read_csv", "read_json", "read_xml", "read_rows"]
