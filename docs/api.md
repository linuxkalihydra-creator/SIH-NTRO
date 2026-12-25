# HTTP API

The platform is one FastAPI process. Start it with `./run.sh` (or
`uv run uvicorn backend.api.main:app`); the interactive reference is at
`http://127.0.0.1:8000/docs`.

- Every route is served at the root **and** under `/api` (the dashboard uses
  `/api`, so it can be served from the same process).
- Every analysis route takes the dataset as a `dataset_id` query parameter.
  Datasets never mix: each has its own folder, snapshot and Neo4j subgraph.
- Responses are JSON unless stated otherwise, and are gzip-compressed above 2 KB.
- Ids stand in the path percent-encoded. Some captures use ids with a slash:
  `node/7` is requested as `/wallets/node%2F7`.
- Errors use the usual codes: `400` unusable file, `403` not allowed, `404` unknown dataset or
  identifier, `409` dataset not analysed yet (or already being analysed or
  monitored), `422` invalid parameters. `detail` says what is wrong in a
  sentence, for example which columns of an unusable file were not understood.
- There are no user accounts: the service binds to `127.0.0.1` and is meant for
  an offline analyst workstation. Put it behind a reverse proxy with
  authentication before exposing it on a network.
- With `ADMIN_KEY` set, the service is view-only: everything except `GET` answers
  `403`. A browser that has opened `/unlock?key=...` once gets a cookie and may
  change things again; the dashboard asks for the key under *Upload dataset*.
  This is made for a public demo, see [`deployment.md`](deployment.md).

## Datasets

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Service status, version, whether others can see it (`public`: `ADMIN_KEY` is set), whether this caller may only look (`read_only`), the largest upload (`max_upload_mb`), and whether Neo4j is reachable |
| `POST` | `/datasets/example` | Add the bundled synthetic capture. The answer carries its known illicit `seed_wallets`. Calling it again returns the same dataset |
| `POST` | `/datasets/upload` | Upload a capture (multipart field `file`). Returns `201` with `dataset_id` |
| `POST` | `/datasets` | Register a file already on disk: `{"path": "data/synthetic/transactions.csv"}`. Only files below `DATA_ROOTS` (default: the project's `data/`) can be named |
| `GET` | `/datasets` | All datasets with their status |
| `GET` | `/datasets/{dataset_id}` | One dataset's metadata |
| `DELETE` | `/datasets/{dataset_id}` | Remove the dataset, its analysis, its outputs and its Neo4j subgraph |
| `POST` | `/ingest` | Validate a local file without analysing it: `{"path": "..."}` returns the data-quality report |

Accepted formats: `.csv`, `.tsv`, `.json`, `.jsonl` / `.ndjson`, `.xml`, each
optionally gzip-compressed (`.csv.gz`, ...). See [`dataset.md`](dataset.md) for
the fields and the accepted column names.

## Analysis

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/analyze` | Run the whole pipeline on a dataset |
| `GET` | `/datasets/{dataset_id}/progress` | Stage and fraction done of a running analysis |
| `PUT` | `/datasets/{dataset_id}/seeds` | Replace the seed wallets and re-score (no model is refitted) |

`POST /analyze` body:

```json
{
  "dataset_id": "dataset_3f0c9c1e5b7a4c0f9d2e61a07b5c8e44",
  "seed_wallets": ["bc1q...", "1A1z..."],
  "wait": false,
  "contamination": 0.05,
  "random_state": 42
}
```

- `wait: true` (default) returns when the analysis is finished, with the
  overview. `wait: false` returns `{"status": "running"}` at once; poll the
  progress route.
- `seed_wallets` are known illicit addresses. They are optional: without any
  seed the platform still finds laundering structures, their proceeds and
  cash-out points. Left out (or `null`), a dataset that was analysed before
  keeps its seeds; `[]` removes them.
- Progress: `{"status": "running" | "completed" | "failed" | "idle", "stage": "Fitting the anomaly ensemble on actor behaviour", "fraction": 0.62, "elapsed_seconds": 8.4, "error": null}`.

`PUT /datasets/{id}/seeds` body `{"seed_wallets": [...]}` returns the new
overview and `unknown_seeds` (addresses that do not occur in the dataset).
It takes about a second for 10,000 transactions: only the seed list is
stored, and the scores are recomputed from it. When Neo4j is in use, the
scores stored there are refreshed in the background.

## Overview and data quality

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/overview?dataset_id=` | Counts, risk distributions, pattern counts, model list, timeline, geography, evaluation |
| `GET` | `/ingestion?dataset_id=` | Data-quality report of the last analysis |

Main keys of the overview:

| Key | Content |
|---|---|
| `stats` | what the capture holds: transactions, network observations, wallets, IPs, entities, actors, `suggested_links`, communities, time range, total value |
| `network` | observations, multi-observed transactions, share attributed to an origin IP, mean origin confidence, `revised_origins` (transactions whose creator was heard only after somebody else), relay nodes, `standard_ports`, `nonstandard_port_share`, and what such ports and rotation across networks count as evidence in this capture (`ports_count`, `rotation_counts`: 1 in full, 0 not at all because most of the capture shows them) |
| `entity_links`, `actor_links` | how many links each ownership heuristic / actor rule produced |
| `risk_distribution`, `transaction_risk_distribution`, `actor_risk_distribution`, `ip_risk_distribution` | counts per level |
| `flagged_actors` | actors at HIGH or above: `total`, and `without_seed` (operations nobody had reported) |
| `patterns` | detected structures per type |
| `models` | every model with what it does and how much it flagged |
| `timeline` | transactions, value and HIGH-or-above transactions per bucket; buckets start on the hour (or at 00:00 UTC) and state their length in `seconds` |
| `geography` | the 20 origin countries and networks with the most HIGH-or-above transactions, plus `country_count`, `asn_count` and `attributed` (how many transactions the figures cover) |
| `evaluation` | only for datasets with `behavior_type` labels: for `illicit` and `ordinary` transactions how many are `flagged` themselves and how many are `reached` (they, or a wallet taking part, are a finding at HIGH or above), the same per label in `labels`, and precision and recall of each pattern detector in `detectors` (empty when the labels do not name structures). [`dataset.md`](dataset.md#labels) lists the labels that are understood |
| `provenance` | what a reader needs to repeat the analysis: platform version, settings, GeoIP edition |
| `ingestion` | same content as `/ingestion` |
| `stage_seconds`, `processing_seconds` | run time per stage and in total, saving included |

The ingestion report lists rows read, transactions, observations, rejected rows
by reason, repaired rows by reason, example row numbers, the column mapping
that was applied, unmapped columns, the detected amount unit and the time range.

## Leads

Each route returns a list ranked by risk. Optional parameters: `limit`
(default 200, maximum 5000) and `level` (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`).

| Method | Path | One row is |
|---|---|---|
| `GET` | `/alerts` | a wallet address |
| `GET` | `/alerts/transactions` | a transaction |
| `GET` | `/alerts/actors` | an actor (wallets operated together) |
| `GET` | `/alerts/ips` | an IP that originated transactions (`include_relays=true` adds relay-only IPs) |
| `GET` | `/patterns` | a detected structure (`type=peeling_chain`, `layering`, `rapid_passthrough` or `coinjoin`) |
| `GET` | `/clusters` | an entity community |
| `GET` | `/search?q=` | wallets, transactions, IPs, actors and patterns whose identifier contains `q` |

The first wallet lead of the demo capture (three of its five reasons are left out here):

```json
{
  "rank": 1,
  "wallet_id": "bc1q2dwlj6un9wc9qenenz2y4fng6lfgzrj78y7kxy",
  "risk_score": 96.55,
  "risk_level": "CRITICAL",
  "confidence": 0.99,
  "is_seed": false,
  "entity_id": "E6219", "entity_size": 20,
  "actor_id": "A2044", "actor_size": 89,
  "cluster_id": 48,
  "signals":       {"anomaly": 0.9778, "pattern": 0.9847, "taint": 0.7584, "network": 0.656},
  "contributions": {"anomaly": 16.266, "pattern": 36.784, "taint": 35.246, "network": 8.252},
  "patterns": ["layering"],
  "tags": ["structure"],
  "top_reason": "Intermediate in a layering structure (6 branches reconverge)",
  "reasons": [
    {"category": "pattern", "label": "Intermediate in a layering structure (6 branches reconverge)",
     "detail": "Layering: split across 7 fresh addresses, 6 branches reconverge on bc1qm6gh…garj with 97% of the value",
     "pattern_id": "layering-2578", "contribution": 36.78},
    {"category": "taint", "label": "100% of received value traces back to seed bc1qntmc…5t5d",
     "detail": "1.5351 BTC of 1.5351 BTC received is downstream of the seed, 3 hops away. As evidence it counts 76%: it weakens each time the money changes hands.",
     "contribution": 35.25}
  ]
}
```

- `rank` is the position among the leads the analysis found. Known seeds have
  rank 0: they were given, not found.
- `confidence` is a calibrated probability that the lead is right (1.0 for a
  seed); `risk_score` says how strong the evidence is.
- `signals` are the four inputs of the score, each between 0 and 1.
- `contributions` are their exact Shapley values in risk points; they sum to
  `risk_score`.
- `reasons` are sentences tied to evidence, ordered by the points they explain.
  Reasons with `contribution: 0` are context (entity membership, service-like
  entity).
- `tags`: `seed`, `cash-out` (dirty funds entering a service), `service`,
  `structure` (inside a laundering structure).

Transaction, actor and IP leads have the same `rank`, `risk_score`,
`risk_level`, `confidence` and `top_reason` fields, plus their own facts
(amounts and origin confidence; wallets, entities, IP footprint and whether the
actor is a `service`; role, originated/relayed counts and the share of traffic
from flagged wallets). An actor has the confidence of its riskiest wallet.

**Ids stay the same while a capture grows.** An entity (`E6219`) and an actor
(`A2044`) are numbered after their earliest address, a structure
(`layering-2578`) after its earliest transaction. Community numbers are handed
out again by each analysis.

## Evidence for one lead

| Method | Path | Returns |
|---|---|---|
| `GET` | `/wallets/{wallet_id}` | The lead plus detectors, feature attributions, features (with `feature_labels`), entity (with the `link` that attached the address, in words), actor, community, taint path, proceeds path, upstream exposure, patterns with the wallet's role, network footprint, transactions |
| `GET` | `/transactions/{txid}` | The lead plus inputs and outputs with their risk, detectors, feature attributions, patterns, the inferred origin with an explanation, and every network observation in time order |
| `GET` | `/actors/{actor_id}` | The lead plus reasons, member wallets, member entities with the link that attached each one, the IPs it broadcast from, and `suggested`: entities the graph embedding takes for the same owner. They are for the investigator to confirm and are not merged |
| `GET` | `/ips/{ip}` | The lead plus reasons, wallets and actors using it, ports, and the transactions it originated |

A transaction's `origin` names the `ip`, its `confidence`, whether it is
`attributed` to the wallet, and `lead_seconds`, the time until the next IP
announced the same transaction. `late_seconds` is set instead when the origin was
heard after somebody else's relay and recognised by its operator. Each entry of
`observations` has a `role`: `first seen`, `origin, heard late`, `origin
announcing again`, `relay` or `relay heard first`.

In `taint` and `proceeds`, `tainted_value` and `share` are the value that really
leads back to the source; `score` is what it counts as evidence, discounted for
every change of hands.

How an entity was attached to its actor is reported as a `link`:

```json
{"kind": "payment", "description": "broadcast from the same IP, and one pays the other directly",
 "txid": "0abf758c...", "with": "E6106", "ip": "146.70.20.9"}
```

`kind` is `payment` (same IP and a direct payment), `deposit` (same IP and the
same service deposit address) or `payment+deposit` (both money ties, no IP
needed, so `ip` is empty). The last two also name the deposit `address`.

## Link analysis

`GET /graph?dataset_id=&focus_type=&focus_id=&depth=1&mode=neighbourhood`

| Parameter | Values |
|---|---|
| `focus_type` | `wallet`, `transaction`, `pattern`, `cluster`, `actor`, `ip` |
| `depth` | 1 to 3 hops |
| `mode` | `neighbourhood` (everything the wallet took part in), `downstream` or `upstream` (follow the money forward or backward in time along the largest flows; tracing stops at services) |

```json
{
  "graph_available": true, "source": "local", "mode": "downstream", "limited": false,
  "nodes": [
    {"id": "bc1q2dwl...", "type": "Wallet", "label": "bc1q2dwl…7kxy", "risk_score": 96.55, "risk_level": "CRITICAL",
     "is_seed": false, "is_focus": true, "entity_id": "E6219", "actor_id": "A2044", "service": false},
    {"id": "5feef2f1...", "type": "Transaction", "label": "5feef2f1…1c39", "risk_score": 93.48, "risk_level": "CRITICAL",
     "is_seed": false, "is_focus": false, "timestamp": "2024-01-17T03:35:49.947000+00:00"},
    {"id": "146.70.20.9", "type": "IP", "label": "146.70.20.9", "is_focus": false, "country": "DE", "asn": 9009,
     "as_org": "M247 Europe SRL", "risk_score": 80.09, "risk_level": "CRITICAL", "is_relay": false}
  ],
  "edges": [
    {"id": "bc1q2dwl...>5feef2f1...", "source": "bc1q2dwl...", "target": "5feef2f1...", "type": "INPUT_FROM", "amount": 1.53512741},
    {"id": "5feef2f1...@146.70.20.9", "source": "5feef2f1...", "target": "146.70.20.9", "type": "OBSERVED_IN", "confidence": 0.821, "attributed": true}
  ]
}
```

Edge types: `INPUT_FROM` (wallet to transaction), `OUTPUT_TO` (transaction to
wallet), `OBSERVED_IN` (transaction to its origin IP), `RELAYED_BY`
(transaction to an IP that passed it on). `limited` is true when the node cap cut the
graph. Wallet nodes also carry `service` (a service-like entity) and
`trace_stopped` (a trace was not followed past this service); IP nodes carry
`is_relay`. The graph is always built from the stored analysis, so it is the
same whether or not Neo4j is running.

## Live monitoring

A monitor watches a folder for new capture files, or plays a stored capture back
in time order. Every arrival is added to a growing dataset, the whole of it is
analysed again, and an alert is raised for each lead that is **new**. The result
is an ordinary dataset, so every route above works on it while it grows.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/monitor` | The folder that is watched (`inbox`) and the monitor that is running, if any (`active`) |
| `POST` | `/monitor` | Start monitoring (`201`). One capture is monitored at a time; a second start answers `409` |
| `GET` | `/monitor/{dataset_id}` | Status: `state`, `stage`, what has arrived, alerts by kind, seconds to the next arrival |
| `GET` | `/monitor/{dataset_id}/alerts?after=&limit=` | Alerts, newest first. `after` returns only those with a higher id |
| `GET` | `/monitor/{dataset_id}/alerts.csv` | The same as a spreadsheet |
| `POST` | `/monitor/{dataset_id}/stop` | Stop after the analysis that is running. The capture stays and can be investigated |

`POST /monitor` body:

| Field | Default | Meaning |
|---|---|---|
| `mode` | required | `folder`: watch the inbox. `replay`: play `dataset_id` back |
| `dataset_id` | none | `replay`: the capture to play. `folder`: a capture that shows normal traffic (its leads are not alerted), or a live capture to continue |
| `seed_wallets` | those of the dataset | Known illicit wallets. Those not in the traffic yet alert when they appear |
| `threshold` | `HIGH` | Alert from this level on (`MEDIUM`, `HIGH`, `CRITICAL`) |
| `history` | `0.25` | `replay`: share of the time span that counts as history |
| `batches`, `interval_seconds` | `10`, `10` | `replay`: number of arrivals after the history, and the pause between them |

Alerts have a `kind`: `new` (an operation reaches the level), `growth` (further
wallets of one that was alerted), `escalation` (it rises a level), `cash-out`
(flagged funds arrive at an exchange), `watchlist` (a seed appears) or
`transaction` (flagged although none of its wallets is). Each names the wallet or
transaction to open (`focus_type`, `focus_id`), its risk, confidence and the
reasons. The figures describe the wallets that raised the alert: `wallets` (how
many), `received` (BTC that came from others; what they pass among themselves is
the same money and not counted again), `transactions`, and `ips` (how many IPs
they sent from; `ip` is the one they used most).

## Exports and reports

| Method | Path | Returns |
|---|---|---|
| `GET` | `/export/{kind}.csv?dataset_id=` | Ranked leads as CSV. `kind`: `wallets`, `transactions`, `actors`, `ips`, `patterns`. `limit` up to 50,000 |
| `GET` | `/report/{kind}/{identifier}?dataset_id=` | A Markdown evidence sheet for one `wallet`, `transaction`, `actor` or `ip` |
| `GET` | `/report/case.html?dataset_id=&leads=10&actor_id=` | The case report: one self-contained HTML file, laid out for A4, with the source file and its SHA-256, the settings, the leading operations and the evidence for each. `actor_id` limits it to one operation |

In the CSV files a cell that a spreadsheet would run as a formula is defused with
a leading apostrophe.

## Example session

```bash
API=http://127.0.0.1:8000/api

# upload and analyse, about 25 s (POST $API/datasets/example adds the same file without an upload)
ID=$(curl -s -F file=@data/synthetic/transactions.csv $API/datasets/upload | python3 -c 'import json,sys; print(json.load(sys.stdin)["dataset_id"])')
curl -s -X POST $API/analyze -H 'Content-Type: application/json' -d "{\"dataset_id\": \"$ID\"}" > /dev/null

# give it the reported ransom addresses, then read the top leads
SEEDS=$(python3 -c 'import json; print(json.dumps(open("data/synthetic/seed_wallets.txt").read().split()))')
curl -s -X PUT $API/datasets/$ID/seeds -H 'Content-Type: application/json' -d "{\"seed_wallets\": $SEEDS}" > /dev/null
curl -s "$API/alerts?dataset_id=$ID&limit=5" | python3 -m json.tool | head -40
curl -s "$API/export/wallets.csv?dataset_id=$ID" -o leads_wallets.csv
curl -s "$API/report/case.html?dataset_id=$ID" -o case.html      # open it in a browser and print it to PDF

# play the capture back as live traffic, wait until it is over (about two minutes) and read the alerts
LIVE=$(curl -s -X POST $API/monitor -H 'Content-Type: application/json' -d "{\"mode\": \"replay\", \"dataset_id\": \"$ID\", \"interval_seconds\": 0}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["dataset_id"])')
until curl -s $API/monitor/$LIVE | grep -q '"active":false'; do sleep 2; done
curl -s "$API/monitor/$LIVE/alerts?limit=5" | python3 -m json.tool
```
