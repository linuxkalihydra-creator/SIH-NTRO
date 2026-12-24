# Requirement checklist

Every requirement of problem statement 26146 (*AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic*, NTRO),
where it is met, and how to check it. The quotes are from the statement.

Start the platform with `bash run.sh --demo` and open http://127.0.0.1:8000. Commands are run from the project folder.
Without `uv`, replace `uv run python` with `.venv/bin/python`. Results are from the synthetic captures described in
[`dataset.md`](dataset.md), and [`methods.md`](methods.md#9-evaluation) explains how they were measured.

## The objective

| Requirement | How it is met | Check it |
|---|---|---|
| "a complete system (offline)" | One Python process serves the analysis, the API and the dashboard. GeoIP databases, fonts and the world map are part of the project. Nothing is loaded from the internet | Disconnect the machine and run the demo. [How it was checked](#offline-check) |
| "ingests bulk Bitcoin transaction/network metadata (in CSV/JSON/XML)" | Streaming readers for all three, also compressed with gzip | Upload `data/synthetic/transactions.csv`, `.json` or `.xml`. All three hold the same capture and give the same transactions |
| "correlates network-layer (IP/port/timing) observations with blockchain-layer (wallet/TXID/amount) data" | All sightings of a transaction are merged. Their timing shows which IP created it, with a confidence, and that IP is tied to the wallets that spend | Open a transaction and its *Network* tab: every sighting in time order, and why the origin was or was not attributed. **99.5% of attributed origins are right** |
| "applies AI/ML to detect anomalies, cluster entities, and generate prioritized, explainable investigative leads" | See the next two sections | The ranked list on the left of the dashboard |

## Challenge objectives

| Requirement | How it is met | Check it |
|---|---|---|
| "Ingest & parse a bulk metadata dataset (timestamp, src/dst IP & port, TXID, input/output wallet addresses, amounts, fee, script type)" | All these fields are read. Column names, list encodings, time formats and BTC or satoshi are recognised. Rows that cannot be used are counted by reason and never dropped silently | *Data quality* at the bottom of the dashboard: rows read, rejected, repaired, and how each column was understood |
| "Build an entity/transaction graph linking IPs, wallets, and transactions" | A graph of wallets, transactions and IPs, grouped into owners (*entities*) and operations (*actors*). It can also be written to Neo4j | *Link analysis* of any lead. **Follow the money** traces it forward in time, **Where it came from** backward |
| "Implement AI/ML detection use case with a working model not just rules" | Isolation Forest, an autoencoder neural network and ECOD judge behaviour. DeepWalk embeddings with HDBSCAN group the payment graph. A logistic model gives the confidence | *Models and evaluation* at the bottom of the dashboard. `scripts/ablation.py` measures what is lost without the models: **the share of true leads found at HIGH or above falls from 88% to 71%** |
| "Generate a ranked, explainable alert list (why a wallet/transaction was flagged, with a confidence score)" | Wallets, transactions, actors and IPs, ranked by risk. The points of each score add up exactly, each has a reason with evidence, and the confidence is a calibrated probability | Click a lead: *Why flagged*. **99.7% of the wallets at HIGH or above are right**, and all of the top 100 |
| "Present findings via a simple dashboard or link-analysis visualization" | One page with both | http://127.0.0.1:8000 |

## Suggested AI/ML focus areas: all four

| Focus area | What was built | Measured on ten captures |
|---|---|---|
| **Entity clustering**: "Group wallets likely owned by one entity using common-input-ownership + graph embeddings" | Common-input ownership (CoinJoins removed first) and change-address rules merge addresses. Graph embeddings suggest further wallets of the same owner and draw communities | No owner was mixed with another. Suggested pairs are right in 99.4% of cases |
| **Anomaly detection**: "Flag statistically unusual transactions/flows" | An ensemble of three models on 17 features of each actor and 10 of each transaction, and a separate test for one amount that is off the scale | On its own it ranks leads with an average precision of 0.86. Without it, the vendor's change addresses at HIGH fall from 95% to 40% |
| **Peeling-chain/mixing detection**: "Detect laundering-pattern transaction sequences (peeling chains, CoinJoin-like structures)" | Detectors for peeling chains, CoinJoins, fan-out/fan-in layering and rapid pass-through wallets | All 1,857 planted transactions were found. Precision: peeling 0.86, layering 1.00, pass-through 0.98, CoinJoin 1.00 |
| **Risk scoring**: "Propagate risk scores from seed illicit wallets via algorithms" | Value-weighted taint, replayed in time order from the seeds. The same from detected structures, so it works **without any seed** too | 3,106 of 3,110 illicit transactions lead to a finding at HIGH or above, against 0.13% of ordinary ones |

## Dataset

| Requirement | How it is met | Check it |
|---|---|---|
| "a synthetic dataset modelled on real Bitcoin P2P/transaction fields" | `scripts/generate_dataset.py` simulates a two-month economy: users, exchanges, merchants, two ransomware groups, mules and a darknet vendor. Inputs, outputs and fees balance exactly | [`dataset.md`](dataset.md). A **second, independent generator** (`scripts/stress_test.py`) makes the kind of file somebody else would bring |
| "Minimum fields: timestamp, src_ip, dst_ip, src_port, dst_port, txid, input_addresses[], output_addresses[], input_amounts[], output_amounts[], geo_country/asn" | A file with only these fields is fully supported | Upload one, or look at the head of `data/synthetic/transactions.csv` |
| "integrate open source downloadable Geo IP database" | DB-IP Lite country and ASN databases (CC BY 4.0), read locally and bundled with the project. MaxMind GeoLite2 also works | `uv run python -m backend.enrichment.geoip 8.8.8.8`, or the world map in the dashboard |

## Deliverables

| Requirement | Where |
|---|---|
| "Workable complete offline solution for linux platform" | `bash run.sh`. For a machine without internet, `scripts/make_offline_bundle.sh` packs everything into one archive |
| "Working prototype (code repo) with ingestion, correlation, and AI/ML model" | `backend/ingestion/`, `backend/correlation/`, `backend/ml/`, with 367 automated tests (three of them need a running Neo4j) |
| "Short technical write-up: approach, model choice, and explain ability method" | [`technical-writeup.md`](technical-writeup.md), about three pages. The formulas are in the annex [`methods.md`](methods.md) |
| "Dashboard/visualization showing flagged entities and evidence for each flag" | The dashboard, and a printable case report (button *Report*) |

## Beyond the statement

| Addition | Why an investigator needs it |
|---|---|
| **Live monitoring** (button *Monitor*) | The title asks for *monitoring*. The platform watches a folder, or replays a stored capture, and alerts for every new lead. In a replay of the demo capture all 77 alerts about wallets were right, and each of the 47 laundering structures was alerted by the arrival that completed it |
| **Works without a tip-off** | Most operations are never reported. In the demo capture the second ransomware group has no seed wallet, and all of its collection addresses are found |
| **Protects the innocent** | None of the 1,108 ransomware victims in ten captures reaches HIGH, although they paid the criminals directly |
| **Case report** | A printable file with the findings, the evidence, the settings, and the source file with its SHA-256 |
| **Repeatable** | The same capture gives the same result, to the last decimal, on a server as with a laptop's instruction set. This was compared on ten captures ([`methods.md`](methods.md#the-same-result-every-time)) |
| **Cash-out points** | The exchange deposit addresses where dirty money arrived. The exchange can name the customer |
| **Honest about its limits** | [`methods.md`](methods.md#10-limitations) says where it fails, and the confidence is tested on data it was not fitted on |

## Offline check

The platform was started with `bash run.sh --demo`, and every network call of all its processes was recorded with
`strace`. During the recording it analysed the demo capture, took an upload of the same capture as XML and analysed that,
wrote a case report, and served the dashboard to a browser.

- Not one call went to another machine, not even a name lookup.
- The only calls stayed on the machine itself: `run.sh` asks whether its port is free, and the platform looks for the
  optional Neo4j database at port 7687.
- The browser requested nothing from any other address, neither for the dashboard nor for the API reference at `/docs`.

To repeat it:

```bash
strace -f -e trace=connect,sendto,sendmsg,sendmmsg -o calls.txt bash run.sh --demo
grep AF_INET calls.txt | grep -v 127.0.0.1        # prints nothing
```

Only the first installation needs the packages: from the internet, or from the archive that
`scripts/make_offline_bundle.sh` builds on a connected machine. That way was recorded too, from the unpacked archive in an
empty folder to the finished analysis: again no call to another machine.
