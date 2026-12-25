# Bitcoin Investigation Platform(Built by Team Utkarsh-Winners SIH 2025)

**Offline, AI-powered monitoring and analysis of Bitcoin transaction traffic.**
The platform reads a bulk capture of transaction and network metadata (CSV,
JSON or XML), connects the network layer (IP, port, timing) with the blockchain
layer (wallet, TXID, amount), and returns a ranked list of leads. Every lead has
a risk score, a confidence and the evidence behind it. It can also watch traffic
as it arrives and raise an alert for every new lead.

Built for Smart India Hackathon problem statement 26146, *AI-Powered Monitoring
& Analysis of Bitcoin Transaction Traffic* (National Technical Research
Organisation).

**Live demo (view-only):** https://clouds-dallas-stating-cross.trycloudflare.com/

The demo shows the analysed example capture, a replay with its alerts, the leads, graphs and reports. Uploading and
changing data are switched off there. The address is temporary ([`docs/deployment.md`](docs/deployment.md)); to run the
platform yourself:

```bash
git clone https://github.com/linuxkalihydra-creator/SIH-NTRO.git && cd SIH-NTRO
bash run.sh --demo          # then open http://127.0.0.1:8000
```

![The dashboard with the findings, the ranked leads and the reasons for one of them](docs/images/dashboard.png)

| Document | What it covers |
|---|---|
| This README | What was built, setup, use, results |
| [`docs/requirements.md`](docs/requirements.md) | Every requirement of the statement, where it is met, how to check it |
| [`docs/technical-writeup.md`](docs/technical-writeup.md) | The short technical write-up: approach, model choice, explainability, results, limits |
| [`docs/demo.md`](docs/demo.md) | A demonstration in eight minutes, and answers to likely questions |
| [`docs/methods.md`](docs/methods.md) | Annex to the write-up: formulas, thresholds, measurements, references |
| [`docs/pipeline.md`](docs/pipeline.md) | Stages, commands, output files, settings, run time |
| [`docs/dataset.md`](docs/dataset.md) | Input fields and formats, the synthetic captures |
| [`docs/api.md`](docs/api.md) | HTTP API |
| [`docs/neo4j.md`](docs/neo4j.md) | Graph schema and example Cypher queries |

## 1. What was asked, and what was built

| Challenge objective | How it is met |
|---|---|
| Ingest and parse a bulk metadata dataset | Streaming CSV, JSON and XML readers, also for gzip. Column names, list encodings, timestamps and amount units are recognised. Rejected and repaired rows are counted by reason and shown |
| Build an entity/transaction graph linking IPs, wallets and transactions | A flow graph of wallets, transactions and IPs, grouped into owners (*entities*) and operations (*actors*). Neo4j is supported and optional |
| Implement an AI/ML detection use case with a working model, not just rules | All four suggested focus areas, combined into one score (table below) |
| Ranked, explainable alert list with a confidence score | Ranked wallets, transactions, actors and IPs. Each score splits exactly into points per signal, each point has a reason tied to evidence, and the confidence is the calibrated probability that the lead is right |
| Dashboard or link-analysis visualisation | One page with both, which can follow the money forward and backward |

| Focus area | What was built |
|---|---|
| Entity clustering (common-input ownership + graph embeddings) | Common-input ownership with CoinJoins removed, change-address rules and continuity inside laundering structures. DeepWalk embeddings suggest further wallets of the same owner and, with HDBSCAN, draw communities |
| Anomaly detection | An ensemble of Isolation Forest, an autoencoder neural network and ECOD on the behaviour of actors and on transactions, with the features behind each result |
| Peeling-chain and mixing detection | Detectors for peeling chains, CoinJoins, fan-out/fan-in layering and rapid pass-through wallets |
| Risk scoring by propagation from seed wallets | Value-weighted taint from the seeds, and from detected structures, so it also works without any seed |

Beyond the statement: **live monitoring** of a folder or a replayed capture, and
a printable **case report**.

## 2. Setup

### Requirements

- Linux on an x86-64 machine, with 2 GB of memory and 1 GB of free disk space.
  Setup was tested on Ubuntu 24.04 and on a clean Ubuntu 22.04, an earlier
  version on Kali.
- `bash`, `git`, and an internet connection for the first start (or the
  [offline bundle](#3-going-offline)).
- Python 3.12 or newer with its `venv` module, or [`uv`](https://docs.astral.sh/uv/).
  **If the machine has neither, `run.sh` fetches a private Python** into the
  folder `.tools` (this needs `curl`, `wget` or any Python 3). It needs no
  `sudo` and changes nothing outside the project folder.

Nothing else. The built dashboard and the GeoIP databases are part of the
project. Node.js is needed only to change the dashboard. Neo4j is optional.

### Start

```bash
bash run.sh --demo
```

`run.sh` creates the Python environment on first use (with `uv` and the lock
file when `uv` is installed, otherwise with `python3 -m venv` and
`requirements.txt`, or with a private Python, see above), analyses the bundled capture, and starts one process that
serves both the API and the dashboard:

| URL | What |
|---|---|
| http://127.0.0.1:8000 | Dashboard |
| http://127.0.0.1:8000/docs | Interactive API reference |
| http://127.0.0.1:8000/api/health | Status, and whether Neo4j is reachable |

The first start takes about a minute on a normal connection, later ones a few
seconds. To remove everything it installed, delete `.venv`, `.tools` and `.deps`.

`bash run.sh` without `--demo` starts with whatever datasets are already
stored. `HOST=0.0.0.0 PORT=9000 bash run.sh` changes the address. The service
has no login, so keep it on `127.0.0.1` unless it sits behind a proxy that
authenticates.

### GeoIP

The free DB-IP Lite country and ASN databases (CC BY 4.0) ship with the project
and are read locally, so countries and networks work on the first run without
any download. `scripts/download_geoip.py` fetches a newer edition. To use
MaxMind GeoLite2 instead, place `GeoLite2-Country.mmdb` and `GeoLite2-ASN.mmdb`
in `data/geoip/`.

### Optional: Neo4j

```bash
cp .env.example .env            # set NEO4J_PASSWORD
bash run.sh --demo --neo4j      # starts the neo4j container from docker-compose.yml
```

With Neo4j running, every analysed dataset is also written as a property graph
that can be queried in Cypher ([`docs/neo4j.md`](docs/neo4j.md)). Without it,
everything else works and the link graph is served from the stored analysis.

### Optional: everything in containers

```bash
cp .env.example .env && docker compose up -d --build     # platform + Neo4j on 127.0.0.1:8000
```

### Optional: a public demo

The current one is at https://clouds-dallas-stating-cross.trycloudflare.com/. To put up your own:

```bash
bash deploy/deploy.sh       # Linux with systemd; prints a public link that is view-only, and one for you
```

[`docs/deployment.md`](docs/deployment.md) says what runs and how long the link lasts.

### Settings

Every setting is optional. Copy `.env.example` to `.env` and see
[`docs/pipeline.md`](docs/pipeline.md#settings) for the list, for example the
folder to watch, the largest upload, or the ports that count as standard.

## 3. Going offline

Nothing calls an external service at run time: no CDN fonts or scripts, no
blockchain API, no remote GeoIP lookup, no telemetry.

**A machine that was online once** stays usable after it is disconnected, as
soon as `bash run.sh` has created the environment.

**An air-gapped machine** gets a bundle built on a connected Linux machine with
the same Python minor version and CPU architecture:

```bash
bash scripts/make_offline_bundle.sh      # -> offline-bundle/bitcoin-investigation-platform-offline.tar.gz
```

The archive holds the source, every Python dependency as a wheel, the built
dashboard, the GeoIP databases and the demo capture. On the target:

```bash
tar xzf bitcoin-investigation-platform-offline.tar.gz
cd bitcoin-investigation-platform && bash run.sh --demo
```

The target needs only Python and about 600 MB of disk space. `run.sh` installs
from the bundled wheels without touching the network, and it also works where
the `venv` module and `pip` are missing. Uploads, watched traffic and settings of
the machine it was built on are left out of the archive.

This was tested from the unpacked archive to the running dashboard, which takes
about a minute, with every network call recorded: none went to another machine
([`docs/requirements.md`](docs/requirements.md#offline-check)).

## 4. Using the dashboard

Everything happens on one page. The bar at the top holds the dataset, the search
and the buttons Upload dataset, Seeds, Monitor and Report. Below it are the
findings in one sentence, the ranked leads next to the investigation of the
selected one, the world map and activity over time, the data quality, and the
models with their evaluation. An empty installation offers to analyse the
bundled example.

![Follow the money: a trace from one wallet through a laundering structure](docs/images/follow-the-money.png)

A typical investigation:

1. **Upload dataset**: drop or choose a capture, or open the demo. The page shows
   the progress stage by stage. *Data quality* says how the columns were
   understood and which rows were rejected or repaired, and why.
2. **Add seeds**, if there are any: known illicit addresses, such as a reported
   ransom address (the demo uses `data/synthetic/seed_wallets.txt`). Risk is
   propagated again in about a second. Without seeds the platform still finds
   laundering structures, their proceeds and their cash-out points.
3. **Work the leads.** *Why flagged* splits the score into points and gives the
   reason for each. *Link analysis* draws the wallet with its transactions,
   counterparties and IPs. **Follow the money** traces the funds forward in
   time, **Where it came from** backward. The evidence tabs list transactions,
   network, ownership, taint, structures and features.
4. **Change the unit.** Actors ranks whole operations, IPs the infrastructure
   behind them, Transactions the single payments with every sighting, and
   Structures each peeling chain, layering structure, pass-through and CoinJoin.
5. **Monitor.** Watch a folder for new capture files, or play a stored capture
   back as live traffic. Every new lead raises an alert.
6. **Report.** Print a case report with the evidence, the settings and the
   SHA-256 of the source file. Ranked leads are also available as CSV, and each
   lead as a Markdown sheet.

![Live monitoring: alerts as traffic arrives](docs/images/live-monitoring.png)

Leads are starting points for an investigator, not proof of identity, ownership
or crime.

## 5. Command line

```bash
uv run python scripts/run_analysis.py --input data/synthetic/transactions.csv \
    --seeds data/synthetic/seed_wallets.txt --output-dir data/processed     # leads, CSVs, evidence sheets
uv run python scripts/monitor.py --folder data/inbox                        # alerts for new traffic
uv run pytest -q                                                            # tests
bash demo.sh                                                                # generate, analyse, evaluate, test
```

The figures in section 7 come from these:

```bash
uv run python scripts/evaluate_models.py       # the bundled capture against its ground truth
uv run python scripts/benchmark.py             # ten newly generated captures
uv run python scripts/stress_test.py           # a second, independent generator
uv run python scripts/ablation.py              # what each part contributes
uv run python scripts/calibrate_confidence.py --check     # is the confidence right?
```

Without `uv`, use `.venv/bin/python` instead of `uv run python`. `make help`
lists the most common commands, and [`docs/pipeline.md`](docs/pipeline.md) has
the options and output files.

## 6. How it works

```text
capture file ─► ingest ─► GeoIP ─► flow index ─► patterns ─► origin IP per transaction
                                                    │               │
                               ownership: address → entity → actor ◄┘
                                                    │
              anomaly ensemble (actors, transactions) + risk propagation (seeds, structures, IPs)
                                                    │
        fusion ─► risk · level · confidence · points per signal · reasons ─► leads, graph, exports
```

- **A row is a sighting.** The same transaction appears once per relay that was
  captured. The earliest sighting is taken as the origin only when it is clearly
  ahead of the next one and the IP is not a relay node. A later one takes its
  place when it came from an IP the operator is known to use. 91% of
  transactions are attributed this way, 99.5% of them correctly.
- **Three levels of "who".** Addresses are merged into *entities* by ownership
  rules that refuse to decide when the evidence is ambiguous. Entities are
  joined into *actors* when two independent clues agree: the same broadcast IP,
  a direct payment, or deposits into the same exchange account.
- **Four signals.** Statistical anomaly of the actor's behaviour, the strongest
  laundering pattern the wallet takes part in, taint from seeds or from
  detected structures, and the network footprint.
- **Weak evidence needs corroboration.** Being unusual or using a VPN is not a
  crime. Those signals count in full only when another signal supports them.
- **Every score is explained.** With four signals the exact Shapley value of
  each is computed, so the points always add up to the score.

The reasoning is in [`docs/technical-writeup.md`](docs/technical-writeup.md),
the formulas and references are in [`docs/methods.md`](docs/methods.md).

## 7. Results

Nothing is fitted to the ground truth of these captures. Seed wallets are left
out of every metric, because they are given, not detected. A "true lead" is an address of an
illicit actor, or an exchange deposit address an illicit actor cashes out
through.

**Ten independently generated captures** (10,000 transactions and about 20,000
addresses each; `scripts/benchmark.py`):

| Metric | Mean | Worst capture |
|---|---|---|
| Average precision of the wallet ranking | 0.973 | 0.963 |
| Precision of the top 100 leads | 1.000 | 1.000 |
| HIGH or CRITICAL wallets: precision / recall | 0.997 / 0.875 | 0.985 / 0.856 |
| MEDIUM or above: precision / recall | 0.927 / 0.947 | 0.891 / 0.931 |
| Illicit transactions that lead to a finding at HIGH or above | 99.9% | 99.3% |
| Ordinary transactions that do | 0.13% | 0.18% |
| Entities: share of merged pairs with one true owner | 1.000 | 1.000 |
| Origin IP attributions that are correct | 99.5% | 99.4% |

None of the 1,108 ransomware victims in these captures reaches HIGH. No single
signal comes close to the fused score (average precision: anomaly 0.86,
structure 0.91, taint 0.90, network 0.79, fused 0.97). Precision and recall of
the structure detectors: peeling chain 0.86 / 1.00, layering 1.00 / 1.00, rapid
pass-through 0.98 / 1.00, CoinJoin 1.00 / 1.00.

`scripts/stress_test.py` repeats the test on a second, independent generator,
and `scripts/ablation.py` takes out one part of the pipeline at a time.

**Run time** of the analysis on a small cloud machine (two virtual CPUs at
2.5 GHz, 2 GB of memory):

| Transactions | Capture rows | Wallets | Time |
|---|---|---|---|
| 10,000 | 20,341 | 20,342 | 15 s |
| 50,000 | 102,264 | 100,372 | 63 s |

These numbers measure the method against a simulation. They show that it works
as designed across many random economies, not how it would perform on real
case data.

## 8. Project layout

```text
backend/
  ingestion/     readers (CSV/JSON/XML, gzip), schema and aliases, normaliser, dataset store
  monitoring/    watched folder and replay, alerts for new leads
  enrichment/    offline GeoIP country and ASN lookups
  correlation/   flows.py (time-ordered flow index), network.py (origin inference, IP footprints)
  ml/            patterns, entities (ownership, actors, embeddings), features, anomaly,
                 propagation, scoring (fusion, Shapley, reasons)
  graph/         Neo4j client
  pipeline/      orchestrator, investigation (models and snapshot), views (queries, graphs),
                 exports, case report
  api/main.py    FastAPI: routes at / and /api, built dashboard at /
frontend/        React + Vite + Cytoscape dashboard; dist/ is the committed build
scripts/         run_analysis, monitor, generate_dataset, evaluate_models, benchmark, stress_test,
                 ablation, calibrate_confidence, load_demo, download_geoip, make_offline_bundle.sh
data/synthetic/  demo capture (CSV, JSON, XML), seed list, ground truth
data/geoip/      the bundled DB-IP Lite databases
docs/            requirements, write-up, demo, methods, pipeline, dataset, API, Neo4j, deployment
deploy/          puts a view-only demo online (systemd services, Cloudflare tunnel)
tests/           ingestion, correlation, models, pipeline, monitoring, reports, API, quality floors
run.sh  demo.sh  Makefile  Dockerfile  docker-compose.yml
```

To change the dashboard: `cd frontend && npm ci && npm run dev` (it proxies
`/api` to the API on port 8000), then `npm run build` to refresh `dist/`.

## 9. Troubleshooting

| Symptom | What to do |
|---|---|
| `run.sh` says it cannot create a Python environment | Install `uv`, or `sudo apt install python3-venv`. Python must be 3.12 or newer |
| The installation was interrupted | Start `run.sh` again. It completes what is missing |
| The page at `/` is the API reference, not the dashboard | `frontend/dist` is missing. Run `cd frontend && npm ci && npm run build`, or use the offline bundle |
| The foot of the page says Neo4j is not connected | Nothing depends on it. To use it, start it (`docker compose up -d neo4j`) and check `NEO4J_PASSWORD` in `.env` |
| A dataset says it must be analysed again | It was analysed by an older version. Press **Analyse** |
| Countries or networks look wrong | Addresses move. `uv run python -m backend.enrichment.geoip` names the edition in use, and `scripts/download_geoip.py` fetches a newer one |
| Many rows rejected on upload | Open the data-quality panel: it lists the reasons, example rows and how each column was understood |

## 10. Limitations

- The evaluation is synthetic. The simulator and its laundering typologies are
  ours.
- Flows are followed by address, because the input has addresses and not UTXO
  outpoints.
- Ownership and pattern heuristics can be evaded: PayJoin, slow peeling,
  randomised layering.
- The origin of a transaction is the last hop the sensors saw. Behind Tor or a
  VPN that is the exit, not the person.
- Linking wallets through a shared exchange deposit address assumes one account
  per deposit address. The clues behind every link are shown so an analyst can
  reject one.

[`docs/methods.md`](docs/methods.md#10-limitations) has more detail.

## Disclaimer

A research prototype built for the Smart India Hackathon. All transactions,
wallets and activities in the included data are synthetic. Generated IPs lie in
public ranges so that GeoIP databases can resolve them, and say nothing about
the real hosts at those addresses. Scores are investigative leads, not proof of
identity, ownership or criminal activity.

## Third-party material in this repository

- **GeoIP data**: "IP Geolocation by DB-IP" (https://db-ip.com), CC BY 4.0, in `data/geoip/`.
- **Swagger UI** for the API reference, Apache License 2.0, in `backend/api/swagger/`.
- **Libraries and fonts of the dashboard**: licences in `frontend/dist/assets/licenses.txt` and
  `licenses-fonts.txt`, linked at the bottom of the page.
- **Country outlines**: Natural Earth, public domain.
