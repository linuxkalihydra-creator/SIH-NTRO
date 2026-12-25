"""Watch a growing capture and raise an alert for every lead that is new.

Each time traffic arrives, the monitor

1. adds the rows to the capture (new transactions, or further sightings of known ones);
2. analyses the whole capture again, because one new transaction can complete a chain that began days ago. The
   anomaly models are *not* refitted: new behaviour is judged against what was normal before it arrived, which is
   both what an investigator wants and about twice as fast. They are refitted once the capture has grown by half;
3. compares the leads with those already known and raises alerts only for the difference.

A baseline capture (or the first part of a replay) is history: its leads are recorded as known, not alerted. After
that there are six kinds of alert:

* ``new``         - an operation (wallets run together) reaches the alert level for the first time;
* ``growth``      - further wallets of an operation that was already alerted;
* ``escalation``  - a known operation rises to a higher level;
* ``cash-out``    - flagged funds arrive at a deposit address of a service (an exchange that can be asked);
* ``watchlist``   - a seed wallet that was not in the capture before has appeared;
* ``transaction`` - a transaction is flagged although none of its wallets is.

Leads are remembered by address, so an alert is not repeated when two actors turn out to be one, or after a restart.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.enrichment.geoip import describe_databases
from backend.enrichment.service import enrich_dataset
from backend.ingestion.readers import read_rows
from backend.ingestion.schema import clean_address
from backend.ingestion.service import DatasetBuilder
from backend.monitoring.sources import Batch, FolderSource, ReplaySource
from backend.pipeline.investigation import Investigation

logger = logging.getLogger(__name__)
LEVELS = ("LOW", "MEDIUM", "HIGH", "CRITICAL")
RANK = {name: index for index, name in enumerate(LEVELS)}
KINDS = ("watchlist", "new", "cash-out", "escalation", "growth", "transaction")
REFIT_GROWTH = 1.5           # the anomaly models are refitted when the capture is this many times larger than at the last fit
MAX_TRANSACTIONS = 50_000    # the oldest transactions beyond this are dropped from the analysis (never from the stored rows)
RECENT_FILES = 12
ROWS_FILE, ALERTS_FILE, STATE_FILE = "source.jsonl", "alerts.jsonl", "monitor.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def newest_first(alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The latest arrival first, and within one arrival the most important alert first."""
    return sorted(alerts, key=lambda alert: (-alert["batch"], alert["id"]))


class AlertBook:
    """Which leads are already known, and what is new in the next analysis."""

    def __init__(self, threshold: str = "HIGH", seeds: list[str] | None = None) -> None:
        if threshold not in LEVELS[1:]:
            raise ValueError(f"The alert level must be one of {', '.join(LEVELS[1:])}.")
        self.threshold = threshold
        self.known: dict[str, int] = {}        # wallet -> rank of the level it was last reported at
        self.known_txs: set[str] = set()
        self.seen_seeds: set[str] = set()
        self.next_id = 1

    def compare(self, found: Investigation, history: bool = False) -> list[dict[str, Any]]:
        """Alerts for everything at or above the threshold that was not known; remembers it. ``history``: only remember."""
        wallets, minimum = found.wallets, RANK[self.threshold]
        rank = dict(zip(wallets.index, (RANK[level] for level in wallets["risk_level"])))
        alerts: list[dict[str, Any]] = []
        for seed in found.seeds:
            if seed not in self.seen_seeds:
                self.seen_seeds.add(seed)
                self.known[seed] = RANK["CRITICAL"]
                if not history:
                    alerts.append(self._wallet_alert(found, "watchlist", seed, [seed], 1))

        operations: dict[str, list[str]] = defaultdict(list)
        chosen = (wallets["risk_score"] >= {"MEDIUM": 35, "HIGH": 60, "CRITICAL": 80}[self.threshold]).to_numpy() & ~wallets["is_seed"].to_numpy(dtype=bool)
        for address, actor, kind in zip(wallets.index[chosen], wallets["actor_id"][chosen], wallets["pattern_kind"][chosen]):
            # Deposit addresses of one exchange belong to unrelated customers: each is a lead of its own.
            operations[address if kind == "cash_out" else actor].append(address)
        members = found.wallets.groupby("actor_id", sort=False).groups
        for key, flagged in operations.items():
            changed = [address for address in flagged if rank[address] > self.known.get(address, -1)]  # new, or risen
            before = [self.known[address] for address in (members[key] if key in members else flagged) if address in self.known]
            top = max(rank[address] for address in flagged)
            if history or not changed or (all(address in self.known for address in changed) and top <= max(before)):
                pass  # nothing new; a known wallet rising within what its operation already reached is no news either
            elif key not in members:
                alerts.append(self._wallet_alert(found, "cash-out", key, [key], 1))
            else:
                kind = "new" if not before else "escalation" if top > max(before) else "growth"
                lead = min(changed, key=lambda address: int(wallets.at[address, "rank"]))
                alerts.append(self._wallet_alert(found, kind, lead, changed, len(flagged)))
            for address in flagged:
                self.known[address] = max(self.known.get(address, 0), rank[address])

        transactions = found.transactions
        for txid, level in zip(transactions.index, transactions["risk_level"]):
            if RANK[level] < minimum or txid in self.known_txs:
                continue
            self.known_txs.add(txid)
            tx = found.flows.txs[found.flows.by_txid[txid]]
            if not history and not any(address in self.known for address in (*tx.input_addresses, *tx.output_addresses)):
                alerts.append(self._transaction_alert(found, txid))
        alerts.sort(key=lambda alert: (KINDS.index(alert["kind"]), -alert["risk_score"]))
        for alert in alerts:
            alert["id"] = self.next_id
            self.next_id += 1
        return alerts

    @staticmethod
    def _place(found: Investigation, indices: list[int]) -> dict[str, Any]:
        """The IP most of these transactions were created from, with its country and network, and how many IPs there were."""
        ips = Counter(found.network.origins[index].ip for index in indices if found.network.origins[index].attributed)
        if not ips:
            return {"ip": "", "ips": 0, "country": "", "as_org": ""}
        ip = ips.most_common(1)[0][0]
        info = found.ip_info.get(ip, {})
        return {"ip": ip, "ips": len(ips), "country": info.get("country") or "", "as_org": info.get("as_org") or ""}

    def _wallet_alert(self, found: Investigation, kind: str, lead: str, changed: list[str], flagged: int) -> dict[str, Any]:
        detail = found.wallet_alert(lead)
        flows = found.flows
        spent = sorted({index for address in changed for index in flows.spent.get(address, ())})
        touched = sorted(set(spent) | {index for address in changed for index in flows.received.get(address, ())})
        own = set(changed)
        # What these wallets pass among themselves is the same money again: only what came in from others is counted.
        value = sum(amount for index in touched if own.isdisjoint(flows.txs[index].input_addresses)
                    for address, amount in flows.txs[index].outputs if address in own)
        return {
            "kind": kind, "level": detail["risk_level"], "risk_score": detail["risk_score"], "confidence": detail["confidence"],
            "focus_type": "wallet", "focus_id": lead, "wallets": len(changed), "operation_wallets": flagged, "actor_id": detail["actor_id"],
            "addresses": sorted(changed, key=lambda address: int(found.wallets.at[address, "rank"]))[:50],
            "title": detail["top_reason"], "reasons": [reason["label"] for reason in detail["reasons"][:4]], "patterns": detail["patterns"],
            "received": round(float(value), 8), "transactions": len(touched),
            "first_activity": _iso(flows.txs[touched[0]].ts) if touched else None, "last_activity": _iso(flows.txs[touched[-1]].ts) if touched else None,
            **self._place(found, spent),
        }

    def _transaction_alert(self, found: Investigation, txid: str) -> dict[str, Any]:
        detail = found.transaction_alert(txid)
        tx = found.flows.txs[found.flows.by_txid[txid]]
        return {
            "kind": "transaction", "level": detail["risk_level"], "risk_score": detail["risk_score"], "confidence": detail["confidence"],
            "focus_type": "transaction", "focus_id": txid, "wallets": 0, "operation_wallets": 0, "actor_id": "", "addresses": [],
            "title": detail["top_reason"], "reasons": [reason["label"] for reason in detail["reasons"][:4]], "patterns": detail["patterns"],
            "received": round(float(tx.total_out), 8), "transactions": 1, "first_activity": _iso(tx.ts), "last_activity": _iso(tx.ts),
            **self._place(found, [tx.index]),
        }


class Monitor:
    """One monitored capture. ``start`` runs it in a thread; ``step`` does one poll and can be called directly."""

    def __init__(self, source: FolderSource | ReplaySource, *, name: str = "Live capture", directory: str | Path | None = None, seeds: list[str] | None = None,
                 baseline: str | Path | None = None, threshold: str = "HIGH", contamination: float = 0.05, random_state: int = 42,
                 max_transactions: int = MAX_TRANSACTIONS, poll_seconds: float = 2.0, on_finish: Callable[["Monitor"], None] | None = None) -> None:
        self.source, self.name = source, name
        self.directory = Path(directory) if directory else None
        self.baseline = baseline
        self.seeds = [name for seed in seeds or [] if (name := clean_address(seed))]
        self.contamination, self.random_state = contamination, random_state
        self.max_transactions, self.poll_seconds = max_transactions, poll_seconds
        self.on_finish = on_finish
        self.builder = DatasetBuilder()
        self.builder.month_first = getattr(source, "month_first", None)
        self.book = AlertBook(threshold)
        self.alerts: list[dict[str, Any]] = []
        self.investigation: Investigation | None = None
        self.models: dict[str, Any] = {}
        self.fitted_on = 0
        self.state, self.error, self.stage = "starting", "", "Waiting for traffic"
        self.revision = 0            # changes whenever there is something new to show
        self.dropped = 0
        self.batches = 0             # arrivals so far, counted on over a restart
        self.arrivals: list[dict[str, Any]] = []
        self.started_at, self.updated_at = _now(), None
        self.seconds = 0.0           # how long the last analysis took
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ── running ─────────────────────────────────────────────────────────────
    def start(self) -> "Monitor":
        self._thread = threading.Thread(target=self._run, name=f"monitor-{self.name}", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float | None = 120.0) -> None:
        """Stop after the analysis that is running, if any."""
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    @property
    def running(self) -> bool:
        return self.state in ("starting", "running")

    def _run(self) -> None:
        try:
            self.prepare()
            while not self._stop.is_set() and not self.source.exhausted:
                self.step()
                pause = self.source.seconds_to_next()
                self._stop.wait(self.poll_seconds if pause is None else min(pause + 0.05, self.poll_seconds))
            state = "finished" if self.source.exhausted else "stopped"
        except Exception as exc:  # the monitor must report its failure, not vanish
            logger.exception("Monitor %s failed", self.name)
            self.error, state = str(exc) or type(exc).__name__, "failed"
        try:
            if self.on_finish is not None:
                self.on_finish(self)
        except Exception:
            logger.exception("The result of monitor %s could not be stored", self.name)
        with self._lock:
            self.state, self.stage = state, ""
            self.revision += 1
        self._save_state()

    def prepare(self) -> None:
        """Take in what is there before monitoring begins: rows of an earlier run, or a baseline capture."""
        stored = self.directory / ROWS_FILE if self.directory else None
        if stored and stored.exists() and stored.stat().st_size:
            for line in (self.directory / ALERTS_FILE).read_text(encoding="utf-8").splitlines() if (self.directory / ALERTS_FILE).exists() else ():
                self.alerts.append(json.loads(line))
            self.book.next_id = max((alert["id"] for alert in self.alerts), default=0) + 1
            self.batches = max((alert["batch"] for alert in self.alerts), default=0)
            self._take([Batch("earlier traffic of this capture", list(read_rows(stored)))], history=True, store=False)
        elif self.baseline:
            self._take([Batch(f"history: {Path(self.baseline).name}", list(read_rows(self.baseline)))], history=True)
        elif isinstance(self.source, ReplaySource):
            self._take(self.source.poll(), history=True)
        self.state = "running"

    def step(self) -> list[dict[str, Any]]:
        """Poll the source once; returns the alerts it led to."""
        batches = self.source.poll()
        return self._take(batches) if batches else []

    # ── one arrival ─────────────────────────────────────────────────────────
    def _take(self, batches: list[Batch], history: bool = False, store: bool = True) -> list[dict[str, Any]]:
        self.batches += 1
        known = len(self.builder.records)
        rejected, rows = self.builder.invalid, self.builder.rows
        self.builder.learn_dates(row for batch in batches for row in batch.rows)
        for batch in batches:
            before = self.builder.rows, self.builder.invalid, len(self.builder.records)
            for row in batch.rows:
                self.builder.add(row, self.builder.rows + 1)
            self.arrivals.append({"name": batch.name, "at": _now(), "rows": self.builder.rows - before[0], "rejected": self.builder.invalid - before[1],
                                  "transactions": len(self.builder.records) - before[2], "alerts": 0, "problem": batch.problem, "sha256": batch.sha256,
                                  "history": history})
        self.arrivals = self.arrivals[-200:]
        if store and self.directory:
            with (self.directory / ROWS_FILE).open("a", encoding="utf-8") as handle:
                handle.writelines(json.dumps(row, ensure_ascii=False, default=str) + "\n" for batch in batches for row in batch.rows)
        if self.builder.rows - rows == self.builder.invalid - rejected:  # nothing usable arrived
            with self._lock:
                self.revision += 1
            self._save_state()
            return []
        dropped = self.builder.trim(self.max_transactions)
        self.dropped += dropped
        return self._analyse(len(batches), len(self.builder.records) + dropped - known, history)

    def _analyse(self, arrived: int, new_transactions: int, history: bool) -> list[dict[str, Any]]:
        started = time.perf_counter()

        def progress(label: str, fraction: float) -> None:
            self.stage = label

        self.stage = "Reading new traffic"
        records, summary = self.builder.finish()
        summary["format"] = "live capture"
        summary["source"] = {"name": self.name, "files": [{key: item[key] for key in ("name", "at", "rows", "sha256")} for item in self.arrivals]}
        enriched, ip_info = enrich_dataset(records)
        refit = not self.models or len(records) >= REFIT_GROWTH * self.fitted_on
        seeds = self.seeds
        found = Investigation.build(enriched, seeds, contamination=self.contamination, random_state=self.random_state, ip_info=ip_info,
                                    ingestion=summary, progress=progress, models=None if refit else self.models, geoip=describe_databases())
        if self.seeds is not seeds:  # the watchlist was changed while this analysis ran
            found.rescore(self.seeds)
        if refit:
            self.models, self.fitted_on = found.models, len(records)
        alerts = self.book.compare(found, history=history)
        last = found.flows.txs[-1].ts
        for alert in alerts:
            alert.update(raised_at=_now(), batch=self.batches, capture_time=_iso(last))
        with self._lock:
            self.investigation = found
            self.alerts.extend(alerts)
            self.updated_at, self.seconds, self.stage = _now(), round(time.perf_counter() - started, 1), ""
            self.arrivals[-1].update(alerts=len(alerts), new_transactions=new_transactions, files=arrived)
            self.revision += 1
        if self.directory and alerts:
            with (self.directory / ALERTS_FILE).open("a", encoding="utf-8") as handle:
                handle.writelines(json.dumps(alert, ensure_ascii=False) + "\n" for alert in alerts)
        self._save_state()
        return alerts

    def set_seeds(self, seeds: list[str]) -> None:
        """Use another watchlist from the next arrival on. Wallets not in the capture yet stay on it and alert when they appear."""
        self.seeds = [name for seed in seeds if (name := clean_address(seed))]
        if self.investigation is not None:  # those already present are known, not news
            self.book.seen_seeds.update(seed for seed in self.seeds if seed in self.investigation.flows.first_seen)

    # ── reading ─────────────────────────────────────────────────────────────
    def status(self) -> dict[str, Any]:
        with self._lock:
            found = self.investigation
            txs = found.flows.txs if found else []
            present = found.flows.first_seen if found else {}
            pause = self.source.seconds_to_next()
            return {
                "name": self.name, "mode": "replay" if isinstance(self.source, ReplaySource) else "folder", "state": self.state, "error": self.error,
                "folder": str(self.source.folder) if isinstance(self.source, FolderSource) else None,
                "stage": self.stage if self.running else "", "analysing": bool(self.running and self.stage and self.stage != "Waiting for traffic"),
                "threshold": self.book.threshold, "revision": self.revision, "started_at": self.started_at, "updated_at": self.updated_at,
                "arrivals": self.arrivals[-RECENT_FILES:], "arrival_count": self.batches, "total_arrivals": self.source.total,
                "seconds_to_next": round(pause, 1) if pause is not None and self.running else None, "analysis_seconds": self.seconds,
                "transactions": len(txs), "rows": self.builder.rows, "rejected_rows": self.builder.invalid, "dropped_transactions": self.dropped,
                "capture_start": _iso(txs[0].ts) if txs else None, "capture_end": _iso(txs[-1].ts) if txs else None,
                "model_transactions": self.fitted_on, "ready": found is not None,
                "seeds": len(self.seeds), "seeds_waiting": [seed for seed in self.seeds if seed not in present][:20],
                "alert_count": len(self.alerts), "alerts_by_kind": dict(Counter(alert["kind"] for alert in self.alerts)),
            }

    def recent_alerts(self, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        """``newest_first``; ``after``: only alerts with a higher id."""
        with self._lock:
            return newest_first([alert for alert in self.alerts if alert["id"] > after])[:limit]

    def _save_state(self) -> None:
        if not self.directory:
            return
        state = {"status": self.status(), "seeds": self.seeds, "threshold": self.book.threshold,
                 "ledger": self.source.ledger if isinstance(self.source, FolderSource) else {}}
        temporary = self.directory / f"{STATE_FILE}.tmp"
        temporary.write_text(json.dumps(state, indent=1), encoding="utf-8")
        temporary.replace(self.directory / STATE_FILE)


def load_state(directory: str | Path) -> dict[str, Any] | None:
    """What a monitor of an earlier run left behind: its last status, seeds and file ledger (``None`` if there was none)."""
    try:
        return json.loads((Path(directory) / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def load_alerts(directory: str | Path) -> list[dict[str, Any]]:
    """The alerts of an earlier run, in the order they were raised."""
    try:
        return [json.loads(line) for line in (Path(directory) / ALERTS_FILE).read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        return []


__all__ = ["AlertBook", "Monitor", "load_alerts", "load_state", "newest_first", "KINDS", "LEVELS", "ROWS_FILE", "ALERTS_FILE", "STATE_FILE"]
