import { useState } from 'react';
import { fmtInt, fmtSeconds, plural } from '../../lib/format.js';
import { CopyButton, Drawer, Segmented, StatusBox } from '../common.jsx';

const LEVEL_OPTIONS = [
  { value: 'MEDIUM', label: 'MEDIUM or above', note: 'more alerts, more of them wrong' },
  { value: 'HIGH', label: 'HIGH or above', note: 'recommended' },
  { value: 'CRITICAL', label: 'CRITICAL only', note: 'fewest alerts' },
];

const REPLAY = { history: 25, batches: 10, seconds: 10 };

function NumberField({ label, value, min, max, step = 1, unit, onChange }) {
  return (
    <label className="number-field">
      <span>{label}</span>
      <span className="number-input">
        <input type="number" min={min} max={max} step={step} value={value} onChange={(event) => onChange(event.target.value)} required />
        {unit}
      </span>
    </label>
  );
}

/**
 * Starts and stops monitoring. Two sources: a folder that network probes write into, or a
 * capture that is already here, played back as if its traffic arrived now.
 */
export default function MonitorDrawer({ dataset, seedCount, inbox, active, busy, readOnly, onStart, onStop, onOpen, onClose }) {
  const live = Boolean(dataset?.live);
  const [mode, setMode] = useState(dataset && !live ? 'replay' : 'folder');
  const [threshold, setThreshold] = useState('HIGH');
  const [form, setForm] = useState(REPLAY);
  const [useHistory, setUseHistory] = useState(true);
  const set = (key) => (value) => setForm((current) => ({ ...current, [key]: value }));

  if (active) {
    const shown = active.dataset_id === dataset?.dataset_id;
    return (
      <Drawer id="monitor-title" title="Monitoring" onClose={onClose} focus="button">
        <p><strong>{active.name}</strong> is being monitored.</p>
        <p className="muted small">
          {plural(active.transactions || 0, 'transaction')} so far, {plural(active.alert_count || 0, 'alert')}. One capture can be monitored at a time.
          When you stop, it stays in the dataset list with its alerts and can be investigated like any other.
        </p>
        <div className="drawer-foot">
          {!shown && <button type="button" className="btn" onClick={() => onOpen(active.dataset_id)}>Open it</button>}
          <button type="button" className="btn btn-primary" onClick={() => onStop(active.dataset_id)} disabled={busy || readOnly}>{busy ? 'Stopping…' : 'Stop monitoring'}</button>
        </div>
      </Drawer>
    );
  }

  const submit = (event) => {
    event.preventDefault();
    if (mode === 'replay') {
      onStart({
        mode,
        dataset_id: dataset.dataset_id,
        threshold,
        history: Number(form.history) / 100,
        batches: Number(form.batches),
        interval_seconds: Number(form.seconds),
      });
    } else {
      onStart({ mode, threshold, ...(dataset && (live || useHistory) ? { dataset_id: dataset.dataset_id } : {}) });
    }
  };

  const total = Number(form.batches) * Number(form.seconds);
  const perArrival = dataset?.record_count ? Math.round((dataset.record_count * (1 - Number(form.history) / 100)) / Math.max(1, Number(form.batches))) : null;

  return (
    <Drawer id="monitor-title" title="Monitor traffic" onClose={onClose} focus="button">
      <form className="stack" onSubmit={submit}>
        <p className="muted small">
          New traffic is added to a capture as it arrives and the whole capture is analysed again. You are alerted to leads that were not there before, with their reasons.
        </p>
        <Segmented
          label="Where the traffic comes from"
          value={mode}
          onChange={setMode}
          options={[
            { value: 'replay', label: 'Play back this capture', disabled: !dataset || live },
            { value: 'folder', label: 'Watch a folder' },
          ]}
        />

        {mode === 'replay' && (dataset && !live ? (
          <>
            <p>
              <strong>{dataset.filename}</strong> is played back in time order, as if it arrived now. Its first part counts as history: what is found there raises no alert.
            </p>
            <div className="field-grid">
              <NumberField label="Treat as history" value={form.history} min={5} max={90} step={5} unit="%" onChange={set('history')} />
              <NumberField label="Rest arrives in" value={form.batches} min={1} max={200} unit="parts" onChange={set('batches')} />
              <NumberField label="One part every" value={form.seconds} min={0} max={3600} unit="seconds" onChange={set('seconds')} />
            </div>
            <p className="muted small">
              {perArrival ? `About ${fmtInt(perArrival)} transactions per arrival. ` : ''}
              {total > 0 ? `At least ${fmtSeconds(total)} in all; an arrival waits until the one before it has been analysed.` : 'Each part arrives as soon as the one before it has been analysed.'}
            </p>
          </>
        ) : <StatusBox kind="empty" title="Choose a capture to play back">Open the dataset you want to play back first. A live capture cannot be played back.</StatusBox>)}

        {mode === 'folder' && (
          <>
            <p>Every capture file that is written to this folder is taken in, also files that keep growing:</p>
            <p className="path-box"><code>{inbox || '…'}</code>{inbox && <CopyButton text={inbox} label="Copy the folder path" />}</p>
            <p className="muted small">CSV, TSV, JSON, JSON Lines or XML, plain or gzip-compressed. Files are read, never changed.</p>
            {live && <p className="note small">Watching continues <strong>{dataset.filename}</strong>: its traffic, alerts and seeds are kept.</p>}
            {dataset && !live && (
              <label className="check-field">
                <input type="checkbox" checked={useHistory} onChange={(event) => setUseHistory(event.target.checked)} />
                Use {dataset.filename} as history, so only what is new raises an alert
              </label>
            )}
          </>
        )}

        <label className="stack-tight">
          <span className="field-label">Alert me to leads at</span>
          <select value={threshold} onChange={(event) => setThreshold(event.target.value)}>
            {LEVEL_OPTIONS.map((option) => <option key={option.value} value={option.value}>{option.label} ({option.note})</option>)}
          </select>
        </label>
        <p className="muted small">
          {dataset && seedCount > 0
            ? `The ${plural(seedCount, 'seed')} of this dataset ${seedCount === 1 ? 'is' : 'are'} the watchlist: any of them appearing raises an alert at once.`
            : 'Seeds you add later become the watchlist: any of them appearing raises an alert at once.'}
        </p>

        {readOnly && <p className="note small">Starting is switched off in this view-only demo.</p>}
        <div className="drawer-foot">
          <button type="button" className="btn" onClick={onClose}>Close</button>
          <button type="submit" className="btn btn-primary" disabled={busy || readOnly || (mode === 'replay' && (!dataset || live))}>
            {busy ? 'Starting…' : mode === 'folder' && live ? 'Continue monitoring' : 'Start monitoring'}
          </button>
        </div>
      </form>
    </Drawer>
  );
}
