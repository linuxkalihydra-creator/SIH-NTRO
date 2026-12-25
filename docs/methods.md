# Methods: annex to the technical write-up

[`technical-writeup.md`](technical-writeup.md) is the short version. This annex gives the formulas, thresholds,
measurements and references behind it. Every constant named here can be found in the code file given with it.

1. [Correlating the two layers](#1-correlating-the-two-layers)
2. [Who belongs together](#2-who-belongs-together)
3. [Anomaly detection](#3-anomaly-detection)
4. [Laundering structures](#4-laundering-structures)
5. [Risk propagation](#5-risk-propagation)
6. [Risk, level and confidence](#6-risk-level-and-confidence)
7. [Explanations](#7-explanations)
8. [Live monitoring](#8-live-monitoring)
9. [Evaluation](#9-evaluation)
10. [Limitations](#10-limitations)

## 1. Correlating the two layers

*Code: `backend/correlation/network.py`, `backend/enrichment/`*

**One row is one sighting.** A sensor in the peer-to-peer network logs who announced a transaction to it. The same
transaction is usually seen several times, from several IPs. Rows with one TXID are therefore merged into one
transaction with a list of sightings, in time order.

**A coarse clock.** Many captures are stamped to the minute, the hour or the block, so several steps of a chain carry the
same time. Among equal times, the transaction that pays an address is read before the one that spends from it.

**Origin inference.** A transaction enters the network at its creator's node and is passed on seconds later, so the
creator is usually seen first (the first-seen heuristic of Koshy et al. and Biryukov et al.). That fails whenever the
creator's link was not monitored, so every origin gets a confidence:

```text
confidence = (0.6 + 0.35 × (1 − e^(−lead / 2 s))) × (1 − 0.9 × relay_ratio)
```

- `lead` is how far the first sighting is ahead of the next IP. A clear lead points at the creator. In a near tie, two
  relays were heard.
- `relay_ratio` is the share of an IP's sightings in which it passed on what somebody else had announced before. An IP
  that mostly relays is a relay node and not a wallet.
- The origin is *attributed* to the spending wallets from a confidence of 0.5. Below that it is shown but not used.

**A second look once the spender is known.** A slow link can log the creator a moment after somebody else's relay.
Timing cannot tell, but the money can. When the first IP has no other tie to the spender, and a later sighting came from
an IP the same operator is known to broadcast from, that sighting is the origin (`revise_origins`). In ten captures this
changed 315 of 100,000 transactions, all of them rightly.

Together this attributes 91.0% of transactions, 99.5% of them to the right IP. The plain first-seen rule, for
comparison, is right in 93.6% of cases and cannot say which ones.

**What is attributed to whom.** Only the addresses that *spend* in a transaction get its IP. Receiving money says
nothing about where the receiver is. A CoinJoin is broadcast by a coordinator, so it is attributed to nobody.

**GeoIP.** Country and network (ASN) come from the DB-IP Lite databases that ship with the project and are read from
disk. MaxMind GeoLite2 files are used instead when they are present.

## 2. Who belongs together

*Code: `backend/ml/entities.py`*

An *address* is what a transaction names. An *entity* is the set of addresses one party owns. An *actor* is the set of
entities one party operates. Most addresses are used once or twice, which is too little to judge behaviour, so behaviour
is measured per actor.

### Entities

Addresses are merged on four kinds of evidence. Each address records the rule and the transaction that attached it.

| Rule | Why it holds | When it declines |
|---|---|---|
| Common-input ownership | One wallet signs all inputs of a transaction | CoinJoins are detected first and left out |
| Change: the only new output | The other outputs existed before, so they are payees | The candidate must be used once, and no input address may be reused as an output |
| Change: the only output of the spender's address type | Wallets return change in the type they spend from | Two outputs qualify, or addresses spent together agree on a type in less than 70% of cases |
| Change by elimination | The other new outputs were later swept by a service, so they were payments to it | More than one new output remains |
| Continuity of a structure | The remainder of a peel is the spender's change, and money that fans out and comes together again never left its owner | The structure has a strength below 0.5 |

A wrong merge spoils every later conclusion about the entity, so each rule declines when the evidence is ambiguous.
Across ten captures no entity mixes two owners.

**When the assumption itself fails.** Some files break common-input ownership, for example test data that draws senders
at random from a small pool. Wrong links then fuse nearly all wallets into one "owner". Such a group gives itself away,
because its payments hardly ever leave it. Groups of 10 or more addresses that pay mostly themselves are taken apart
again, and the dashboard says so.

### Actors

Ownership rules cannot join wallets that never spend together. Two entities are joined when two of three independent
clues agree:

- they broadcast from the same IP,
- one pays the other directly,
- both pay into the same deposit address of a service, which means the same exchange account.

No clue is used alone. Services are left out, and so are IPs used by more than 50 entities and deposit addresses paid by
more than 20. Joining is repeated until nothing changes, so an operator who rotates through a pool of IPs is assembled
as the pool is discovered.

One kind of shared IP does not count: somebody uses it regularly, and the other side was heard there a single time
although it usually broadcasts from elsewhere. Anybody's node can pass on a stranger's transaction and be the first one
heard. Without this rule, one ransomware victim in the ten captures was joined to the operation it had paid.

### Graph embeddings: suggested pairs and communities

Entities are the nodes of a payment graph. DeepWalk embeddings are computed as an explicit matrix factorisation (random
walks, window co-occurrence counts, positive PMI, truncated SVD, 64 dimensions; Qiu et al. 2018). This needs no
deep-learning framework. It is used twice.

- **Suggested pairs.** Two entities on one IP whose vectors are nearly identical (similarity ≥ 0.95) deal with the same
  counterparties and are most likely parts of one wallet that never spent together. There are about 100 such pairs per
  capture, and 99.4% of them are right. They are shown as a suggestion and never merged automatically, because evidence
  flows through a merged group and the rare wrong one would put an innocent wallet on the list.
- **Communities.** A second embedding without services and CoinJoins is reduced with PCA and clustered with HDBSCAN. It
  shows which part of the money flow an entity sits in. Communities are context for the analyst and never change a score.

## 3. Anomaly detection

*Code: `backend/ml/anomaly.py`, `backend/ml/features.py`*

A seized capture has no labels, so the models are unsupervised. Three detectors with different views are combined:

| Detector | Finds | Why it is in the ensemble |
|---|---|---|
| Isolation Forest (300 trees) | Rows isolated by a few extreme values | Fast, robust baseline |
| Autoencoder (neural network with a bottleneck) | Rows it cannot reconstruct | Catches unusual *combinations* of ordinary values |
| ECOD | Rows in the tails of the distribution, feature by feature | No parameters, and the share of every feature can be read off |

Each raw score is standardised with the median and interquartile range, and rows are ranked by the mean of the three.
Only the top 10% of the ranking gives a signal, rising from 0 at the 90th percentile to 1 at the top. *Agreement* is the
share of detectors that put a row into their own top 5%.

The ensemble is fitted twice:

- on **actors**, with 17 features: number of addresses, spends and receipts; value received and sent; largest transfer;
  share passed on; holding time; share forwarded quickly; counterparties; mean and peak fee rate; lifetime; spends per
  day; share of single-use addresses; widest co-spend and widest payout;
- on **transactions**, with 10 features: inputs, outputs, value, fee rate, share of the largest output, equal outputs,
  new outputs, round outputs, age of the spent money, and earlier transactions of the inputs.

Network features are left out on purpose. They have a signal of their own, and a fact should not count twice.

**One number off the scale.** The ensemble judges all features together, so a transfer thousands of times the usual size
but ordinary otherwise is diluted. A separate test looks at one magnitude at a time (largest transfer, value, fee) and
asks how many times the usual size it is, and whether it is alone up there. Both must hold, so the ordinary crowd of
large exchange transfers does not trigger it.

## 4. Laundering structures

*Code: `backend/ml/patterns.py`*

Each detector walks the time-ordered flow graph. It returns the transactions, the role of every wallet, a strength
between 0 and 1, and a sentence an analyst can check against the raw rows.

| Structure | Rule | What keeps it precise |
|---|---|---|
| **Peeling chain** | At least 3 steps with 1 or 2 inputs and 2 outputs, the smaller at most 30%, the rest going to a new address that is peeled again within 72 h | Strength grows with length (0.46 for 3 steps, 0.71 for 5, 0.94 for 10) and falls with slowness (full up to an hour per step, 0.3 at three days). Below 0.35 it is not reported: a person paying bills makes the same shape over weeks |
| **CoinJoin** | At least 5 inputs and outputs, with 3 or more exactly equal outputs that make up 30% of all outputs | No more change outputs than inputs, or it is a batch payout. Rounds of 3 or 4 people count only when each input equals the shared value plus one change output |
| **Layering** | A split into 3 or more new addresses whose money is forwarded (at least 80%, up to 3 hops, within 96 h) and meets again on one address with at least half of the value | A branch counts only while its *own* money makes up the spend, so an exchange sweeping deposits never qualifies |
| **Rapid pass-through** | A wallet forwards at least 90% of a receipt within 30 minutes in one output and leaves only dust | The receipt itself must pay for the onward transaction. Five or more such wallets that feed one address for unrelated payers count half: that may be a payment processor |

The role decides how much a structure counts for a wallet. A wallet that moves the money counts fully (chain step 1.0,
layering 0.9 to 1.0, mule 0.8). Somebody who received a peel counts 0.35 and a CoinJoin participant 0.2 to 0.35, because
being paid and wanting privacy are not crimes.

## 5. Risk propagation

*Code: `backend/ml/propagation.py`*

| Propagation | Starts from | Rule |
|---|---|---|
| **Seed taint** | Known illicit wallets, and the addresses of the same owner at 0.9 | Transactions are replayed in time order. Each one carries the value-weighted taint of its inputs. A wallet's taint is tainted value received ÷ all value received |
| **Proceeds of structures** | Wallets inside detected structures | The same replay. It finds cash-out points and recipients with **no seed at all** |
| **Upstream exposure** | The same wallets | Backwards in time, at most 2 hops: who sent at least 60% of their money into a structure |
| **Shared IPs** | Wallets that already have evidence | A wallet takes on the share of flagged traffic on the IPs it uses. Its own operator's traffic is left out, so an operator's wallets do not confirm each other through their own IP |

The value-weighted ("haircut") rule was chosen for a reason. Marking every coin that dirty money ever touched turns the
whole capture red as soon as an exchange is involved. PageRank-style scores ignore time and amounts. The haircut
respects both. It keeps a busy exchange low, while a wallet that only ever moved the seed's money stays near 1.

Three refinements stop taint from spreading too far:

- Inside one entity it does not fade, because moving money between your own addresses does not clean it. Between
  entities it keeps 90% per hop.
- **Services** pool everybody's money. An entity counts as one from 64 distinct counterparties, with a gradual
  transition from 20 to 200. What a service pays out is discounted accordingly, and tainted money arriving there is
  reported as a **cash-out point**: the address to take to the exchange. An operator whose own wallets sit inside
  laundering structures is never treated as a service, however many people pay it.
- Once a wallet outside the operation spends dirty money, only 60% remains per change of hands. The same holds for what
  a peeling chain pays to an outsider. An unwitting seller is a lead; the shops that seller pays are not.

## 6. Risk, level and confidence

*Code: `backend/ml/scoring.py`*

Every wallet gets four signals between 0 and 1:

| Signal | Value | Weight |
|---|---|---|
| anomaly | Rank of its actor in the ensemble, or a value off the scale | 0.25 alone (0.55 for a value off the scale), up to 0.60 with support |
| structure | Strongest structure × role; or inherited; or a cash-out point | 0.70 |
| taint | Strongest of seed taint, 0.9 × upstream exposure and 0.7 × proceeds; or inherited | 0.90 |
| network | Non-standard ports and rotation across networks; IPs shared with flagged wallets | 0.25 |

```text
risk      = 100 × (1 − Π (1 − weight × signal))
w_anomaly = 0.25 + 0.35 × (strongest other signal)
CRITICAL ≥ 80,  HIGH ≥ 60,  MEDIUM ≥ 35,  otherwise LOW
```

- **Noisy-OR.** One strong signal raises the risk. Agreeing signals push it towards 100 and never beyond. A seed is 100
  by definition.
- **Gate.** An odd wallet with nothing else against it stays a low-priority lead. The same oddness on a wallet tied to a
  structure counts in full.
- **What everybody does marks nobody.** A non-standard port and rotation across networks are evidence only as far as they
  are the exception. They count in full while up to a quarter of the capture shows them, and not at all from a half on. In
  a testnet capture every node listens on port 18333, and that says nothing about any of them.
- **Inheritance.** A wallet takes on evidence from wallets of the same owner (× 0.8) or operator (× 0.6), scaled by the
  share of the group that is implicated and in full from a quarter. A few tainted deposits therefore never condemn the
  thousands of addresses of an exchange.

An actor is ranked by its riskiest wallet and by how widespread the evidence is, an IP by the risk-weighted traffic that
came from it. Transactions use the same four signals with their own weights (0.55, 0.75, 0.85, 0.35).

**Confidence answers a different question**: how likely is it that this lead is right? It is a logistic model on the same
four signals. Its weights cannot be negative, so more evidence never lowers it. `scripts/calibrate_confidence.py` fits
it on captures of two unrelated generators and tests it on others. Section 9 has the result. Only a known seed has 100%.

This is the one place where labels are used, and it does not influence what is flagged or how leads are ranked.

## 7. Explanations

Every lead answers "why was this flagged?" at three levels, and each one points at data the analyst can open.

1. **Points per signal.** With four signals the exact Shapley value of each is computed over all 16 combinations, so the
   points add up to the score with nothing left over. The gain from the gate is split between the anomaly signal and
   whatever supports it.
2. **Reasons tied to evidence.** Each signal becomes a sentence with the points behind it and a link: the structure and
   its graph, the path back to the seed, the IP and the other wallets on it, the transaction that ties an address to its
   entity or an entity to its actor.
3. **Features of the anomaly models.** Every feature is credited with the average of two changes: the drop when it is
   reset to the median, and the rise when only this feature is set on an otherwise median row. That is the
   first-and-last-position approximation of a Shapley value. Unlike a one-sided reset, it still credits features that
   are correlated. The dashboard shows each value and how rare it is.

The same content is available as an evidence sheet per lead (Markdown) and as a printable case report, which names the
source file with its SHA-256, the software version, the GeoIP edition and the settings.

## 8. Live monitoring

*Code: `backend/monitoring/`*

The monitor watches a folder for capture files that appear or grow, or plays a stored capture back in time order. With
every arrival the whole capture is analysed again, because one new transaction can complete a chain that began days ago.
The anomaly models stay as fitted, so new behaviour is judged against what was normal before it arrived. They are fitted
again once the capture has grown by half.

Leads are compared by address with those already known. Only the difference raises an alert: a new operation, further
wallets of a known one, a rise to a higher level, a cash-out, a watched wallet that appears, or a single transaction.

## 9. Evaluation

**Method.** One data set says little, because detectors can be tuned to it by accident. `scripts/benchmark.py` generates
a new economy per random seed, runs the unchanged pipeline and reports the mean and the **worst** capture. Labels are
only read to score the result. Seed wallets are left out of every figure, because they are given and not found.

A wallet counts as a true lead when it belongs to an illicit operator, or is the exchange deposit address through which
one cashes out. (*Strict* figures count the first kind only.) A transaction is *reached* when it, or a wallet that takes
part in it, is a finding at HIGH or above, so an analyst who works through the list gets to it.

### Ten captures of 10,000 transactions, about 20,000 addresses each

| Metric | Mean | Worst capture |
|---|---|---|
| Average precision of the ranking | 0.973 | 0.963 |
| The same, strict | 0.972 | 0.960 |
| ROC-AUC, strict | 0.997 | 0.996 |
| Precision of the top 100 / top 400 leads | 1.000 / 0.997 | 1.000 / 0.978 |
| HIGH or above: precision / recall | 0.997 / 0.875 | 0.985 / 0.856 |
| MEDIUM or above: precision / recall | 0.927 / 0.947 | 0.891 / 0.931 |
| Actors at HIGH or above: precision | 0.991 | 0.958 |
| Illicit transactions reached (3,106 of 3,110) | 0.999 | 0.993 |
| Ordinary transactions reached (125 of 96,530) | 0.0013 | 0.0018 |
| Entities: pair precision / recall | 1.000 / 0.643 | 1.000 / 0.592 |
| Actors: pair precision / recall | 1.000 / 0.660 | 0.9999 / 0.607 |
| Suggested pairs: precision | 0.994 | 0.988 |
| Origin IP: attributed share / precision | 0.910 / 0.995 | 0.899 / 0.994 |

**Fusion beats every single signal.** Average precision of each signal alone: anomaly 0.86, structure 0.91, taint 0.90,
network 0.79. Fused: 0.97.

**Structure detectors** (transactions, all ten captures):

| Detector | Precision | Recall | Planted transactions |
|---|---|---|---|
| Peeling chain | 0.86 | 1.00 | 719 |
| Layering | 1.00 | 1.00 | 258 |
| Rapid pass-through | 0.98 | 1.00 | 540 |
| CoinJoin | 1.00 | 1.00 | 340 |

Peeling-chain precision is measured against the chains the simulator labels as such. Of the 117 other steps
that were detected, half (58) are the darknet vendor's own payout chains, which are illicit but not labelled as chains.
The rest are ordinary users who paid several bills in quick succession. Their chains are weak (strength 0.35 to 0.49,
against 0.91 to 0.99 for the ransomware chains of the demo capture), and only one of the 15 has a wallet at HIGH.

**Who is found** (share of addresses, by true role):

| True role | Addresses per capture | MEDIUM or above | HIGH or above |
|---|---|---|---|
| Ransom collection addresses (most of them never reported) | 66 | 100% | 100% |
| Peeling-chain wallets | 76 | 100% | 99% |
| Layering: source, legs and sink | 26 | 100% | 100% |
| Mule wallets | 54 | 100% | 99% |
| Mules: change addresses | 54 | 100% | 88% |
| Darknet vendor: receiving addresses | 29 | 97% | 93% |
| Darknet vendor: change addresses | 67 | 96% | 95% |
| Ransomware operator: change addresses | 44 | 81% | 78% |
| Ransomware operator: inputs of a CoinJoin | 8 | 100% | 66% |
| Ransomware operator: outputs of a CoinJoin | 6 | 0% | 0% |
| Exchange deposit addresses used to cash out | 45 | 84% | 38% |
| **Ransomware victims (innocent, must not be flagged)** | 111 | **0.2%** | **0%** |

Two rows matter most. The second ransomware group is never reported, so it has no seed. All of its collection addresses
are still found, because the structures its money is laundered through expose them. And the victims, who paid those very
addresses, are not flagged.

### What each part contributes

The same ten captures with one part taken out at a time (`scripts/ablation.py`):

| Variant | Average precision | HIGH+ precision | HIGH+ recall (worst) | MEDIUM+ precision | Most visible effect at HIGH or above |
|---|---|---|---|---|---|
| **Full system** | **0.973** | **0.997** | **0.875 (0.856)** | **0.927** | |
| No change-address rules | 0.912 | 0.998 | 0.630 (0.512) | 0.931 | Vendor change addresses: 95% → 21% |
| No change by elimination | 0.973 | 0.997 | 0.866 (0.846) | 0.930 | Mule change addresses: 88% → 81% |
| CoinJoins treated as ordinary co-spending | 0.963 | 0.996 | 0.877 (0.856) | 0.716 | MEDIUM fills with innocent CoinJoin users |
| No actor linking | 0.921 | 0.996 | 0.665 (0.621) | 0.922 | Vendor change addresses: 95% → 15% |
| No deposit-address clue for actors | 0.962 | 0.997 | 0.828 (0.654) | 0.928 | Vendor receiving addresses: 93% → 70% |
| **No anomaly signal (no machine learning)** | 0.979 | 0.998 | **0.712 (0.584)** | 0.958 | Vendor change addresses: 95% → 40% |
| No structure signal | 0.970 | 1.000 | 0.765 (0.714) | 0.954 | Mule wallets: 99% → 63% |
| No taint signal | 0.923 | 0.999 | 0.721 (0.692) | 0.966 | Operators' CoinJoin inputs: 66% → 24% |
| No network signal | 0.974 | 0.997 | 0.834 (0.680) | 0.941 | Vendor change addresses: 95% → 71% |
| Anomaly counted in full on its own (no gate) | 0.955 | 0.992 | 0.889 (0.875) | 0.519 | Half of the MEDIUM leads become false alarms |
| No proceeds of structures | 0.912 | 0.998 | 0.803 (0.759) | 0.937 | Mule change addresses: 88% → 61% |
| No upstream exposure | 0.961 | 0.998 | 0.867 (0.840) | 0.926 | Operators' CoinJoin inputs: 66% → 59% |
| No fading when dirty money is spent | 0.971 | 0.964 | 0.885 (0.874) | 0.870 | More innocent recipients at HIGH |
| No inheritance within entity or actor | 0.974 | 0.999 | 0.860 (0.781) | 0.931 | Mule wallets: 99% → 92% |

What to read from it:

- **Knowing who belongs together matters most.** Without the change-address rules or without actor linking, a fifth to a
  quarter of the true leads drop out of the HIGH level.
- **The models pay off where nothing else helps.** Without them, HIGH recall falls from 88% to 71%, and to 58% in the
  worst capture. The darknet vendor has neither a seed nor a laundering structure and is found by behaviour.
- **They have a price.** People with unusual habits are outliers too, so the models add false alarms at MEDIUM, and the
  average precision is slightly higher without them (0.979 against 0.973).
- **The gate keeps MEDIUM usable.** If an anomaly counted in full on its own, about half of the leads at that level would
  be wrong.

### A second, independent generator

The detectors were developed against the simulator above, so a good result there proves little. `scripts/stress_test.py`
shares no code with it. It hides structures of several sizes in plain random traffic that breaks our assumptions:
addresses used only once, senders drawn at random from a pool (common-input ownership fails), and people whose address
types are random (the change rule misleads). Next to them it plants honest business that looks like laundering.

Nine captures, three of each kind:

| Planted | Found | MEDIUM or above | HIGH or above |
|---|---|---|---|
| Peeling chains of 4 to 12 steps (72) | 100% | 100% | 100% |
| Peeling chains of 3 steps (18) | 100% | 100% | 0% |
| Layering with 3 to 10 branches (72) | 100% | 100% | 100% |
| CoinJoins of 3 to 10 people (90) | 100% | 100% | 0%, as intended |
| Pass-through wallets (36) | 100% | 100% | 100% |
| A lone transfer of 1,000 to 3,000 times the usual amount (18) | | 94% | 0%, as intended |
| A lone transfer of 300 times the usual amount (9) | | 0% | 0% |

| Honest look-alike | Planted | Wrongly HIGH or above | Wrongly MEDIUM or above |
|---|---|---|---|
| Payroll in equal amounts | 18 | 0 | 5 |
| Exchange paying out a batch | 18 | 0 | 0 |
| Merchant sweeping 40 receipts | 18 | 0 | 0 |
| Payment processor forwarding invoices within minutes | 18 | 0 | 18 |
| Four purchases in a day, each from the change of the last | 18 | 0 | 5 |

Of 54,673 uninvolved wallets and 26,988 uninvolved transactions, none reached HIGH. 24 wallets and 52 transactions
reached MEDIUM. A payment processor cannot be told apart from a collection point for mules by its transactions alone. It
is therefore reported at MEDIUM, with exactly that explanation.

### Is the confidence right?

Leads of captures the model has never seen, from both generators:

| Leads | Generator | CRITICAL said / right | HIGH said / right | MEDIUM said / right |
|---|---|---|---|---|
| Wallets | main | 99% / 100% (626) | 95% / 98% (257) | 62% / 53% (175) |
| Wallets | second | 99% / 100% (215) | 92% / 100% (151) | 34% / 17% (105) |
| Actors | main | 99% / 100% (35) | 98% / 99% (138) | 56% / 51% (87) |
| Actors | second | 99% / 100% (23) | 89% / 100% (37) | 32% / 7% (85) |
| Transactions | main | 99% / 99% (320) | 96% / 96% (122) | 31% / 31% (121) |
| Transactions | second | 99% / 100% (314) | 96% / 100% (42) | 15% / 14% (111) |

The number of leads is in brackets. At HIGH and CRITICAL the figure can be taken at its word, and if anything it is too
modest. At MEDIUM it is too confident, most of all on the second generator. The order is still right: a lead that says
30% is much less likely to be right than one that says 90%. `scripts/calibrate_confidence.py --check` repeats the test,
and without `--check` it fits new constants when labelled cases exist.

### Live monitoring

Three captures were replayed, with the first quarter as history and the rest in ten parts
(`scripts/monitor.py --replay ... --truth ...`):

| Capture | Alerts about wallets | Of which right | Laundering structures completed | Alerted | By the part that completed them |
|---|---|---|---|---|---|
| Demo, 10,000 transactions | 77 | 77 | 47 | 47 | 47 |
| Seed 77, 6,000 transactions | 85 | 83 | 53 | 53 | 52 |
| Seed 12, 3,000 transactions | 73 | 73 | 45 | 45 | 44 |

### Where it is wrong

- **False alarms at HIGH** are rare: 13 of 4,182 wallets in ten captures. Twelve of them belong to five ordinary users
  who once passed on nearly everything they had just received within minutes, which is what a mule does. One such event
  counts both as a structure and as money coming out of one. Counting it once would avoid 5 of the 13 false alarms and
  lose 161 true leads, so it stays.
- **False alarms at MEDIUM** (347 in ten captures). More than half belong to somebody who really was paid by an operator
  without knowing it. That is a sensible place to look, but the owner is not the criminal. Most of the others resemble a
  structure by chance. The confidence reflects this: these leads say 33% on average.
- **Missed.** The outputs an operator takes out of a CoinJoin, because the mix works as intended. Leftover change
  addresses that no rule ties to their owner.
- **By design.** Exchange deposit addresses used to cash out are mostly MEDIUM. They belong to the exchange, so they are
  reported as cash-out points and not as criminal wallets.

### The same result every time

A finding that somebody else cannot repeat is worth little, so nothing accidental may decide: random numbers have a fixed
seed, ties are broken by fixed rules, sums do not depend on their order, and the linear algebra runs on one thread (which
takes no longer). Each of the ten captures was analysed twice, once on the server processor used for this document and once
with the instruction set of an ordinary laptop, with different hash seeds. All 1,930 tables, columns, evidence sheets and
graphs that were compared are identical. For the demo capture this also holds for two processors from before 2013.
`tests/test_pipeline.py` repeats the check on a small capture. Processors other than x86-64 were not tested.

### Offline operation and run time

- One Python process serves the API and the dashboard. There is no CDN, no blockchain API and no remote GeoIP lookup.
  Neo4j is optional. To check this, every network call of all processes was recorded with `strace` during the documented
  start, the analysis of two files, a case report and a visit to the dashboard. Not one went to another machine, not
  even a name lookup. The only ones stayed on the machine itself: `run.sh` asks whether its port is free, and the platform
  looks for the optional Neo4j at port 7687.
- `scripts/make_offline_bundle.sh` packs the source, every dependency as a wheel, the built dashboard and the GeoIP
  databases into one archive (95 MB) for a machine without internet, which then needs only Python. The installation from
  this archive was recorded in the same way, with the same result.
- **Run time**, measured on a small cloud machine (two virtual CPUs of an Intel Xeon Platinum 8259CL at 2.5 GHz, 2 GB of
  memory), seed 42: the analysis of 10,000 transactions (20,341 rows) takes 15 s, and 24 s pass from the uploaded file to
  the finished dashboard. 50,000 transactions (102,264 rows) take 63 s and up to 1.5 GB of memory. A change of the seeds
  takes 0.6 s, because no model is fitted again.

## 10. Limitations

- **Synthetic evaluation.** The figures measure the method against simulations whose laundering patterns are known. They
  show that it works as designed across many random economies, not how it performs on seized data.
- **MEDIUM is over-confident on unfamiliar data**, as the confidence table shows. HIGH and CRITICAL hold up.
- **Money is followed by address**, because the rows carry addresses and not the outputs being spent. The haircut rule
  keeps this conservative.
- **Heuristics can be evaded.** PayJoin defeats common-input ownership. A patient launderer can peel slowly or vary the
  shape of a layering structure.
- **The origin is the last hop the sensors can see.** Behind Tor or a VPN it is the exit node, and inference is only as
  good as the coverage of the sensors.
- **Linking by deposit address assumes one customer per address.** A criminal who hands his deposit address to payers
  would have them joined to him. Every link shows its clues, so an analyst can reject it.
- **A score is a lead, not proof** of identity, ownership or crime.

## References

- Meiklejohn et al., *A Fistful of Bitcoins*, IMC 2013 (common-input ownership, change addresses).
- Koshy, Koshy, McDaniel, *An Analysis of Anonymity in Bitcoin Using P2P Network Traffic*, FC 2014; Biryukov,
  Khovratovich, Pustogarov, *Deanonymisation of Clients in Bitcoin P2P Network*, CCS 2014 (first-seen origin).
- Möser, Böhme, Breuker, *Towards Risk Scoring of Bitcoin Transactions*, FC Workshops 2014 (poison and haircut taint).
- Victor, *Address Clustering Heuristics for Ethereum*, FC 2020 (deposit-address reuse).
- Perozzi et al., *DeepWalk*, KDD 2014; Qiu et al., *Network Embedding as Matrix Factorization*, WSDM 2018.
- Campello, Moulavi, Sander, *Density-Based Clustering Based on Hierarchical Density Estimates*, PAKDD 2013 (HDBSCAN).
- Liu, Ting, Zhou, *Isolation Forest*, ICDM 2008; Li et al., *ECOD*, IEEE TKDE 2022.
- Shapley, *A Value for n-Person Games*, 1953; Lundberg and Lee, *A Unified Approach to Interpreting Model Predictions*,
  NeurIPS 2017.
