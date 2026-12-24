import { useState } from 'react';
import ErrorBoundary from '../ErrorBoundary.jsx';
import Icon from '../Icon.jsx';
import { StatusBox } from '../common.jsx';
import { LEAD_LABELS, truncateId } from '../../lib/format.js';
import WalletView from './WalletView.jsx';
import TransactionView from './TransactionView.jsx';
import ActorView from './ActorView.jsx';
import IpView from './IpView.jsx';
import { CommunityView, PatternView } from './GroupViews.jsx';

function describe(sel) {
  if (sel.type === 'community') return Number(sel.id) === -1 ? 'unassigned' : sel.id;
  if (sel.type === 'ip' || sel.type === 'actor') return truncateId(sel.id, 16, 6);
  return truncateId(sel.id, 6, 4);
}

/**
 * The right-hand panel: one lead in depth, with a trail of the leads visited before it.
 *
 * While a capture is monitored, a new analysis arrives every few seconds. The lead being read is held as it was
 * when it was opened; the panel says that there is something newer and leaves it to the reader when to load it.
 */
export default function InvestigationPanel(props) {
  const { selection, history, onBack, leadsLoading, refresh, arrival } = props;
  const recent = history.slice(0, 5);
  const view = selection?.view || {};

  const lead = selection ? `${selection.type}:${selection.id}` : '';
  const [held, setHeld] = useState({ lead, refresh, arrival });
  if (held.lead !== lead || held.refresh !== refresh) setHeld({ lead, refresh, arrival });
  const outdated = Boolean(selection) && held.lead === lead && arrival > held.arrival;
  const shared = { ...props, view, refresh: `${refresh}.${held.arrival}` };

  let body;
  if (!selection) {
    body = leadsLoading
      ? <StatusBox kind="loading" title="Loading the strongest lead…" />
      : <StatusBox kind="empty" title="Nothing selected">Pick a lead on the left, or search for a wallet, transaction, IP or actor in the top bar.</StatusBox>;
  } else if (selection.type === 'wallet') {
    body = <WalletView {...shared} id={selection.id} />;
  } else if (selection.type === 'transaction') {
    body = <TransactionView {...shared} id={selection.id} />;
  } else if (selection.type === 'actor') {
    body = <ActorView {...shared} id={selection.id} />;
  } else if (selection.type === 'ip') {
    body = <IpView {...shared} id={selection.id} />;
  } else if (selection.type === 'pattern') {
    body = <PatternView {...shared} />;
  } else {
    body = <CommunityView {...shared} />;
  }

  return (
    <section className="panel inv-panel" aria-labelledby="inv-title">
      <div className="panel-head">
        <h2 id="inv-title">Investigation</h2>
        {history.length > 0 && (
          <nav className="history" aria-label="Previous selections">
            <button type="button" className="btn btn-small" onClick={() => onBack(0)} title="Back to the previous lead"><Icon name="back" size={14} /> Back</button>
            <ol className="history-list">
              {recent.map((sel, i) => (
                <li key={`${sel.type}-${sel.id}-${i}`}>
                  <button type="button" className="history-item" onClick={() => onBack(i)} title={`${LEAD_LABELS[sel.type] || sel.type} ${sel.id}`}>
                    <span className="muted">{LEAD_LABELS[sel.type] || sel.type}</span> {describe(sel)}
                  </button>
                </li>
              ))}
            </ol>
          </nav>
        )}
      </div>
      {outdated && (
        <p className="inv-newer" role="status">
          <span className="live-dot" aria-hidden="true" />
          New traffic has arrived since you opened this lead.
          <button type="button" className="btn btn-small" onClick={() => setHeld({ lead, refresh, arrival })}>Update it</button>
        </p>
      )}
      <ErrorBoundary key={lead || 'none'} compact>
        <div className="inv-body">{body}</div>
      </ErrorBoundary>
    </section>
  );
}
