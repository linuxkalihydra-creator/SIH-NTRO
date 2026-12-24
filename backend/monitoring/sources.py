"""Where monitored traffic comes from.

* :class:`FolderSource` - a folder a capture probe writes files into (the operational case);
* :class:`ReplaySource` - a stored capture played back in time order (demonstration, testing).

Both hand over batches of raw rows; everything after that is the same code.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path
from typing import Any

from backend.ingestion.readers import is_supported, read_rows
from backend.ingestion.service import DatasetBuilder, file_sha256

HEAD_BYTES = 4096


@dataclass
class Batch:
    """What arrived at one moment: raw rows, where they came from, and what could not be read."""

    name: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    problem: str = ""
    sha256: str = ""  # of the whole file as it was read, for the case report


class FolderSource:
    """New rows from the capture files in a folder.

    A file is read once it has stopped changing for one poll, because a probe may still be writing it. Of a file
    that has grown only the added rows are taken, so appending to one file works as well as writing a new file per
    interval. Files are never moved, changed or deleted.
    """

    total = None  # a folder has no end

    def __init__(self, folder: str | Path, ledger: dict[str, dict[str, Any]] | None = None) -> None:
        self.folder = Path(folder)
        self.ledger = ledger if ledger is not None else {}  # file name -> size, mtime, rows read, fingerprint of its beginning
        self._changing: dict[str, tuple[int, int]] = {}

    @staticmethod
    def _head(path: Path, size: int) -> str:
        with path.open("rb") as handle:
            return hashlib.sha256(handle.read(min(size, HEAD_BYTES))).hexdigest()

    def poll(self) -> list[Batch]:
        batches = []
        try:
            files = sorted(path for path in self.folder.iterdir() if path.is_file() and not path.name.startswith(".") and is_supported(path))
        except OSError as exc:
            return [Batch(str(self.folder), problem=f"The folder cannot be read: {exc.strerror or exc}")]
        for path in files:
            try:
                stat = path.stat()
                state = (stat.st_size, stat.st_mtime_ns)
                known = self.ledger.get(path.name)
                if known and (known["size"], known["mtime"]) == state:
                    continue
                if self._changing.get(path.name) != state:  # seen for the first time in this state: wait one poll
                    self._changing[path.name] = state
                    continue
                grown = known and state[0] > known["size"] and self._head(path, min(known["size"], HEAD_BYTES)) == known["head"]
                batch = Batch(path.name)
                done = known["rows"] if grown else 0
                try:
                    for row in islice(read_rows(path), done, None):
                        batch.rows.append(row)
                except (ValueError, OSError, EOFError) as exc:  # keep what was readable and say what was not
                    batch.problem = str(exc)
                batch.sha256 = file_sha256(path)
                self.ledger[path.name] = {"size": state[0], "mtime": state[1], "rows": done + len(batch.rows),
                                          "head": self._head(path, min(state[0], HEAD_BYTES)), "problem": batch.problem}
                del self._changing[path.name]
                batches.append(batch)
            except OSError as exc:  # removed or made unreadable in the meantime
                batches.append(Batch(path.name, problem=str(exc)))
        return batches

    @property
    def exhausted(self) -> bool:
        return False

    def seconds_to_next(self) -> float | None:
        return None


class ReplaySource:
    """A stored capture in time order: its first part at once, as history, then the rest in equal slices of capture time."""

    def __init__(self, path: str | Path, history: float = 0.25, batches: int = 10, interval: float = 10.0) -> None:
        stamped = []
        reader = DatasetBuilder()
        reader.learn_dates(read_rows(path))
        self.month_first = reader.month_first  # decided by the whole file; the first slice alone may be ambiguous
        for row in read_rows(path):
            when = reader.normalize(row).when
            if when is not None:
                stamped.append((when.timestamp(), row))
        if not stamped:
            raise ValueError("The capture holds no rows with a usable timestamp.")
        stamped.sort(key=lambda item: item[0])
        first, last = stamped[0][0], stamped[-1][0]
        cut = first + min(max(history, 0.0), 0.95) * (last - first)
        width = max((last - cut) / max(int(batches), 1), 1e-6)
        slices: dict[int, list[dict[str, Any]]] = {}
        ends: dict[int, float] = {}
        for stamp, row in stamped:
            number = 0 if stamp <= cut else min(int((stamp - cut) / width) + 1, max(int(batches), 1))
            slices.setdefault(number, []).append(row)
            ends[number] = stamp
        self.interval = max(float(interval), 0.0)
        self.slices = [Batch(datetime.fromtimestamp(ends[number], tz=timezone.utc).strftime("traffic up to %d %b %Y %H:%M UTC"), slices[number])
                       for number in sorted(slices)]
        self.total = len(self.slices)
        self.given = 0
        self._due = time.monotonic()

    def poll(self) -> list[Batch]:
        if self.exhausted or time.monotonic() < self._due:
            return []
        batch = self.slices[self.given]
        self.slices[self.given] = Batch(batch.name)  # handed over; no need to keep the rows twice
        self.given += 1
        self._due = time.monotonic() + self.interval
        return [batch]

    @property
    def exhausted(self) -> bool:
        return self.given >= len(self.slices)

    def seconds_to_next(self) -> float | None:
        return None if self.exhausted else max(self._due - time.monotonic(), 0.0)


__all__ = ["Batch", "FolderSource", "ReplaySource"]
