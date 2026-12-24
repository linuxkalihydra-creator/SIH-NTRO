# Technical write-up

**AI-Powered Monitoring & Analysis of Bitcoin Transaction Traffic** (NTRO, Smart India Hackathon, problem statement 26146)

The platform reads a bulk capture of Bitcoin transaction traffic, connects the network layer (IP, port, timing) with the blockchain layer (wallets, transactions, amounts), and returns a ranked list of leads. Each lead has a risk score, a confidence and the evidence behind it. It can also watch traffic as it arrives and raise an alert for every new lead. Everything runs in one offline process on Linux, GeoIP lookups included.

On ten independently generated captures, 99.7% of the wallets it rates HIGH or CRITICAL are true leads, and 3,106 of 3,110 illicit transactions lead to such a finding. Formulas, thresholds, ablations and references are in the annex, [`methods.md`](methods.md).

## 1. Approach

```text
capture rows ─► transactions with their network sightings ─► GeoIP (bundled database)
                     │
     ┌───────────────┼──────────────────────────┐
     ▼               ▼                          ▼
 origin IP      laundering structures      ownership: address ─► entity ─► actor
     └───────┬───────┴──────────┬───────────────┘
             ▼                  ▼
     anomaly ensemble     risk propagation
             └────────┬─────────┘
                      ▼
      risk, confidence, points per signal, reasons ─► ranked leads, graph, alerts, reports
```

Three decisions shape the rest.

- **A row is a sighting, not a sender.** The capture shows who relayed a transaction. The first sighting is taken as the origin only when it is clearly ahead of the next one and the IP is not a node that mostly relays. A later sighting takes its place when it came from an IP the operator is known to use. This attributes 91% of transactions, and 99.5% of those correctly.
- **Behaviour is judged per operator, not per address.** Most addresses are used once or twice, which says little. Addresses of one owner form an *entity*. Entities run together form an *actor*.
- **Weak evidence needs support.** Being unusual or using a VPN is not a crime. Such signals count in full only when a second one agrees.

## 2. Models, and why these

A seized capture comes without labels, so no detector is supervised. All of them run on scikit-learn, SciPy and NumPy, which install offline. The same capture gives the same result, on a server as with a laptop's instruction set.

| Task | Method | Why this one |
|---|---|---|
| **Entity clustering** | Common-input ownership (CoinJoins removed first), change-address rules, continuity inside laundering structures | Each merge has a stated reason. A wrong merge spoils every later conclusion, so the rules decline when evidence is ambiguous. No merge was wrong in ten captures |
| | DeepWalk graph embeddings with HDBSCAN | Finds fragments of one wallet that never spend together, and groups entities into communities. The pairs are suggested to the analyst and never merged automatically |
| | Actor linking: two of three clues must agree (same IP, direct payment, same exchange deposit address) | Reassembles an operator who hops between networks, which no single clue does |
| **Anomaly detection** | Isolation Forest, autoencoder neural network and ECOD, on 17 features of each actor and 10 of each transaction | They find outliers in different ways, so agreement means something. A separate test catches a single amount that is off the scale |
| **Peeling chains and mixing** | Detectors for peeling chains, fan-out/fan-in layering, rapid pass-through and CoinJoins | Speed and length tell a laundering chain from someone paying bills. Each finding lists its transactions and the role of every wallet |
| **Risk scoring** | Value-weighted taint from seed wallets, replayed in time order. The same from detected structures, so it also works with **no seed at all** | Marking everything dirty money ever touched turns the whole capture red. Weighting by value keeps a busy exchange low and a hop wallet high |

The four signals (anomaly, structure, taint, network) are combined with a noisy-OR into a risk from 0 to 100. **Confidence** is a separate figure: the calibrated probability that the lead is right. In the ten captures the flagged leads said 93% on average, and 93% were right.

**Is it more than rules?** Yes, and the difference is measured (`scripts/ablation.py`). Without the anomaly models, the share of true leads found at HIGH or above falls from 88% to 71%, and from 86% to 58% in the worst capture. They find the darknet vendor, who has neither a seed nor a laundering structure. Their price is a few more false alarms at MEDIUM.

## 3. Explainability

Every lead answers "why was this flagged?" in three steps, and each step links to the data.

1. **Points per signal.** With four signals the exact Shapley value of each can be computed, so the points add up to the score with nothing left over, also as they are printed.
2. **Reasons.** Each signal becomes a sentence tied to evidence: the structure and its graph, the path back to the seed, the IP and the other wallets on it, the transaction that ties an address to its owner.
3. **Features.** For the anomaly models, the features that drove the result, with their values and how rare they are.

```text
Wallet bc1q2dwl…7kxy     risk 96.5 CRITICAL     confidence 99%
 +36.8  structure  Intermediate in a layering structure (6 branches reconverge on one address with 97% of the value)
 +35.2  taint      100% of the value it received traces back to a reported ransom address, 3 hops away
 +16.3  anomaly    Its actor (89 wallets) is an outlier for 3 of 3 detectors, top 0.2%
  +8.2  network    43% of its actor's broadcasts used non-standard ports
```

The same evidence can be printed as a case report, which names the source file with its SHA-256 and the settings used.

## 4. Results

No official dataset exists, so a generator simulates a two-month economy: 1,500 people, exchanges, merchants, two ransomware groups (one never reported), mules and a darknet vendor. Seed wallets are left out of every figure, because they are given and not found.

| Ten captures of 10,000 transactions | Mean | Worst |
|---|---|---|
| Precision of the 100 top leads | 100% | 100% |
| Wallets at HIGH or above: precision | 99.7% | 98.5% |
| Wallets at HIGH or above: recall | 87.5% | 85.6% |
| Average precision of the ranking | 0.973 | 0.963 |
| Illicit transactions that lead to a finding at HIGH or above | 99.9% | 99.3% |
| Ordinary transactions that do | 0.13% | 0.18% |
| Ransomware victims at HIGH or above (1,108 in all) | none | none |

A **second, independent generator** hides structures in random traffic that breaks our assumptions, next to honest look-alikes such as payrolls and payment processors. Every structure planted in nine such captures was found and flagged. No innocent wallet or transaction reached HIGH, but the payment processors were flagged at MEDIUM.

**Live monitoring** was measured by playing the demo capture back: 77 alerts about wallets, all of them right, and each of the 47 laundering structures was alerted by the arrival that completed it.

## 5. Limits

- All data is synthetic. The figures show that the method works as designed, not how it will do on seized data.
- On unfamiliar data, MEDIUM leads are over-confident. HIGH and CRITICAL held up.
- Behind Tor or a VPN the origin is the exit node, not the person.
- PayJoin, slow peeling and well-made CoinJoins defeat the heuristics they target.
- A score is a lead for an investigator, not proof of ownership or crime.
