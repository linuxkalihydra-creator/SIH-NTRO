import { useRef, useState } from 'react';
import { apiErrorMessage, monitorAlertsUrl } from '../../api/client.js';
import { isRunning } from '../../lib/useMonitor.js';
import { useNow, useWidth } from '../../lib/hooks.js';
import { asArray, countryName, fmtBtc, fmtDay, fmtInt, fmtPct, fmtSeconds, fmtTime, isNum, plural } from '../../lib/format.js';
import { RiskBadge, Spinner, StatusBox } from '../common.jsx';
import Icon from '../Icon.jsx';
import '../charts/charts.css';

/** The kinds of alert, named for the reader, with what each one means. */
const KINDS = {
  watchlist: ['Watched wallet', 'A known illicit wallet that was not in the capture before has appeared'],
  new: ['New actor', 'Wallets operated together reach the alert level for the first time'],
  'cash-out': ['Cash-out', 'Flagged funds arrived at a deposit address of a service, which can be asked who holds the account'],
  escalation: ['Risk has risen', 'A known actor rose to a higher risk level'],
  growth: ['Actor has grown', 'Further wallets of an actor that was already reported'],
  transaction: ['Transaction', 'A transaction is flagged although none of its wallets is'],
};

const ENDED = {
  finished: 'The replay has finished.',
  stopped: 'Monitoring was stopped.',
  interrupted: 'Monitoring ended when the server was restarted.',
  failed: 'Monitoring failed.',
};

/** What is happening right now, in one sentence. */
function stateText(status, at, now) {
  // The first arrival is the history the monitor starts from.
  const number = Math.max(0, (status.arrival_count || 0) - 1);
  const total = status.total_arrivals ? status.total_arrivals - 1 : null;
  if (status.state === 'starting' || (status.analysing && !status.ready)) return `Reading the history${status.stage ? `: ${status.stage.toLowerCase()}` : ''}`;
  if (!isRunning(status)) return ENDED[status.state] || 'Monitoring has ended.';
  if (status.analysing) return `Analysing arrival ${fmtInt(number)}${total ? ` of ${fmtInt(total)}` : ''}: ${status.stage.toLowerCase()}`;
  if (status.mode === 'folder') return 'Waiting for new files';
  const left = isNum(status.seconds_to_next) ? Math.max(0, Math.ceil(status.seconds_to_next - (now - at) / 1000)) : null;
  return `${fmtInt(number)} of ${fmtInt(total)} parts have arrived. ${left ? `The next one comes in ${left} s` : 'The next one is arriving'}`;
}

const PLOT = 58;
const TOP = 18;

/** New transactions of the latest arrivals (`shown`) as columns, with the number of alerts each one raised above it. */
function Arrivals({ shown, replay }) {
  const ref = useRef(null);
  const width = useWidth(ref);
  const [active, setActive] = useState(null);
  const most = Math.max(1, ...shown.map((arrival) => arrival.transactions || 0));
  const band = Math.min(44, width / shown.length);
  const bar = Math.max(4, Math.min(24, band - 4));
  const current = active !== null ? shown[active] : null;
  return (
    <figure className="arrivals">
      <figcaption>New transactions per arrival, with the alerts raised</figcaption>
      <div
        ref={ref}
        className="arrivals-plot"
        tabIndex={0}
        role="group"
        aria-label={`The latest ${plural(shown.length, 'arrival')}. Use the arrow keys to read each one.`}
        onPointerMove={(event) => {
          const rect = ref.current.getBoundingClientRect();
          const index = Math.floor((event.clientX - rect.left) / band);
          setActive(index >= 0 && index < shown.length ? index : null);
        }}
        onPointerLeave={() => setActive(null)}
        onBlur={() => setActive(null)}
        onKeyDown={(event) => {
          const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
          if (!move) return;
          event.preventDefault();
          setActive((value) => Math.max(0, Math.min(shown.length - 1, (value ?? shown.length) + (value === null && move > 0 ? -1 : move))));
        }}
      >
        {width > 0 && (
          <svg width={width} height={TOP + PLOT + 1} aria-hidden="true">
            <line className="chart-baseline" x1="0" x2={band * shown.length} y1={TOP + PLOT + 0.5} y2={TOP + PLOT + 0.5} />
            {shown.map((arrival, index) => {
              const height = arrival.transactions > 0 ? Math.max(2, (arrival.transactions / most) * PLOT) : 0;
              const x = index * band + (band - bar) / 2;
              return (
                <g key={`${arrival.at}-${arrival.name}`} className={active !== null && active !== index ? 'is-faded' : undefined}>
                  {height > 0 && <rect className="series-all" x={x} y={TOP + PLOT - height} width={bar} height={height} rx={Math.min(3, height / 2)} />}
                  {arrival.alerts > 0 && <text className="arrival-alerts" x={x + bar / 2} y={TOP + PLOT - height - 5} textAnchor="middle">{arrival.alerts}</text>}
                </g>
              );
            })}
          </svg>
        )}
        {current && (
          <div className={`chart-tip${active * band > width - 190 ? ' flip' : ''}`} style={{ left: active * band + band / 2 }} role="status">
            <p className="chart-tip-head">{replay ? current.name.replace(/^traffic/, 'Traffic') : current.name}</p>
            <p><strong>{fmtInt(current.transactions)}</strong> new transactions from {fmtInt(current.rows)} rows</p>
            <p><strong>{fmtInt(current.alerts)}</strong> {current.alerts === 1 ? 'alert' : 'alerts'}</p>
            {current.rejected > 0 && <p><strong>{fmtInt(current.rejected)}</strong> rows rejected</p>}
            {current.problem && <p>{current.problem}</p>}
          </div>
        )}
      </div>
    </figure>
  );
}

/** What an alert is about: how much, by whom and from where. */
function AlertFacts({ alert }) {
  const place = [alert.country ? countryName(alert.country) : '', alert.as_org].filter(Boolean).join(', ');
  const wallets = Number(alert.wallets) || 0;
  return (
    <span className="alert-facts">
      {alert.focus_type === 'transaction'
        ? <>One transaction of {fmtBtc(alert.received)}</>
        : Number(alert.received) > 0
          ? <>{plural(wallets, 'wallet')} received {fmtBtc(alert.received)} from others, {plural(alert.transactions, 'transaction')} in all</>
          : <>{plural(wallets, 'wallet')} moved money in {plural(alert.transactions, 'transaction')}</>}
      {alert.ip && <>, sent from {alert.ips > 1 && `${alert.ips} IPs, mostly `}<code>{alert.ip}</code>{place && ` (${place})`}</>}
    </span>
  );
}

function AlertItem({ alert, latest, selected, onSelect }) {
  const [name, meaning] = KINDS[alert.kind] || [alert.kind, ''];
  return (
    <li>
      <button
        type="button"
        className={`alert-item${selected ? ' selected' : ''}`}
        aria-current={selected || undefined}
        onClick={() => onSelect({ type: alert.focus_type, id: String(alert.focus_id) })}
        title={`${meaning}. ${asArray(alert.reasons).join('; ')}`}
      >
        <span className="alert-risk"><RiskBadge score={alert.risk_score} level={alert.level} compact /></span>
        <span className="alert-text">
          <span className="alert-head">
            <strong>{name}</strong>
            {latest && <span className="alert-latest">latest arrival</span>}
            <span className="muted">confidence {fmtPct(alert.confidence)}</span>
          </span>
          <span>{alert.title}</span>
          <AlertFacts alert={alert} />
        </span>
        <span className="alert-time muted" title={`Last activity ${fmtTime(alert.last_activity)} UTC; raised ${fmtTime(alert.raised_at)} UTC`}>
          {fmtTime(alert.last_activity || alert.capture_time).slice(0, 16)}
        </span>
      </button>
    </li>
  );
}

/** The state of a live capture, what has arrived and the alerts it raised. */
export default function LivePanel({ live, datasetId, selection, busy, readOnly, onStop, onContinue, onSelect }) {
  const status = live?.status;
  const running = isRunning(status);
  const now = useNow(running && !status?.analysing && status?.mode === 'replay');
  if (!live || (!status && !live.error)) return <StatusBox kind="loading" title="Looking up the monitor…" />;
  if (!status) return <StatusBox kind="error" title="The monitor does not answer">{apiErrorMessage(live.error, 'Monitoring')}</StatusBox>;

  const alerts = live.alerts;
  const latest = running || status.state === 'finished' ? status.arrival_count : null;
  const history = asArray(status.arrivals).find((arrival) => arrival.history);
  const arrived = asArray(status.arrivals).filter((arrival) => !arrival.history);
  const waiting = asArray(status.seeds_waiting).length;
  return (
    <section className="panel live" aria-labelledby="live-title">
      <div className="live-state">
        <h2 id="live-title">
          <span className={running ? 'live-dot' : 'live-dot off'} aria-hidden="true" />
          {status.mode === 'replay' ? 'Replay' : 'Live capture'}
        </h2>
        <p className="live-now" role="status">
          {running && status.analysing && <Spinner />}
          {stateText(status, live.at, now)}
        </p>
        {status.error && <p className="error-text small">{status.error}</p>}
        {live.error && <p className="error-text small">{apiErrorMessage(live.error, 'Monitoring')}</p>}
        {status.mode === 'folder' && status.folder && <p className="small muted">Folder: <code className="break">{status.folder}</code></p>}
        {status.ready && (
          <p className="small muted">
            {plural(status.transactions, 'transaction')} from {fmtDay(status.capture_start)} to {fmtDay(status.capture_end)}
            {history?.transactions ? `, ${fmtInt(history.transactions)} of them history` : ''}. Alerts from {status.threshold}{status.analysis_seconds > 0 ? `; the last analysis took ${fmtSeconds(status.analysis_seconds)}` : ''}.
            {waiting > 0 && ` ${fmtInt(waiting)}${waiting >= 20 ? ' or more' : ''} watched ${waiting === 1 ? 'wallet has' : 'wallets have'} not appeared yet.`}
            {status.dropped_transactions > 0 && ` The oldest ${fmtInt(status.dropped_transactions)} transactions have been left out of the analysis.`}
          </p>
        )}
        {arrived.length > 0 && <Arrivals shown={arrived} replay={status.mode === 'replay'} />}
        <div className="row gap wrap">
          {running
            ? <button type="button" className="btn btn-small" onClick={onStop} disabled={busy || readOnly}>{busy ? 'Stopping…' : 'Stop monitoring'}</button>
            : <button type="button" className="btn btn-small" onClick={onContinue} disabled={busy || readOnly}>Watch for more traffic</button>}
          {alerts.length > 0 && <a className="btn btn-small" href={monitorAlertsUrl(datasetId)} download="alerts.csv"><Icon name="download" size={14} /> Alerts as CSV</a>}
        </div>
      </div>
      <div className="live-alerts">
        <h3>{alerts.length ? plural(alerts.length, 'alert') : 'No alerts yet'}</h3>
        {alerts.length === 0 ? (
          <p className="muted small">
            {status.ready
              ? 'What the history already contained is not reported again. An alert appears here as soon as new traffic leads to a new finding.'
              : status.mode === 'folder' && !status.analysing
                ? 'An alert appears here as soon as a file has arrived and been analysed.'
                : 'The history is being analysed. Alerts are raised for what arrives after it.'}
          </p>
        ) : (
          <ol className="alert-list">
            {alerts.map((alert) => (
              <AlertItem
                key={alert.id}
                alert={alert}
                latest={alert.batch === latest}
                selected={selection?.type === alert.focus_type && String(selection.id) === String(alert.focus_id)}
                onSelect={onSelect}
              />
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
