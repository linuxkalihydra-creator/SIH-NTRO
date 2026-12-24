# Dashboard

The investigator's workspace for the Bitcoin Investigation Platform: ranked leads on the left, one lead in
depth on the right, and what the capture shows around them. It is a single-page React app that talks only to the
platform's own API, so it works on a machine with no internet access.

## Run it

**With the platform (no Node.js needed).** The backend serves the built dashboard from `/` when
`frontend/dist/index.html` exists (set `FRONTEND_DIST` to serve a build from somewhere else):

```bash
python -m uvicorn backend.api.main:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000
```

**Build it** (Node.js 20.19+ or 22.12+):

```bash
cd frontend
npm ci
npm run build        # writes frontend/dist
npm run lint         # oxlint, must stay clean
```

**Develop it.** Start the backend on port 8000, then:

```bash
cd frontend
npm run dev          # http://localhost:5173, /api is proxied to the backend
```

## Configuration

Both settings are optional (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_URL` | `/api` | Where the dashboard sends API requests. Set it only when the backend is on another origin. Read at build time. |
| `VITE_BACKEND_URL` | `http://127.0.0.1:8000` | Where `npm run dev` forwards `/api`. |

## What is on the page

| Area | What it shows |
|---|---|
| Top bar | Dataset picker, search over every wallet, transaction, IP, actor and structure (press `/`), Upload (`.csv .tsv .json .jsonl .ndjson .xml`, each optionally `.gz`), Seeds, Monitor, Report (case report, lead lists as CSV), and analyse again or delete under **⋯**. An analysis runs in the background and reports its stage. |
| Findings | One sentence that says what was found, the way from sightings to leads in figures, and wallets, transactions, actors and origin IPs by risk level. Each figure opens the list behind it. |
| Live panel | Only for a monitored capture: what has arrived, when the next analysis is due, and the alerts, newest first. |
| Leads | Six ranked lists: wallets, transactions, actors, origin IPs, structures, communities. "One per actor" keeps one operation from filling the list. |
| Investigation | One lead: why it was flagged (score split by signal, reasons, detectors, feature attributions), a link-analysis graph, and evidence tabs. Every id is a link to that lead; **Back** retraces the path. |
| Origin and activity | Transactions per period next to the ones at HIGH or above (two small charts on one time axis, never two scales on one plot), and a world map and lists of where transactions came from. |
| Data quality | Rows read, kept, repaired and rejected, how the file's columns were understood, example problem rows, which GeoIP edition was used. |
| Models and evaluation | Every model by family, what each found, how entities and actors were linked, and what labelled transactions led to, when the dataset carries labels. |

Before the first analysis the page offers three ways to begin: analyse the bundled example, upload a file, or
monitor a folder.

### Link analysis

- **Wallet:** neighbourhood, *Follow the money* (downstream) or *Where it came from* (upstream), with a depth.
- **Transaction:** inputs, outputs and every IP that announced it; optionally the previous and next spends.
- **Actor, IP, structure, community:** the transactions that tie the group together.

Colour and size carry the risk level. A thick border marks a seed, a ring a service-like wallet, a dashed ring a
wallet where a trace was stopped (a service pools everybody's funds, so following it further says nothing). An IP
that behaves as a relay node is grey with a dashed outline. Dashed edges lead to a transaction's origin IP,
dotted edges to IPs that relayed it. Traces, transactions and structures use a flow layout: the largest flow runs along
the top, a long chain continues on the next row, and the wallets where a flow begins or ends carry the amount.
Any node opens that lead.

### Links

The address bar always holds a link to what is on screen. Nothing in it is sent to the server.

```
#dataset=<id>&tab=ips&type=wallet&id=<address>&graph=downstream&depth=2&evidence=network&open=activity,quality,models
```

`tab` is the lead list, `type` + `id` the lead, `graph` and `depth` its trace, `evidence` its evidence tab,
`open` the unfolded sections (`none` for all folded).

## Code map

```
src/
  api/client.js              one function per endpoint, plus download URLs
  lib/                       useApi (fetch + cancel), useMonitor (live updates), hash (deep links), format, hooks
  assets/world.json          land outlines of the map, built by scripts/build_world_map.py
  App.jsx                    state: dataset, selection + history, background analysis, sections
  components/
    TopBar.jsx, SeedsDrawer.jsx, AnalysisProgress.jsx, Footer.jsx
    UploadDrawer.jsx         drop or choose a file; on a public address it asks for the owner key first
    Start.jsx                before the first analysis
    Findings.jsx             the headline, the figures, leads by risk level
    monitor/                 MonitorDrawer (start and stop), LivePanel (arrivals and alerts)
    LeadsPanel.jsx           the six ranked lists
    investigation/           WalletView, TransactionView, ActorView, IpView, GroupViews, shared parts
    graph/InvestigationGraph.jsx   Cytoscape graph and its two layouts
    ActivitySection.jsx      time and origin (charts/Timeline, WorldMap, RankedBars)
    DataQuality.jsx, ModelsSection.jsx
  index.css                  design tokens (light, and dark from the OS setting)
  App.css                    layout and components
```

## Conventions

- Plain CSS with tokens in `src/index.css`; every colour is a token, so light and dark stay in step.
  Risk colours always come with the level in words. The four signal colours and the two chart colours were
  checked for colour-vision deficiencies and contrast in both themes.
- The page wears the colours of the Indian flag, each with one job: green for what can be pressed or is switched
  on, saffron for the item that is open, navy blue for links and headings. The bright saffron is never a text
  colour, because it is too light to read. The flag itself and the wheel are not used.
- Every chart has its figures next to it or a table view; a tooltip adds detail and never holds the only copy.
- Tables are sortable, rows and ids are reachable by keyboard, dialogs and menus close on Escape, and the
  timeline can be read with the arrow keys.
- Cytoscape and the map outlines are loaded on demand as chunks of their own, so the first paint does not wait.
- No external requests: the fonts (Source Sans 3 and Source Code Pro, SIL Open Font License 1.1) and the map
  outlines (Natural Earth, public domain) are part of the build. There is no CDN, analytics or tile server.
  The licences of the bundled software and fonts are in `dist/assets/` and linked from the foot of the page.
