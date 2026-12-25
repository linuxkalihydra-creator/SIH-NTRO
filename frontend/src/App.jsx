import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  addExample,
  apiErrorMessage,
  deleteDataset,
  getActorAlerts,
  getClusters,
  getHealth,
  getIpAlerts,
  getMonitors,
  getOverview,
  getPatterns,
  getProgress,
  getTransactionAlerts,
  getWalletAlerts,
  isNotAnalysed,
  listDatasets,
  startAnalysis,
  startMonitor,
  stopMonitor,
  unlock,
  updateSeeds,
  uploadDataset,
} from './api/client.js';
import useApi from './lib/useApi.js';
import useMonitor, { isRunning } from './lib/useMonitor.js';
import { asArray, fmtBytes, fmtSeconds, plural, setStandardPorts } from './lib/format.js';
import { DEFAULT_SECTIONS, SECTIONS, readHash, writeHash } from './lib/hash.js';
import TopBar from './components/TopBar.jsx';
import SeedsDrawer from './components/SeedsDrawer.jsx';
import Start from './components/Start.jsx';
import UploadDrawer from './components/UploadDrawer.jsx';
import Findings from './components/Findings.jsx';
import Footer from './components/Footer.jsx';
import Icon from './components/Icon.jsx';
import LivePanel from './components/monitor/LivePanel.jsx';
import MonitorDrawer from './components/monitor/MonitorDrawer.jsx';
import ActivitySection from './components/ActivitySection.jsx';
import DataQuality from './components/DataQuality.jsx';
import LeadsPanel from './components/LeadsPanel.jsx';
import InvestigationPanel from './components/investigation/InvestigationPanel.jsx';
import ModelsSection from './components/ModelsSection.jsx';
import AnalysisProgress from './components/AnalysisProgress.jsx';
import ErrorBoundary from './components/ErrorBoundary.jsx';
import { ConfirmDialog, StatusBox } from './components/common.jsx';
import './App.css';

const DATASET_KEY = 'bip.datasetId';
const SECTIONS_KEY = 'bip.sections';
const HISTORY_LIMIT = 20;
const POLL_MS = 700;
const DEFAULT_QUERY = {
  wallets: { level: '', limit: 500 },
  transactions: { level: '', limit: 500 },
  actors: { level: '', limit: 300 },
  ips: { level: '', limit: 300, relays: false },
};
// These lead types keep their ids in a new analysis; communities are numbered afresh.
const STABLE_TYPES = ['wallet', 'transaction', 'ip', 'actor', 'pattern'];

function readStored(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null; // storage can be unavailable (private mode); the choice then lives in memory only
  }
}

function store(key, value) {
  try {
    if (value === null || value === undefined) localStorage.removeItem(key);
    else localStorage.setItem(key, value);
  } catch {
    // see readStored
  }
}

function readStoredSections() {
  const text = readStored(SECTIONS_KEY);
  if (text === null) return null;
  return text.split(',').filter((name) => SECTIONS.includes(name));
}

/** Saved choice if still present, else the latest completed analysis, else the newest upload. */
function pickDataset(datasets, chosenId) {
  if (!datasets?.length) return null;
  if (chosenId && datasets.some((d) => d.dataset_id === chosenId)) return chosenId;
  const ts = (d) => String(d.updated_at || d.created_at || '');
  const completed = datasets
    .filter((d) => d.analysis_status === 'completed')
    .sort((a, b) => ts(b).localeCompare(ts(a)));
  return (completed[0] || datasets[0]).dataset_id;
}

const sameSelection = (a, b) => Boolean(a && b && a.type === b.type && String(a.id) === String(b.id));

/** The navigation state as it applies to `datasetId` (a link without a dataset applies to whichever is shown). */
function scopeNav(state, datasetId) {
  if (state.datasetId === datasetId) return state;
  if (state.datasetId === null && state.current) return { ...state, datasetId };
  return { datasetId, current: null, history: [] };
}

function selectionFromHash(parsed) {
  if (!parsed.selection) return null;
  const view = {};
  if (parsed.graph) view.graph = parsed.graph;
  if (parsed.depth) view.depth = parsed.depth;
  if (parsed.evidence) view.evidence = parsed.evidence;
  return { ...parsed.selection, view };
}

/** The ownership heuristics can glue unrelated people together; say so when a group had to be taken apart. */
function CollapsedNotice({ groups }) {
  const wallets = groups.reduce((sum, group) => sum + (Number(group.addresses) || 0), 0);
  return (
    <p className="note" role="note">
      {plural(groups.length, 'group')} of wallets ({plural(wallets, 'wallet')}) looked like one owner but mostly paid {groups.length === 1 ? 'itself' : 'themselves'}, which is what
      wrongly merged owners look like. {groups.length === 1 ? 'It was' : 'They were'} split up again and {groups.length === 1 ? 'is' : 'are'} linked only on repeated evidence.
    </p>
  );
}

export default function App() {
  const [initial] = useState(readHash);

  // ── Datasets ──────────────────────────────────────────────────────────
  const [datasets, setDatasets] = useState(null);
  const [datasetsError, setDatasetsError] = useState(null);
  const [chosenId, setChosenId] = useState(() => initial.dataset || readStored(DATASET_KEY));
  const datasetId = pickDataset(datasets, chosenId);
  const dataset = datasets?.find((d) => d.dataset_id === datasetId) || null;

  const refreshDatasets = useCallback(async () => {
    try {
      const list = asArray(await listDatasets());
      setDatasets(list);
      setDatasetsError(null);
      return list;
    } catch (error) {
      setDatasetsError(apiErrorMessage(error, 'Loading datasets'));
      setDatasets((current) => current || []);
      return null;
    }
  }, []);

  useEffect(() => {
    let alive = true;
    listDatasets()
      .then((list) => {
        if (!alive) return;
        setDatasets(asArray(list));
        setDatasetsError(null);
      })
      .catch((error) => {
        if (!alive) return;
        setDatasetsError(apiErrorMessage(error, 'Loading datasets'));
        setDatasets((current) => current || []);
      });
    return () => {
      alive = false;
    };
  }, []);

  // ── Health (polled) ───────────────────────────────────────────────────
  const [health, setHealth] = useState({ status: 'loading' });
  const healthCall = useRef(0);
  const checkHealth = useCallback(async () => {
    const call = ++healthCall.current;
    const next = await getHealth().then((data) => ({ status: 'success', data }), (error) => ({ status: 'error', error }));
    // A slow answer from before the unlocking must not lock the page again, and a missed one does not change what is known.
    if (call === healthCall.current) setHealth((known) => ({ data: known.data, ...next }));
    return next;
  }, []);
  useEffect(() => {
    checkHealth();
    const timer = setInterval(checkHealth, 30000);
    return () => clearInterval(timer);
  }, [checkHealth]);

  // On a public address everybody may look, and only a browser that has shown the owner key may change anything.
  const readOnly = Boolean(health.data?.read_only);
  /** Resolves to what went wrong, or ''. */
  const unlockService = async (key) => {
    try {
      await unlock(key);
    } catch (error) {
      return apiErrorMessage(error, 'Unlocking');
    }
    const { data, error } = await checkHealth();
    if (error) return apiErrorMessage(error, 'Unlocking');
    return data.read_only ? 'The key is right, but this browser did not remember it. Allow cookies for this page and try again.' : '';
  };

  // ── Overview + leads (refetched whenever `refresh` changes) ─────────
  const [refresh, setRefresh] = useState(0);
  // Counts the arrivals of a live capture. Kept apart from `refresh`: the lead that is being read is not replaced by them.
  const [arrival, setArrival] = useState(0);
  const scope = datasetId ? `${datasetId}|${refresh}|${arrival}` : null;

  // ── Live monitoring ───────────────────────────────────────────────────
  const [monitorCheck, setMonitorCheck] = useState(0);
  const [follow, setFollow] = useState(0);
  const monitors = useApi(`monitors|${monitorCheck}`, (signal) => getMonitors(signal), { keepWithin: 'monitors' });
  const isLive = Boolean(dataset?.live);
  const live = useMonitor(isLive ? datasetId : null, {
    onChange: (status, first) => { if (!first) setArrival((value) => value + 1); },
    onEnd: () => { refreshDatasets(); setMonitorCheck((value) => value + 1); },
  }, follow);
  // A capture that has just started to be monitored has nothing to show until its history has been analysed.
  const readingHistory = isLive && !live?.missing && (live?.status ? isRunning(live.status) && !live.status.ready : !live?.error);

  // Nothing to ask for before the first analysis has finished.
  const neverAnalysed = Boolean(dataset) && !isLive && !dataset.analyzed_at;
  // While a re-score or a new analysis reloads the page, the previous figures stay on screen.
  const overview = useApi(scope && !readingHistory && !neverAnalysed ? `overview|${scope}` : null, (signal) => getOverview(datasetId, signal), { keepWithin: `overview|${datasetId}` });
  const analysed = overview.status === 'success';
  // Port highlighting follows the backend's configured set of standard ports.
  useEffect(() => setStandardPorts(overview.data?.network?.standard_ports), [overview.data]);
  const notAnalysed = neverAnalysed || (overview.status === 'error' && isNotAnalysed(overview.error));
  const elsewhere = monitors.data?.active;
  const monitoring = isLive && isRunning(live?.status)
    ? { ...live.status, dataset_id: datasetId }
    : elsewhere && elsewhere.dataset_id !== datasetId ? elsewhere : null;
  const watchedElsewhere = Boolean(elsewhere && elsewhere.dataset_id !== datasetId);
  useEffect(() => {
    if (!watchedElsewhere) return undefined;
    const timer = setInterval(() => setMonitorCheck((value) => value + 1), 15000);
    return () => clearInterval(timer);
  }, [watchedElsewhere]);

  const [leadsTab, setLeadsTab] = useState(initial.tab || 'wallets');
  const [openedTabs, setOpenedTabs] = useState(() => new Set(['wallets', initial.tab || 'wallets']));
  const openTab = useCallback((tab) => {
    setLeadsTab(tab);
    setOpenedTabs((current) => (current.has(tab) ? current : new Set([...current, tab])));
  }, []);
  // Risk level and row limit of the ranked lists are applied by the server, so they are part of the request.
  const [leadQuery, setLeadQuery] = useState(DEFAULT_QUERY);
  const changeQuery = useCallback((tab, patch) => {
    setLeadQuery((current) => ({ ...current, [tab]: { ...current[tab], ...patch } }));
  }, []);
  // The filters that only narrow what is listed; kept here so other parts of the page can set them.
  const [leadFilters, setLeadFilters] = useState({});
  const changeFilter = useCallback((tab, patch) => {
    setLeadFilters((current) => ({ ...current, [tab]: { ...current[tab], ...patch } }));
  }, []);
  const leadKey = (tab, variant = '') => (analysed && openedTabs.has(tab) ? `${tab}|${scope}|${variant}` : null);
  const variant = (tab) => Object.values(leadQuery[tab]).join('|');
  const leadArgs = (tab) => ({ limit: leadQuery[tab].limit, level: leadQuery[tab].level || undefined });
  const leads = {
    wallets: useApi(leadKey('wallets', variant('wallets')), (signal) => getWalletAlerts(datasetId, leadArgs('wallets'), signal), { keepWithin: `wallets|${datasetId}` }),
    transactions: useApi(leadKey('transactions', variant('transactions')), (signal) => getTransactionAlerts(datasetId, leadArgs('transactions'), signal), { keepWithin: `transactions|${datasetId}` }),
    actors: useApi(leadKey('actors', variant('actors')), (signal) => getActorAlerts(datasetId, leadArgs('actors'), signal), { keepWithin: `actors|${datasetId}` }),
    ips: useApi(leadKey('ips', variant('ips')), (signal) => getIpAlerts(datasetId, { ...leadArgs('ips'), includeRelays: leadQuery.ips.relays }, signal), { keepWithin: `ips|${datasetId}` }),
    patterns: useApi(leadKey('patterns'), (signal) => getPatterns(datasetId, {}, signal), { keepWithin: `patterns|${datasetId}` }),
    communities: useApi(leadKey('communities'), (signal) => getClusters(datasetId, signal), { keepWithin: `communities|${datasetId}` }),
  };

  // ── Selection + history (scoped to the dataset) ─────────────────────
  const [nav, setNav] = useState(() => ({ datasetId: initial.dataset, current: selectionFromHash(initial), history: [] }));
  const navForDataset = scopeNav(nav, datasetId);
  const selection = navForDataset.current;

  // Nothing selected yet: open the strongest lead that is not already known to the investigator (a seed).
  const walletLeads = leadQuery.wallets.level ? null : leads.wallets.data;
  const topWalletId = useMemo(() => {
    const list = asArray(walletLeads);
    const top = list.find((alert) => !alert.is_seed) || list[0];
    return top ? String(top.wallet_id) : null;
  }, [walletLeads]);
  if (datasetId && topWalletId && !selection) {
    // Derived state, adjusted while rendering: React re-renders at once with the lead selected.
    setNav({ datasetId, current: { type: 'wallet', id: topWalletId }, history: navForDataset.history });
  }

  const select = useCallback((next) => {
    if (!next || next.id === undefined || next.id === null || next.id === '') return;
    const normalized = { type: next.type, id: String(next.id), ...(next.data ? { data: next.data } : {}) };
    setNav((state) => {
      const base = scopeNav(state, datasetId);
      const current = base.current;
      if (sameSelection(current, normalized)) {
        return normalized.data ? { ...base, current: { ...current, data: normalized.data } } : base;
      }
      const history = current ? [current, ...base.history].slice(0, HISTORY_LIMIT) : base.history;
      return { datasetId, current: normalized, history };
    });
    // Keep the investigation panel in view (it sits below the leads on narrow screens).
    requestAnimationFrame(() => {
      const head = document.getElementById('inv-title');
      if (!head) return;
      const bar = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h')) || 48;
      const { top } = head.getBoundingClientRect();
      if (top < bar || top > window.innerHeight - 120) {
        window.scrollTo({ top: window.scrollY + top - bar - 12, behavior: 'smooth' });
      }
    });
  }, [datasetId]);

  const back = useCallback((index = 0) => {
    setNav((state) => {
      if (state.datasetId !== datasetId || !state.history[index]) return state;
      return { datasetId, current: state.history[index], history: state.history.slice(index + 1) };
    });
  }, [datasetId]);

  /** Graph mode, depth and evidence tab of the current lead (kept with it, so Back restores them). */
  const changeView = useCallback((patch) => {
    setNav((state) => {
      const base = scopeNav(state, datasetId);
      if (!base.current) return state;
      return { ...base, current: { ...base.current, view: { ...base.current.view, ...patch } } };
    });
  }, [datasetId]);

  // ── Foldable sections ─────────────────────────────────────────────────
  const [openSections, setOpenSections] = useState(() => initial.open ?? readStoredSections() ?? DEFAULT_SECTIONS);
  const toggleSection = useCallback((name, isOpen) => {
    setOpenSections((current) => {
      const next = SECTIONS.filter((section) => (section === name ? isOpen : current.includes(section)));
      store(SECTIONS_KEY, next.join(','));
      return next;
    });
  }, []);

  // ── The link in the address bar mirrors the workspace ─────────────────
  useEffect(() => {
    if (!datasetId) return;
    writeHash({
      dataset: datasetId,
      tab: leadsTab,
      selection,
      graph: selection?.view?.graph,
      depth: selection?.view?.depth,
      evidence: selection?.view?.evidence,
      open: openSections,
    });
  }, [datasetId, leadsTab, selection, openSections]);

  useEffect(() => {
    const onHashChange = () => {
      const next = readHash();
      if (next.dataset) setChosenId(next.dataset);
      if (next.tab) openTab(next.tab);
      if (next.open) setOpenSections(next.open);
      const target = selectionFromHash(next);
      if (!target) return;
      setNav((state) => {
        const sameDataset = !next.dataset || next.dataset === state.datasetId;
        const history = sameDataset && state.current && !sameSelection(state.current, target)
          ? [state.current, ...state.history].slice(0, HISTORY_LIMIT)
          : sameDataset ? state.history : [];
        return { datasetId: next.dataset || state.datasetId, current: target, history };
      });
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, [openTab]);

  useEffect(() => {
    document.title = dataset?.filename ? `${dataset.filename} - Bitcoin Investigation Platform` : 'Bitcoin Investigation Platform';
  }, [dataset?.filename]);

  // ── Seeds ─────────────────────────────────────────────────────────────
  const [pendingSeeds, setPendingSeeds] = useState({});
  const seeds = useMemo(
    () => (analysed ? asArray(overview.data?.seeds) : asArray(pendingSeeds[datasetId])),
    [analysed, overview.data, pendingSeeds, datasetId],
  );
  const seedSet = useMemo(() => new Set(seeds), [seeds]);
  const [seedsOpen, setSeedsOpen] = useState(false);
  const [unknownSeeds, setUnknownSeeds] = useState([]);

  // ── Short blocking actions and the banner ─────────────────────────────
  const [busy, setBusy] = useState(null); // {kind: 'upload'|'seeds'|'delete', label}
  const [banner, setBanner] = useState(null); // {kind: 'error'|'info'|'success', text, action?}

  const chooseDataset = useCallback((id) => {
    setChosenId(id);
    setBanner(null);
    setUnknownSeeds([]);
    setLeadQuery(DEFAULT_QUERY);
    setLeadFilters({});
    store(DATASET_KEY, id);
  }, []);

  // ── Analysis: started in the background, followed by polling its progress ──
  const [job, setJob] = useState(null); // {datasetId, name, stage, fraction, elapsed}
  const jobId = job?.datasetId || null;
  const jobRef = useRef(null);
  const finishRef = useRef(null);
  useEffect(() => {
    jobRef.current = job;
    finishRef.current = (finishedId, progress) => {
      const name = jobRef.current?.name || finishedId;
      setJob(null);
      refreshDatasets();
      if (progress.status === 'completed') {
        const took = progress.elapsed_seconds > 0 ? ` in ${fmtSeconds(progress.elapsed_seconds)}` : '';
        if (finishedId === datasetId) {
          setRefresh((value) => value + 1);
          // What is numbered afresh cannot be reopened by its number.
          setNav((state) => (state.datasetId === finishedId && state.current && !STABLE_TYPES.includes(state.current.type)
            ? { datasetId: finishedId, current: null, history: [] }
            : { ...state, history: state.history.filter((item) => STABLE_TYPES.includes(item.type)) }));
          setBanner({ kind: 'success', text: `Analysis of ${name} completed${took}.` });
        } else {
          setBanner({ kind: 'success', text: `Analysis of ${name} completed${took}.`, action: { label: 'Open it', open: finishedId } });
        }
      } else if (progress.status === 'failed') {
        // The page of the dataset itself says why; the banner is for whoever has moved on to another one.
        if (finishedId !== datasetId || analysed) setBanner({ kind: 'error', text: `Analysis of ${name} failed: ${progress.error || 'no reason was reported'}` });
      } else if (progress.status === 'unreachable') {
        setBanner({ kind: 'error', text: `Lost contact with the backend while ${name} was being analysed. ${progress.error || ''}`.trim() });
      } else {
        setBanner({ kind: 'info', text: `The analysis of ${name} is no longer running (the server was restarted). Run it again.` });
      }
    };
  });

  useEffect(() => {
    if (!jobId) return undefined;
    let alive = true;
    let timer = 0;
    let failures = 0;
    const tick = async () => {
      try {
        const progress = await getProgress(jobId);
        if (!alive) return;
        failures = 0;
        if (progress.status === 'running') {
          setJob((current) => (current && current.datasetId === jobId
            ? { ...current, stage: progress.stage, fraction: progress.fraction, elapsed: progress.elapsed_seconds }
            : current));
          timer = setTimeout(tick, POLL_MS);
        } else {
          finishRef.current(jobId, progress);
        }
      } catch (error) {
        if (!alive) return;
        failures += 1;
        if (failures >= 6) finishRef.current(jobId, { status: 'unreachable', error: apiErrorMessage(error, 'Checking progress') });
        else timer = setTimeout(tick, POLL_MS * 2);
      }
    };
    timer = setTimeout(tick, 200);
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [jobId]);

  // A dataset that is already being analysed (started elsewhere, or before a page reload): follow it.
  const followedRef = useRef(new Set());
  useEffect(() => {
    if (job || !dataset || dataset.analysis_status !== 'running' || followedRef.current.has(dataset.dataset_id)) return;
    followedRef.current.add(dataset.dataset_id);
    setJob({ datasetId: dataset.dataset_id, name: dataset.filename || dataset.dataset_id, stage: 'Analysing', fraction: 0, elapsed: 0 });
  }, [dataset, job]);

  const startJob = async (targetId, name, seedList) => {
    setBanner(null);
    followedRef.current.add(targetId);
    setJob({ datasetId: targetId, name: name || targetId, stage: 'Starting', fraction: 0, elapsed: 0 });
    try {
      await startAnalysis(targetId, seedList);
      refreshDatasets();
    } catch (error) {
      if (error?.response?.status === 409) return; // already running: the poll above follows it
      setJob(null);
      setBanner({ kind: 'error', text: `The analysis could not start: ${apiErrorMessage(error, 'Analysis')}` });
    }
  };

  const runAnalyze = (targetId = datasetId) => {
    if (!targetId || busy || job) return;
    const target = datasets?.find((d) => d.dataset_id === targetId);
    // Undefined: the server keeps the seeds of the stored analysis, if there is one.
    startJob(targetId, target?.filename, analysed && targetId === datasetId ? asArray(overview.data?.seeds) : pendingSeeds[targetId]);
  };

  const openExample = async () => {
    if (busy || job) return;
    setBusy({ kind: 'upload', label: 'Loading the example…' });
    try {
      const meta = await addExample();
      await refreshDatasets();
      chooseDataset(meta.dataset_id);
      await startJob(meta.dataset_id, meta.filename, meta.seed_wallets);
    } catch (error) {
      setBanner({ kind: 'error', text: `The example could not be loaded: ${apiErrorMessage(error, 'Loading the example')}` });
    } finally {
      setBusy(null);
    }
  };

  const applySeeds = async (nextSeeds) => {
    if (!datasetId || busy) return false;
    if (!analysed) {
      setPendingSeeds((current) => ({ ...current, [datasetId]: nextSeeds }));
      setUnknownSeeds([]);
      setBanner({ kind: 'info', text: `${plural(nextSeeds.length, 'seed wallet')} will be used when you run the analysis.` });
      return true;
    }
    if (job?.datasetId === datasetId) {
      setBanner({ kind: 'info', text: 'This dataset is being analysed. Change the seeds when the analysis has finished.' });
      return false;
    }
    setBusy({ kind: 'seeds', label: 'Re-scoring with the new seeds…' });
    try {
      const result = await updateSeeds(datasetId, nextSeeds);
      const unknown = asArray(result?.unknown_seeds);
      setUnknownSeeds(unknown);
      const kept = asArray(result?.overview?.seeds).length;
      setBanner({
        kind: unknown.length ? 'info' : 'success',
        text: unknown.length
          ? `Seeds updated: ${plural(kept, 'seed')} in use, ${unknown.length} id(s) are not in this dataset and were ignored. Scores recomputed.`
          : `Seeds updated (${plural(kept || nextSeeds.length, 'seed')}). Taint was traced again and every score recomputed.`,
      });
      setRefresh((value) => value + 1);
      return true;
    } catch (error) {
      setBanner({ kind: 'error', text: `Updating the seeds failed: ${apiErrorMessage(error, 'Updating seeds')}` });
      return false;
    } finally {
      setBusy(null);
    }
  };

  const toggleSeed = (walletId, makeSeed) => {
    const next = makeSeed ? [...new Set([...seeds, walletId])] : seeds.filter((seed) => seed !== walletId);
    return applySeeds(next);
  };

  const [uploadOpen, setUploadOpen] = useState(false);
  const upload = async (file) => {
    if (busy) return;
    const report = (share) => setBusy({ kind: 'upload', label: share < 1 ? `Uploading ${file.name}: ${Math.floor(share * 100)}%` : `Storing ${file.name}…` });
    setUploadOpen(false);
    setBanner(null);
    report(0);
    try {
      const meta = await uploadDataset(file, report);
      await refreshDatasets();
      if (meta?.dataset_id) chooseDataset(meta.dataset_id);
      const size = fmtBytes(meta?.size_bytes);
      setBanner({
        kind: 'success',
        text: `Uploaded ${meta?.filename || file.name}${size ? ` (${size})` : ''}. Add seed wallets if you have any, then run the analysis.`,
        action: meta?.dataset_id ? { label: 'Analyse now', analyze: meta.dataset_id } : null,
      });
    } catch (error) {
      setBanner({ kind: 'error', text: `Upload failed: ${apiErrorMessage(error, 'Upload')}` });
    } finally {
      setBusy(null);
    }
  };

  const [confirmDelete, setConfirmDelete] = useState(null);
  const removeDataset = async () => {
    const target = confirmDelete;
    if (!target || busy) return;
    setBusy({ kind: 'delete', label: `Deleting ${target.filename || target.dataset_id}…` });
    try {
      await deleteDataset(target.dataset_id);
      if (chosenId === target.dataset_id) {
        setChosenId(null);
        store(DATASET_KEY, null);
      }
      await refreshDatasets();
      setBanner({ kind: 'success', text: `Deleted ${target.filename || target.dataset_id} with its stored analysis and exports.` });
    } catch (error) {
      setBanner({ kind: 'error', text: `Delete failed: ${apiErrorMessage(error, 'Delete')}` });
    } finally {
      setConfirmDelete(null);
      setBusy(null);
    }
  };

  const [monitorOpen, setMonitorOpen] = useState(false);
  const openMonitor = () => {
    setMonitorCheck((value) => value + 1);
    setMonitorOpen(true);
  };
  const beginMonitoring = async (options) => {
    if (busy) return;
    setBusy({ kind: 'monitor', label: 'Starting to monitor…' });
    setBanner(null);
    try {
      const status = await startMonitor(options);
      await refreshDatasets();
      setMonitorOpen(false);
      chooseDataset(status.dataset_id);
      setFollow((value) => value + 1);
      setMonitorCheck((value) => value + 1);
    } catch (error) {
      setMonitorOpen(false);
      setBanner({ kind: 'error', text: `Monitoring could not start: ${apiErrorMessage(error, 'Monitoring')}` });
    } finally {
      setBusy(null);
    }
  };
  const endMonitoring = async (id) => {
    if (busy) return;
    setBusy({ kind: 'monitor', label: 'Stopping when the current analysis is done…' });
    try {
      await stopMonitor(id);
      await refreshDatasets();
      setMonitorOpen(false);
    } catch (error) {
      setBanner({ kind: 'error', text: `Monitoring could not be stopped: ${apiErrorMessage(error, 'Monitoring')}` });
    } finally {
      setMonitorCheck((value) => value + 1);
      setBusy(null);
    }
  };

  /** From elsewhere on the page: open a list of leads, narrowed by `query` (on the server) and `filter` (what is listed). */
  const pickLeads = useCallback((tab, query = {}, filter = {}) => {
    openTab(tab);
    if (tab in DEFAULT_QUERY) changeQuery(tab, query);
    setLeadFilters((current) => ({ ...current, [tab]: filter }));
    requestAnimationFrame(() => {
      const list = document.getElementById('leads-title');
      if (!list) return;
      const bar = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--topbar-h')) || 48;
      const { top } = list.getBoundingClientRect();
      if (top < bar || top > window.innerHeight - 240) window.scrollTo({ top: window.scrollY + top - bar - 24, behavior: 'smooth' });
    });
  }, [openTab, changeQuery]);

  const runBannerAction = () => {
    const action = banner?.action;
    setBanner(null);
    if (action?.analyze) runAnalyze(action.analyze);
    else if (action?.open) chooseDataset(action.open);
  };

  // ── Render ────────────────────────────────────────────────────────────
  const analysingThis = Boolean(job && job.datasetId === datasetId);
  const livePanel = isLive && !live?.missing && (
    <ErrorBoundary compact>
      <LivePanel
        live={live}
        datasetId={datasetId}
        selection={selection}
        busy={busy?.kind === 'monitor'}
        readOnly={readOnly}
        onStop={() => endMonitoring(datasetId)}
        onContinue={() => beginMonitoring({ mode: 'folder', dataset_id: datasetId, threshold: live?.status?.threshold || 'HIGH' })}
        onSelect={select}
      />
    </ErrorBoundary>
  );
  let content;
  if (datasets === null) {
    content = <StatusBox kind="loading" title="Loading datasets…" />;
  } else if (datasetsError && !datasets.length) {
    content = (
      <StatusBox kind="error" title="Cannot reach the backend" action={<button type="button" className="btn" onClick={refreshDatasets}>Retry</button>}>
        {datasetsError}
      </StatusBox>
    );
  } else if (!datasets.length) {
    content = <Start onExample={openExample} onUpload={() => setUploadOpen(true)} onMonitor={openMonitor} busy={Boolean(busy)} readOnly={readOnly} isPublic={Boolean(health.data?.public)} />;
  } else if (readingHistory) {
    content = livePanel;
  } else if (overview.status === 'loading') {
    content = <StatusBox kind="loading" title="Loading the analysis…" />;
  } else if (analysingThis && !analysed) {
    content = (
      <div className="status-box status-progress">
        <AnalysisProgress job={job} />
        <p className="muted small">You can keep working with other datasets; this page fills in when the analysis is done.</p>
      </div>
    );
  } else if (notAnalysed) {
    const detail = overview.error ? apiErrorMessage(overview.error) : '';
    const outdated = /another version/i.test(detail);
    const failed = dataset?.analysis_status === 'failed';
    const name = dataset?.filename || 'This dataset';
    content = (
      <StatusBox
        kind="empty"
        title={outdated ? `${name} must be analysed again` : failed ? `The analysis of ${name} failed` : `${name} has not been analysed yet`}
        action={(
          <div className="status-actions">
            {!outdated && <button type="button" className="btn" onClick={() => setSeedsOpen(true)} disabled={Boolean(busy)}>{seeds.length ? `Seeds (${seeds.length})` : 'Add seeds'}</button>}
            <button type="button" className="btn btn-primary" onClick={() => runAnalyze()} disabled={Boolean(busy) || Boolean(job) || readOnly}>Analyse now</button>
          </div>
        )}
      >
        {failed && !outdated && (
          <p className="error-text">{dataset?.error_message || 'No reason was reported.'}</p>
        )}
        {outdated
          ? 'Its analysis was made by another version of this program. The seeds are kept.'
          : failed
            ? 'Correct the file and upload it again.'
            : 'If you know illicit wallets, add them as seeds first. The analysis runs in the background and shows its progress.'}
      </StatusBox>
    );
    if (isLive) content = <>{livePanel}{content}</>;
  } else if (overview.status === 'error') {
    content = (
      <StatusBox kind="error" title="Could not load the analysis" action={<button type="button" className="btn" onClick={overview.reload}>Retry</button>}>
        {apiErrorMessage(overview.error, 'Loading the overview')}
      </StatusBox>
    );
  } else if (analysed) {
    const ov = overview.data || {};
    content = (
      <>
        <Findings overview={ov} onPick={pickLeads} />
        {asArray(ov.collapsed_groups).length > 0 && <CollapsedNotice groups={ov.collapsed_groups} />}
        {livePanel}
        <ErrorBoundary>
          <div className="workspace">
            <LeadsPanel
              tab={leadsTab}
              onTabChange={openTab}
              leads={leads}
              overview={ov}
              selection={selection}
              seedSet={seedSet}
              onSelect={select}
              query={leadQuery}
              onQueryChange={changeQuery}
              filters={leadFilters}
              onFilterChange={changeFilter}
            />
            <InvestigationPanel
              key={datasetId}
              datasetId={datasetId}
              refresh={refresh}
              arrival={arrival}
              selection={selection}
              history={navForDataset.history}
              onBack={back}
              onSelect={select}
              onViewChange={changeView}
              seedSet={seedSet}
              onToggleSeed={toggleSeed}
              busy={Boolean(busy) || analysingThis || readOnly}
              patternsLead={leads.patterns}
              communitiesLead={leads.communities}
              leadsLoading={leads.wallets.status === 'loading'}
            />
          </div>
        </ErrorBoundary>
        <ErrorBoundary compact>
          <ActivitySection overview={ov} onPick={pickLeads} open={openSections.includes('activity')} onToggle={(value) => toggleSection('activity', value)} />
        </ErrorBoundary>
        <ErrorBoundary compact>
          <DataQuality overview={ov} open={openSections.includes('quality')} onToggle={(value) => toggleSection('quality', value)} />
        </ErrorBoundary>
        <ErrorBoundary compact>
          <ModelsSection overview={ov} open={openSections.includes('models')} onToggle={(value) => toggleSection('models', value)} />
        </ErrorBoundary>
      </>
    );
  }

  return (
    <div className="app">
      <TopBar
        datasets={datasets || []}
        datasetId={datasetId}
        onDatasetChange={chooseDataset}
        onUploadClick={() => setUploadOpen(true)}
        onAnalyze={() => runAnalyze()}
        onOpenSeeds={() => setSeedsOpen(true)}
        onOpenMonitor={openMonitor}
        onDelete={() => dataset && setConfirmDelete(dataset)}
        onSelect={select}
        seedCount={seeds.length}
        busy={busy}
        job={analysingThis && !analysed ? null : job}
        analysing={Boolean(job)}
        analysingThis={analysingThis}
        monitoring={monitoring}
        health={health}
        readOnly={readOnly}
        analysed={analysed}
      />
      {banner && (
        <div className={`banner banner-${banner.kind}`} role={banner.kind === 'error' ? 'alert' : 'status'}>
          <span>{banner.text}</span>
          <span className="banner-actions">
            {banner.action && (
              <button type="button" className="btn btn-small btn-primary" disabled={Boolean(busy) || (banner.action.analyze && Boolean(job))} onClick={runBannerAction}>
                {banner.action.label}
              </button>
            )}
            <button type="button" className="icon-button" onClick={() => setBanner(null)} aria-label="Dismiss message"><Icon name="close" size={14} /></button>
          </span>
        </div>
      )}
      <main className="main">{content}</main>
      <Footer overview={analysed ? overview.data : null} health={health} />
      {uploadOpen && <UploadDrawer service={health.data || {}} onUnlock={unlockService} onUpload={upload} onClose={() => setUploadOpen(false)} />}
      {monitorOpen && (
        <MonitorDrawer
          key={datasetId || 'none'}
          dataset={dataset}
          seedCount={seeds.length}
          inbox={monitors.data?.inbox}
          active={monitoring}
          busy={Boolean(busy)}
          readOnly={readOnly}
          onStart={beginMonitoring}
          onStop={endMonitoring}
          onOpen={(id) => { setMonitorOpen(false); chooseDataset(id); }}
          onClose={() => setMonitorOpen(false)}
        />
      )}
      {seedsOpen && (
        <SeedsDrawer
          seeds={seeds}
          analysed={analysed}
          busy={Boolean(busy) || analysingThis}
          readOnly={readOnly}
          unknownSeeds={unknownSeeds}
          onApply={applySeeds}
          onClose={() => setSeedsOpen(false)}
          onSelectWallet={(id) => { setSeedsOpen(false); select({ type: 'wallet', id }); }}
        />
      )}
      {confirmDelete && (
        <ConfirmDialog
          title={`Delete ${confirmDelete.filename || confirmDelete.dataset_id}?`}
          confirmLabel="Delete dataset"
          busy={busy?.kind === 'delete'}
          onConfirm={removeDataset}
          onCancel={() => { if (!busy) setConfirmDelete(null); }}
        >
          <p>
            The uploaded file, its stored analysis, the exported leads and evidence sheets are removed
            {health.data?.graph_available ? ', together with its graph in Neo4j' : ''}. This cannot be undone.
          </p>
        </ConfirmDialog>
      )}
    </div>
  );
}
