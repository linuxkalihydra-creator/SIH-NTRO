import { useEffect, useId, useRef, useState } from 'react';
import { EXPORT_KINDS, apiErrorMessage, caseReportUrl, exportUrl, searchLeads } from '../api/client.js';
import useApi from '../lib/useApi.js';
import { useDebounced, useDismiss } from '../lib/hooks.js';
import { LEAD_LABELS, asArray, fmtBytes, fmtPct, isNum, plural, truncateId } from '../lib/format.js';
import AnalysisProgress from './AnalysisProgress.jsx';
import Icon, { Mark } from './Icon.jsx';
import { Menu, RiskBadge, Spinner } from './common.jsx';

const STATUS_TEXT = { running: 'being analysed', monitoring: 'live', failed: 'failed', completed: '' };

function datasetLabel(d) {
  const facts = [
    d.record_count ? `${Number(d.record_count).toLocaleString('en-US')} transactions` : '',
    STATUS_TEXT[d.analysis_status] ?? 'not analysed',
  ].filter(Boolean);
  return `${d.filename || d.dataset_id}${facts.length ? ` (${facts.join(', ')})` : ''}`;
}

const SHORT_KIND = { wallet: 'Wallet', transaction: 'Tx', ip: 'IP', actor: 'Actor', pattern: 'Structure' };

/** The part of a long id around the match, so the reader sees why it was found. */
function snippet(id, needle) {
  const text = String(id);
  const at = text.toLowerCase().indexOf(String(needle).toLowerCase());
  if (at < 0) return { before: truncateId(text, 16, 10), match: '', after: '' };
  const WINDOW = 34;
  if (text.length <= WINDOW) {
    return { before: text.slice(0, at), match: text.slice(at, at + needle.length), after: text.slice(at + needle.length) };
  }
  const start = Math.max(0, Math.min(at - 8, text.length - WINDOW));
  const end = Math.min(text.length, start + WINDOW);
  return {
    before: `${start > 0 ? '…' : ''}${text.slice(start, at)}`,
    match: text.slice(at, Math.min(end, at + needle.length)),
    after: `${text.slice(Math.min(end, at + needle.length), end)}${end < text.length ? '…' : ''}`,
  };
}

/** Typeahead over every wallet, transaction, IP, actor and structure of the dataset. */
function SearchBox({ datasetId, enabled, onSelect }) {
  const [text, setText] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const boxRef = useRef(null);
  const inputRef = useRef(null);
  const listId = useId();
  const typed = text.trim();
  const query = useDebounced(typed, 180);
  const usable = enabled && query.length >= 2;
  const results = useApi(usable ? `search|${datasetId}|${query}` : null, (signal) => searchLeads(datasetId, query, { limit: 12 }, signal));
  const items = usable && results.status === 'success' ? asArray(results.data) : [];
  const index = Math.max(0, Math.min(active, items.length - 1));
  const pending = typed.length >= 2 && (typed !== query || results.status === 'loading');
  useDismiss(boxRef, open, () => setOpen(false));

  // "/" focuses the search from anywhere outside a form field.
  useEffect(() => {
    const onKey = (event) => {
      if (event.key !== '/' || event.ctrlKey || event.metaKey || event.altKey) return;
      const target = event.target;
      if (target instanceof HTMLElement && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return;
      if (!inputRef.current || inputRef.current.disabled) return;
      event.preventDefault();
      inputRef.current.focus();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, []);

  const choose = (item) => {
    if (!item) return;
    onSelect({ type: item.type, id: String(item.id) });
    setOpen(false);
    setText('');
    inputRef.current?.blur();
  };

  const onKeyDown = (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setOpen(true);
      if (items.length) setActive((index + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length);
    } else if (event.key === 'Enter') {
      if (open && items[index]) {
        event.preventDefault();
        choose(items[index]);
      }
    } else if (event.key === 'Escape') {
      if (open) setOpen(false);
      else inputRef.current?.blur();
    }
  };

  const showPop = open && enabled && typed.length > 0;
  let body = null;
  if (showPop) {
    if (typed.length < 2) {
      body = <p className="search-note">Type at least two characters of a wallet, transaction, IP, actor or structure id.</p>;
    } else if (results.status === 'error' && !pending) {
      body = <p className="search-note error-text">{apiErrorMessage(results.error, 'Search')}</p>;
    } else if (pending && !items.length) {
      body = <p className="search-note"><Spinner label="Searching" /> Searching…</p>;
    } else if (!items.length) {
      body = <p className="search-note">Nothing in this dataset has “{query}” in its id.</p>;
    } else {
      body = (
        <ul id={listId} role="listbox" aria-label="Search results" className="search-results">
          {items.map((item, i) => {
            const parts = snippet(item.id, query);
            const plain = LEAD_LABELS[item.type] || item.type;
            const extra = item.label && item.label !== plain ? item.label : '';
            return (
              <li
                key={`${item.type}:${item.id}`}
                id={`${listId}-${i}`}
                role="option"
                aria-selected={i === index}
                className={`search-result${i === index ? ' active' : ''}`}
                onMouseEnter={() => setActive(i)}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(item)}
              >
                <span className="kind-tag" title={plain}>{SHORT_KIND[item.type] || plain}</span>
                <span className="search-main">
                  <code>{parts.before}<mark>{parts.match}</mark>{parts.after}</code>
                  {extra && <span className="search-extra muted" title={extra}>{extra}</span>}
                </span>
                {item.type === 'pattern'
                  ? (isNum(item.risk_score) && <span className="muted small nowrap">{fmtPct(item.risk_score / 100)} strong</span>)
                  : <RiskBadge score={item.risk_score} level={item.risk_level} compact />}
              </li>
            );
          })}
        </ul>
      );
    }
  }

  return (
    <div className="search-box" ref={boxRef} role="search">
      <input
        ref={inputRef}
        type="search"
        role="combobox"
        aria-label="Search the whole dataset"
        aria-expanded={Boolean(showPop && items.length)}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={showPop && items.length ? `${listId}-${index}` : undefined}
        placeholder={enabled ? 'Search a wallet, transaction, IP or actor' : 'Search (analyse a dataset first)'}
        value={text}
        disabled={!enabled}
        autoComplete="off"
        spellCheck={false}
        onChange={(event) => { setText(event.target.value); setActive(0); setOpen(true); }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
      />
      {enabled && !text && <kbd className="search-key" aria-hidden="true">/</kbd>}
      {body && <div className="search-pop">{body}</div>}
    </div>
  );
}

const EXPORT_LABELS = {
  wallets: 'Wallets',
  transactions: 'Transactions',
  actors: 'Actors',
  ips: 'Origin IPs',
  patterns: 'Structures',
};

/** Everything that can be taken out of the page. Plain links: the browser opens or saves what the server sends. */
function ReportMenu({ datasetId, enabled }) {
  return (
    <Menu label="Report" disabled={!enabled} title={enabled ? 'Case report and lists of leads' : 'Analyse the dataset first'}>
      <a className="menu-main" href={caseReportUrl(datasetId)} target="_blank" rel="noreferrer">
        <strong>Case report</strong>
        <span className="muted small">The ten riskiest actors with their evidence, ready to print or save as PDF</span>
      </a>
      <p className="menu-title">Ranked leads as spreadsheets</p>
      <ul>
        {EXPORT_KINDS.map((kind) => (
          <li key={kind}>
            <a href={exportUrl(datasetId, kind)} download={`leads_${kind}.csv`}>
              <span>{EXPORT_LABELS[kind] || kind}</span>
              <span className="muted small">CSV</span>
            </a>
          </li>
        ))}
      </ul>
    </Menu>
  );
}

export default function TopBar({
  datasets,
  datasetId,
  onDatasetChange,
  onUploadClick,
  onAnalyze,
  onOpenSeeds,
  onOpenMonitor,
  onDelete,
  onSelect,
  seedCount,
  busy,
  job,
  analysing,
  analysingThis,
  monitoring,
  health,
  readOnly,
  analysed,
}) {
  const current = datasets.find((d) => d.dataset_id === datasetId);
  const working = Boolean(busy);
  const watched = current?.analysis_status === 'monitoring';

  // The bar wraps on narrow windows and grows while an analysis runs; sticky panels below follow its real height.
  const barRef = useRef(null);
  useEffect(() => {
    const node = barRef.current;
    if (!node) return undefined;
    const apply = () => document.documentElement.style.setProperty('--topbar-h', `${Math.round(node.getBoundingClientRect().height)}px`);
    apply();
    if (!window.ResizeObserver) return undefined;
    const observer = new ResizeObserver(apply);
    observer.observe(node);
    return () => observer.disconnect();
  }, []);

  return (
    <header className="topbar" ref={barRef}>
      <div className="topbar-row">
        <div className="brand">
          <Mark />
          <span className="brand-name">Bitcoin Investigation Platform</span>
        </div>

        <label className="dataset-select">
          <span className="sr-only">Dataset</span>
          <select
            value={datasetId || ''}
            onChange={(event) => onDatasetChange(event.target.value)}
            disabled={!datasets.length || working}
            title={current ? `${current.filename}${current.size_bytes ? `, ${fmtBytes(current.size_bytes)}` : ''} (${current.dataset_id})` : 'No dataset'}
          >
            {!datasets.length && <option value="">No datasets</option>}
            {datasets.map((d) => (
              <option key={d.dataset_id} value={d.dataset_id}>{datasetLabel(d)}</option>
            ))}
          </select>
        </label>

        <SearchBox key={datasetId || 'none'} datasetId={datasetId} enabled={Boolean(datasetId && analysed)} onSelect={onSelect} />

        <div className="topbar-actions">
          {health.status === 'error' && (
            <span className="chip chip-bad" role="alert" title="The server did not answer. Start it with ./run.sh; the page reconnects by itself.">Server not reachable</span>
          )}
          {readOnly && <span className="chip" title="Everything can be looked at. To add datasets, analyse, monitor or change the seeds, choose Upload dataset and enter the owner key.">View only</span>}
          <button
            type="button"
            className="btn btn-primary"
            onClick={onUploadClick}
            disabled={working}
            title={readOnly ? 'Add your own capture. Asks for the owner key once' : 'CSV, TSV, JSON, JSON Lines or XML, plain or gzip-compressed'}
          >
            <Icon name="upload" size={14} /> Upload dataset
          </button>
          <button type="button" className="btn" onClick={onOpenSeeds} disabled={!datasetId} title={seedCount ? `Known illicit wallets: ${plural(seedCount, 'seed')} in use` : 'Known illicit wallets the analysis starts from'}>
            Seeds {seedCount > 0 && <span className="count-pill">{seedCount}</span>}
          </button>
          <button
            type="button"
            className="btn"
            onClick={onOpenMonitor}
            title={monitoring ? `Monitoring is running: ${monitoring.name}` : 'Watch a folder for new traffic, or play a capture back as if it arrived now'}
          >
            {monitoring && <span className="live-dot" aria-hidden="true" />}
            {monitoring ? 'Monitoring' : 'Monitor'}
          </button>
          <ReportMenu key={datasetId || 'none'} datasetId={datasetId} enabled={Boolean(datasetId && analysed)} />
          <Menu label="More actions for this dataset" icon="dots" title="More" disabled={!current}>
            <ul>
              <li>
                <button type="button" onClick={onAnalyze} disabled={working || analysing || watched || readOnly} title={watched ? 'It is analysed again with every arrival' : undefined}>
                  {analysed ? 'Analyse again' : 'Analyse'}
                </button>
              </li>
              <li>
                <button type="button" className="danger" onClick={onDelete} disabled={working || analysingThis || watched || readOnly} title={watched ? 'Stop monitoring first' : undefined}>
                  Delete dataset
                </button>
              </li>
            </ul>
          </Menu>
        </div>
      </div>

      {busy && <p className="busy-indicator" role="status"><Spinner /> {busy.label}</p>}
      {job && <AnalysisProgress job={job} compact />}
    </header>
  );
}
