# Demonstration

A tour in eight minutes, what to say at each step, and answers to questions that are likely to come up. All figures are
from the bundled capture (`data/synthetic/`, seed 42) and stay the same on every machine.

## Before you start

- Run `bash run.sh --demo` once, well before the demonstration. The first run creates the Python environment, which needs
  the internet or the offline bundle. Later runs need neither.
- Open http://127.0.0.1:8000 in a window at least 1,400 pixels wide.
- **Then switch the network off.** Everything below works without it, and it makes the first point for you.

## The tour

### 1. From 20,341 rows to a short list (1 minute)

*Look at the top of the page.*

> This is a capture of two months of Bitcoin traffic: 20,341 sightings of 10,000 transactions between 20,342 wallets.
> Nobody can read that. The line of figures shows how it shrinks: wallets become owners, owners become operations, and
> 51 operations are left that deserve attention. We gave it 14 reported ransom addresses. **49 of the 51 operations
> contain none of them.** Nobody had reported those.

### 2. An operation nobody reported (1 minute)

*Click "49 of them" in the headline. The list shows the actors without a known seed. Open the first one, A6503.*

> This is one operation with 122 wallets that took in 32 BTC. Not one of its addresses had been reported. The platform
> joined the wallets because two independent clues agree each time: the same broadcast IP, a direct payment, or deposits
> into the same service account. All three anomaly models put its behaviour in the top 0.1% of the capture. The data is
> synthetic, so we can check: all 122 wallets belong to a second ransomware gang.

### 3. Why was it flagged? (1½ minutes)

*Click "Open its riskiest wallet".*

> 94.7 is not a black box. The bar adds up exactly: 40.6 points from the structure, 25.6 from tainted money, 18.5 from
> the anomaly models and 10.0 from the network. Each line below it says what was seen.

*In the first line, click "Open the structure".*

> 8 BTC are split across seven fresh addresses. Six of the branches meet again at one address, 39 hours after the start,
> with 97% of the value. That is layering. The platform finds the shape by itself, without any reported address.

### 4. Follow the money (1½ minutes)

*Go back to the wallet (the browser's back button). In "Link analysis", choose "Where it came from" and a depth of
8 hops.*

> On the left are the victims. They pay into collection wallets, which are emptied into one wallet that held 32 BTC. From
> there, 8 BTC leave for the split we just saw. The victims stay grey: paying a ransom does not make anyone a suspect. And
> the trace stops at the exchange, because an exchange mixes the money of all its customers.

*Now choose "Follow the money". Then click the yellow wallet at the end and look at its transactions.*

> 7.8 BTC arrive here in one payment, and seven smaller payments from the same operation end here too. This address is
> not part of the gang. It is most likely an account at an exchange, and that is where an investigator can ask for a name.

### 5. The network layer (1 minute)

*Type `138.199.20.125` into the search box and open the IP.*

> Here both layers meet. All 19 wallets that broadcast from this address belong to that operation, and 42% of its
> transactions used unusual ports. Country and network come from a GeoIP database on this machine. This one belongs to a
> hosting provider, so it is probably a VPN: we see where the server is, not the person.

*Search for `3c707aeb`, open the transaction and choose the "Network" tab under "Evidence".*

> Bitcoin nodes pass transactions on, so seeing an IP proves little. What counts is who was first. This IP was 6.7 seconds
> ahead of the next one, so it is the origin with 94% confidence. The other one only relayed.

### 6. Live monitoring (1½ minutes)

*Click **Monitor**, keep "Play back this capture" with 25% history, and press **Start monitoring**.*

> The first quarter is history: what is already known raises no alert. The rest arrives in ten parts, one every ten
> seconds, and each part is analysed together with everything before it.

*The first alerts appear after about 20 seconds. After about 40 seconds, the third part has arrived. Point to the alert at
the top of the list.*

> There it is again, our unreported gang: one alert for 113 wallets, not 113 alerts. It comes with the traffic that
> completes the structure, not after the case is over. The whole replay raises 77 alerts, and all 77 are right.

*Press **Stop monitoring** when you have seen enough.*

*To show the folder instead, choose "Watch a folder" and copy a capture file into the folder it names.*

### 7. Something to hand over (½ minute)

*Go back to the demo capture and click **Report**.*

> This is the case report. It has the findings, the evidence for each, the settings, and the SHA-256 of the source file,
> so somebody else can repeat the analysis and get the same result. The browser prints it to PDF.

## If there is time

- **Add or remove a seed** (*Seeds*). The scores change in about a second, because no model has to be fitted again.
- **Upload the same capture as XML** (`data/synthetic/transactions.xml`) and open *Data quality*: how each column was
  understood, and what was rejected.
- **Models and evaluation**, at the bottom: every model, what it contributes, and the comparison with the labels.
- `uv run python scripts/stress_test.py` in a terminal: a second generator, with honest business that looks like
  laundering.

## Questions that are likely to come up

**Is this machine learning, or rules?**
Both, and we measured the difference. Laundering structures are found by detectors that know their shape. Behaviour is
judged by an Isolation Forest, an autoencoder neural network and ECOD, and graph embeddings find wallets that belong
together. Without the models, the share of true leads found at HIGH or above falls from 88% to 71%. What is lost first is the
darknet vendor, who was never reported and uses no known structure, only behaviour gives them away.

**You wrote the data and the detectors. Does that prove anything?**
Not by itself. So we test on ten captures that are generated anew, and report the worst one too. We also wrote a second
generator that shares no code with the first, breaks our assumptions on purpose, and hides honest look-alikes such as
payrolls. All planted structures were found and no innocent wallet reached HIGH. What we cannot show is the performance
on real seized data, because none was provided.

**What does the confidence mean?**
It is the probability that the lead is right, tested on captures the model had not seen. Of the HIGH leads that
said 95%, 98% were right. MEDIUM leads are less reliable than they say, and we publish that too. Risk is a different
question: how strong is the evidence?

**Do you accuse innocent people?**
A lead is a reason to look, not an accusation. In ten captures, 1,108 victims paid ransom directly to the criminals, and
none of them reached HIGH. Exchanges and shops handle dirty money every day and are recognised as services. The most
common mistake is a MEDIUM lead for somebody who received dirty money without knowing it.

**What about Tor, VPNs and relays?**
Behind Tor or a VPN we see the exit node, not the person. An IP that mostly passes on what others announced is
recognised as a relay, and nothing is attributed to it. And an IP alone never ties two wallets together: a second,
independent clue is needed, such as a payment or a shared exchange account.

**What about CoinJoins?**
They are recognised, and their inputs are never merged into one owner, which is where naive clustering fails. The mix
itself does its job: we do not claim to know which output belongs to whom. In our tests, 0% of the outputs that
criminals took out of a CoinJoin were flagged, and we say so.

**Why no graph neural network, or a supervised model?**
A seized capture has no labels to train on, and a model trained on our synthetic labels would learn our generator. The
methods used here need no labels, run on an ordinary laptop without a GPU, and give the same result every time. And every
result comes with the reasons for it.

**How large a capture can it handle?**
10,000 transactions take 15 seconds to analyse and 50,000 take 63 seconds, on a small cloud machine with two virtual CPUs
and 2 GB of memory. The time grows no faster than the data. Memory is the limit: 50,000 transactions need about 1.5 GB, so
a larger capture needs a larger machine. Live monitoring keeps the latest 50,000 transactions in the analysis, so it can
run on for as long as traffic arrives.

**How do we know nothing leaves the machine?**
Run it without a network. There is no call to any outside service at run time: the GeoIP databases, the fonts and the
map are part of the project.

## If something goes wrong

| Problem | What to do |
|---|---|
| Port 8000 is taken | `run.sh` says so. `PORT=8010 bash run.sh` |
| The installation was interrupted | Start `run.sh` again. It completes what is missing |
| The page says a dataset must be analysed again | Press **Analyse**. It takes about half a minute |
| A replay is running and you want to go on | Press **Stop monitoring**. What it found stays |
| You want to start from nothing | `DATASET_STORE_DIR=/tmp/empty bash run.sh`. The page offers to analyse the example |
