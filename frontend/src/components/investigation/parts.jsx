/** Building blocks shared by the wallet / transaction / actor / IP / pattern / community views. */

import { Suspense, lazy } from 'react';
import { caseReportUrl, getGraph, reportUrl } from '../../api/client.js';
import useApi from '../../lib/useApi.js';
import { GRAPH_MODES } from '../../lib/hash.js';
import {
  CONFIDENCE_HELP,
  SIGNALS,
  SIGNAL_LABELS,
  asArray,
  countryName,
  fmtAsn,
  fmtInt,
  fmtNum,
  fmtPct,
  fmtScore,
  fmtTopPct,
  isNum,
  isStandardPort,
  patternLabel,
  roleLabel,
  roundPoints,
} from '../../lib/format.js';
import { ApiState, ConfidenceMeter, CopyButton, EntityLink, RiskBadge, Segmented, StatusBox, Tabs } from '../common.jsx';
import DataTable from '../DataTable.jsx';
import Icon from '../Icon.jsx';

// Cytoscape is large; load it on demand as its own chunk.
const InvestigationGraph = lazy(() => import('../graph/InvestigationGraph.jsx'));

const ALL_OF = { Wallet: 'wallets', Transaction: 'transactions', Actor: 'actors', 'IP address': 'IPs' };

/** `rank` is the position among the leads the analysis found; a known seed has none (0) and shows no chip. */
export function Header({ kind, id, name, score, level, confidence, confidenceTitle = CONFIDENCE_HELP, rank, isSeed, chips, actions, children }) {
  return (
    <div className="inv-header">
      <div className="inv-title">
        <span className="kind-tag">{kind}</span>
        {name ? <span className="inv-id">{name}</span> : <><code className="inv-id" title={id}>{id}</code><CopyButton text={id} /></>}
      </div>
      <div className="inv-meta">
        {(isNum(score) || level) && <RiskBadge score={score} level={level} />}
        {!isSeed && <ConfidenceMeter value={confidence} title={confidenceTitle} />}
        {isSeed && <span className="seed-tag seed-tag-large" title="Known illicit wallet, supplied by the investigator">Known seed</span>}
        {rank > 0 && <span className="chip chip-small chip-muted" title="By risk, known seeds left out; the same number as in the exports">Rank {fmtInt(rank)} of all {ALL_OF[kind]}</span>}
        {chips}
      </div>
      {children}
      {actions && <div className="inv-actions">{actions}</div>}
    </div>
  );
}

/** Download link for the Markdown evidence sheet of one lead. */
export function ReportLink({ datasetId, kind, id }) {
  return (
    <a
      className="btn btn-small"
      href={reportUrl(datasetId, kind, id)}
      download
      title="Download everything known about this lead as a Markdown sheet"
    >
      <Icon name="download" size={14} /> Evidence sheet
    </a>
  );
}

/** The printable case report on one actor, in its own tab. */
export function CaseReportLink({ datasetId, actorId }) {
  if (!actorId) return null;
  return (
    <a
      className="btn btn-small"
      href={caseReportUrl(datasetId, { actorId })}
      target="_blank"
      rel="noreferrer"
      title={`Printable report on actor ${actorId}: its evidence, IP addresses and deposit addresses, with the hash of the source file`}
    >
      <Icon name="print" size={14} /> Case report on {actorId}
    </a>
  );
}

export function Section({ title, aside, children, id }) {
  return (
    <section className="inv-section" id={id}>
      <div className="inv-section-head">
        <h3>{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** Points per signal and per reason as they are shown: the reasons add up to their signal, the signals to the score. */
function pointsAsShown(detail) {
  const signals = roundPoints(SIGNALS.map((key) => detail.contributions[key]), detail.risk_score);
  const reasons = asArray(detail.reasons).map(() => 0);
  SIGNALS.forEach((key, position) => {
    const own = asArray(detail.reasons).flatMap((r, i) => ((r.category === 'seed' ? 'taint' : r.category) === key && r.contribution > 0 ? [i] : []));
    roundPoints(own.map((i) => detail.reasons[i].contribution), signals[position]).forEach((value, n) => { reasons[own[n]] = value; });
  });
  return { signals, reasons };
}

/** Stacked horizontal bar of risk points per signal (sums to risk_score out of 100). */
export function ContributionBar({ contributions, shown, signals, riskScore }) {
  const parts = SIGNALS.map((key, i) => ({
    key,
    points: isNum(contributions?.[key]) ? Math.max(0, contributions[key]) : 0,
    text: shown[i].toFixed(1),
    signal: signals?.[key],
  }));
  const total = parts.reduce((acc, p) => acc + p.points, 0);
  if (!contributions || total <= 0) {
    return <p className="muted small">No signal contributes risk points to this lead.</p>;
  }
  const scale = Math.max(100, total);
  return (
    <figure className="contrib">
      <div
        className="contrib-bar"
        role="img"
        aria-label={`Risk ${fmtScore(riskScore ?? total)} of 100: ${parts.map((p) => `${SIGNAL_LABELS[p.key]} ${p.text} points`).join(', ')}`}
      >
        {parts.filter((p) => p.points > 0).map((p) => (
          <span
            key={p.key}
            className={`contrib-seg sig-${p.key}`}
            style={{ width: `${(p.points / scale) * 100}%` }}
            title={`${SIGNAL_LABELS[p.key]}: ${p.text} pts${isNum(p.signal) ? ` (signal ${fmtNum(p.signal, 2)})` : ''}`}
          >
            {p.points / scale >= 0.1 && <span className="contrib-seg-label">{p.text}</span>}
          </span>
        ))}
      </div>
      <div className="contrib-scale" aria-hidden="true"><span>0</span><span>50</span><span>100</span></div>
      <ul className="legend-row">
        {parts.map((p) => (
          <li key={p.key}>
            <span className={`dot sig-${p.key}`} aria-hidden="true" />
            {SIGNAL_LABELS[p.key]} <strong>{p.text}</strong>
            {isNum(p.signal) && <span className="muted" title="Strength of this signal from 0 to 1, before weighting"> (signal {fmtNum(p.signal, 2)})</span>}
          </li>
        ))}
      </ul>
    </figure>
  );
}

const CATEGORY_LABELS = { pattern: 'structure' };

/** `points`: what each reason adds to the score, for leads that have a score of their own. */
export function Reasons({ reasons, points, onSelect }) {
  const list = asArray(reasons);
  if (!list.length) return <p className="muted small">No individual reasons were recorded for this lead.</p>;
  return (
    <ol className="reasons">
      {list.map((r, i) => (
        <li key={`${r.label}-${i}`}>
          <span className={`reason-cat cat-${r.category || 'other'}`}>{CATEGORY_LABELS[r.category] || r.category || 'other'}</span>
          <div className="reason-text">
            <strong>{r.label || '—'}</strong>
            {(r.detail || (r.pattern_id && onSelect)) && (
              <p className="muted">
                {r.detail}
                {r.pattern_id && onSelect && (
                  <>
                    {' '}
                    <button type="button" className="link-button" onClick={() => onSelect({ type: 'pattern', id: String(r.pattern_id) })}>
                      Open the structure
                    </button>
                  </>
                )}
              </p>
            )}
          </div>
          {points?.[i] > 0 && <span className="reason-points" title="Risk points this reason adds">+{points[i].toFixed(1)}</span>}
        </li>
      ))}
    </ol>
  );
}

export function Detectors({ detectors }) {
  const list = asArray(detectors);
  if (!list.length) return null;
  return (
    <div className="detectors">
      <h4>Anomaly detectors</h4>
      <ul className="chip-row">
        {list.map((d, i) => (
          <li
            key={`${d.name}-${i}`}
            className={`detector-chip${d.flagged ? ' flagged' : ''}`}
            title={`${d.name}: more unusual than ${fmtPct(d.percentile, 1)} of the population${d.flagged ? ' (flagged: top 5%)' : ''}`}
          >
            <Icon name={d.flagged ? 'flag' : 'circle'} size={13} />
            <span>{d.name}</span>
            <strong>{fmtTopPct(d.percentile)}</strong>
            <span className="sr-only">{d.flagged ? 'flagged' : 'not flagged'}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function FeatureAttributions({ attributions }) {
  const list = asArray(attributions);
  if (!list.length) return null;
  const max = Math.max(...list.map((a) => (isNum(a.contribution) ? a.contribution : 0)), 0.0001);
  return (
    <div className="attributions">
      <h4>What makes the behaviour unusual</h4>
      <p className="muted small">Contribution: how much of the anomaly score disappears when only this value is set to the typical one.</p>
      <div className="table-wrap">
        <table className="data-table">
          <caption className="sr-only">Feature attributions</caption>
          <thead>
            <tr>
              <th scope="col">Feature</th>
              <th scope="col" className="num">Value</th>
              <th scope="col" className="num" title="How few others have a value this high (or this low)">Rarity</th>
              <th scope="col">Contribution</th>
            </tr>
          </thead>
          <tbody>
            {list.map((a, i) => (
              <tr key={`${a.feature}-${i}`}>
                <td title={a.feature}>{a.label || a.feature}</td>
                <td className="num">{isNum(a.value) ? fmtNum(a.value, 4) : String(a.value ?? '—')}</td>
                <td className="num nowrap">{a.rarity || '—'}</td>
                <td>
                  <span className="attr-bar">
                    <span className="attr-track" aria-hidden="true">
                      <span className="attr-fill" style={{ width: `${(Math.max(0, a.contribution || 0) / max) * 100}%` }} />
                    </span>
                    <span className="attr-value">{fmtPct(a.contribution, 0)}</span>
                  </span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/**
 * Score breakdown, reasons, detectors and feature attributions.
 * `scopeNote` says whose behaviour the detectors describe when that is not the lead itself.
 */
export function WhyFlagged({ detail, onSelect, scopeNote, title = 'Why flagged' }) {
  const hasModelOutput = asArray(detail.detectors).length > 0 || asArray(detail.feature_attributions).length > 0;
  const points = detail.contributions && isNum(detail.risk_score) ? pointsAsShown(detail) : null;
  return (
    <Section title={title}>
      {points && (
        <ContributionBar contributions={detail.contributions} shown={points.signals} signals={detail.signals} riskScore={detail.risk_score} />
      )}
      <Reasons reasons={detail.reasons} points={points?.reasons} onSelect={onSelect} />
      {scopeNote && hasModelOutput && <p className="note small">{scopeNote}</p>}
      <Detectors detectors={detail.detectors} />
      <FeatureAttributions attributions={detail.feature_attributions} />
    </Section>
  );
}

const MODE_OPTIONS = [
  { value: 'neighbourhood', label: 'Neighbourhood', title: 'Every transaction this wallet took part in' },
  { value: 'downstream', label: 'Follow the money', title: 'Where the funds went: the largest outputs, forward in time' },
  { value: 'upstream', label: 'Where it came from', title: 'Where the funds came from: the largest inputs, backward in time' },
];

const TRACE_HOPS = { 1: 3, 2: 6, 3: 8 };

function depthChoices(focusType, mode) {
  if (focusType === 'wallet') {
    if (mode === 'neighbourhood') return [[1, '1 hop'], [2, '2 hops'], [3, '3 hops']];
    return [1, 2, 3].map((depth) => [depth, `${TRACE_HOPS[depth]} hops`]);
  }
  if (focusType === 'transaction') return [[1, 'This transaction'], [2, 'With previous and next spends']];
  return null;
}

function graphCaption(focusType, mode, depth) {
  if (focusType === 'wallet') {
    if (mode === 'downstream') {
      return `Follows the largest outputs forward in time for up to ${TRACE_HOPS[depth] || 3} hops (three per step). The trace stops at service-like wallets: a service pools the funds of many users, so following it further says nothing about this money.`;
    }
    if (mode === 'upstream') {
      return `Follows the largest inputs backward in time for up to ${TRACE_HOPS[depth] || 3} hops (three per step). The trace stops at service-like wallets, which pool the funds of many users.`;
    }
    return depth > 1
      ? 'Every transaction this wallet took part in, then the riskiest transactions of the wallets it dealt with. IPs are shown for the wallet’s own transactions.'
      : 'Every transaction this wallet took part in (the 25 riskiest for a hub), with the IP each one came from.';
  }
  if (focusType === 'transaction') {
    return depth > 1
      ? 'Inputs, outputs and every IP that announced this transaction, plus where the inputs came from and where the outputs were spent next.'
      : 'Inputs, outputs and every IP that announced this transaction: the first sighting and the later relays.';
  }
  if (focusType === 'pattern') {
    return 'Every transaction of this structure, with its wallets and origin IPs. Follow the arrows: the largest flow runs along the top, and a long chain continues on the row below in the opposite direction.';
  }
  if (focusType === 'cluster') return 'The 30 riskiest wallets of this community and the transactions that connect them.';
  if (focusType === 'actor') return 'The actor’s wallets (the 40 riskiest), their transactions, direct counterparties and the IPs they broadcast from.';
  if (focusType === 'ip') return 'The 30 riskiest transactions that came from this IP, with the wallets that spent in them and their largest outputs.';
  return null;
}

/**
 * Link-analysis graph of one lead. Mode (wallets) and depth live in `view`, which the
 * workspace keeps in the URL, so a shared link reopens the same trace.
 */
export function GraphSection({ datasetId, focusType, focusId, refresh, onSelect, view, onViewChange }) {
  const withModes = focusType === 'wallet';
  const mode = withModes && GRAPH_MODES.includes(view?.graph) ? view.graph : 'neighbourhood';
  const choices = depthChoices(focusType, mode);
  const depth = choices ? Math.min(choices.length, Math.max(1, Number(view?.depth) || 1)) : undefined;
  const key = `graph|${datasetId}|${focusType}|${focusId}|${mode}|${depth ?? ''}|${refresh}`;
  const graph = useApi(key, (signal) => getGraph(datasetId, { focusType, focusId, depth, mode: withModes ? mode : undefined }, signal));
  const flow = focusType === 'transaction' || focusType === 'pattern' || (withModes && mode !== 'neighbourhood');
  const caption = graphCaption(focusType, mode, depth);

  return (
    <Section
      title="Link analysis"
      aside={(withModes || choices) && (
        <div className="graph-controls">
          {withModes && (
            <Segmented options={MODE_OPTIONS} value={mode} onChange={(next) => onViewChange?.({ graph: next })} label="What the graph shows" />
          )}
          {choices && (
            <label className="inline-field">
              {focusType === 'transaction' ? 'Show' : 'Depth'}
              <select value={depth} onChange={(event) => onViewChange?.({ depth: Number(event.target.value) })}>
                {choices.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
          )}
        </div>
      )}
    >
      {caption && <p className="muted small">{caption}</p>}
      <div className="graph-slot">
        <ApiState result={graph} loadingText="Loading graph…" operation="Loading graph" notFoundText="This lead is not part of the current analysis.">
          <Suspense fallback={<StatusBox kind="loading" title="Loading graph renderer…" />}>
            <InvestigationGraph key={key} data={graph.data} layout={flow ? 'flow' : 'force'} onSelect={onSelect} />
          </Suspense>
        </ApiState>
      </div>
    </Section>
  );
}

/** Evidence tabs; the active tab is controlled so it can be part of a shared link. */
export function EvidenceTabs({ tabs, active, onChange, title = 'Evidence' }) {
  const available = tabs.filter(Boolean);
  const current = available.find((tab) => tab.id === active) || available[0];
  if (!current) return null;
  return (
    <Section title={title} id="evidence">
      <Tabs tabs={available} active={current.id} onChange={(id) => onChange?.(id)} label={title} size="small" />
      <div className="evidence-body" role="tabpanel" aria-label={typeof current.label === 'string' ? current.label : undefined}>
        {current.render()}
      </div>
    </Section>
  );
}

export function KeyValues({ items }) {
  const rows = items.filter((item) => item && item[1] !== undefined && item[1] !== null && item[1] !== '');
  if (!rows.length) return null;
  return (
    <dl className="kv">
      {rows.map(([k, v, title]) => (
        <div key={k} className="kv-row" title={title}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Every model feature of a lead, for readers who want the raw inputs. `labels` names each column (sent with the detail). */
export function FeatureList({ features, labels }) {
  const entries = Object.entries(features || {});
  if (!entries.length) return <p className="muted small">No model features were stored for this lead.</p>;
  const name = (key) => labels?.[key] || key.replace(/_/g, ' ');
  return (
    <KeyValues items={entries.map(([key, value]) => [name(key), isNum(value) ? fmtNum(value, 4) : String(value)])} />
  );
}

export function IpLink({ ip, level, onSelect, copy = false }) {
  if (!ip) return <span className="muted">—</span>;
  return <EntityLink type="ip" id={ip} level={level} onSelect={onSelect} head={24} tail={12} copy={copy} />;
}

export function ActorLink({ id, level, onSelect }) {
  if (!id) return <span className="muted">—</span>;
  return <EntityLink type="actor" id={id} level={level} onSelect={onSelect} head={14} tail={6} copy={false} />;
}

/**
 * Why an entity was put in its actor: the two clues that agreed, in the backend's words,
 * followed by the identifiers behind them (the shared IP is absent when payment and
 * deposit were the two clues).
 */
export function ActorLinkEvidence({ link, onSelect, lead }) {
  if (!link) return null;
  const description = link.description || 'two independent clues';
  return (
    <span className="link-evidence">
      <span>{lead} <strong>{link.with || 'another entity'}</strong>. Clues that agree: {description}.</span>
      <span className="link-evidence-ids">
        {link.ip && <span><span className="muted">shared IP</span> <IpLink ip={link.ip} onSelect={onSelect} /></span>}
        {link.txid && (
          <span>
            <span className="muted">{link.kind === 'deposit' ? 'a deposit' : 'the payment'}</span>{' '}
            <EntityLink type="transaction" id={link.txid} onSelect={onSelect} head={6} tail={4} copy={false} />
          </span>
        )}
        {link.address && (
          <span>
            <span className="muted">same deposit address</span>{' '}
            <EntityLink type="wallet" id={link.address} onSelect={onSelect} head={8} tail={5} copy={false} />
          </span>
        )}
      </span>
    </span>
  );
}

/** "DE, AS24940 Hetzner Online GmbH" (any part may be missing). */
export function Where({ country, asn, org }) {
  const network = fmtAsn(asn, org);
  const parts = [country || null, network !== '—' ? network : null].filter(Boolean);
  if (!parts.length) return <span className="muted">—</span>;
  return <span className="where" title={[country && countryName(country), parts[1]].filter(Boolean).join(', ')}>{parts.join(', ')}</span>;
}

/**
 * Pairs of entities that are probably one owner: they broadcast from the same IP and the graph embedding puts them
 * in almost the same place. Proposed to the investigator, never merged by the platform.
 */
export function SuggestedOwners({ pairs, onSelect, manyEntities = false }) {
  const rows = asArray(pairs);
  if (!rows.length) return null;
  return (
    <div className="stack-tight">
      <h4>Probably the same owner</h4>
      <p className="muted small">
        These entities broadcast from the same IP and the graph embedding places them almost at the same point: they deal with the same
        parties. The platform does not merge them on this alone. Confirm it from the evidence, or ask the provider of the IP.
      </p>
      <DataTable
        caption="Entities that probably belong to the same owner"
        maxHeight={260}
        initialSort={{ key: 'similarity', dir: 'desc' }}
        columns={[
          manyEntities && { key: 'mine', label: 'Entity here', sort: (r) => r.entity_id, render: (r) => r.entity_id },
          { key: 'other', label: 'Other entity', sort: (r) => r.other, render: (r) => <strong>{r.other}</strong> },
          { key: 'wallet', label: 'Its riskiest wallet', render: (r) => <EntityLink type="wallet" id={r.top_wallet} level={r.risk_level} onSelect={onSelect} head={8} tail={6} copy={false} /> },
          { key: 'risk', label: 'Risk', sort: (r) => r.risk_score, render: (r) => <RiskBadge score={r.risk_score} level={r.risk_level} compact /> },
          { key: 'ip', label: 'Shared IP', sort: (r) => r.ip, render: (r) => <IpLink ip={r.ip} onSelect={onSelect} /> },
          { key: 'crowd', label: 'Entities on it', className: 'num', title: 'How many entities broadcast from this IP: the fewer, the more it means', sort: (r) => r.entities_on_ip, render: (r) => fmtInt(r.entities_on_ip) },
          { key: 'similarity', label: 'Similarity', className: 'num', title: 'Cosine similarity of the two graph embeddings (1 = same position)', sort: (r) => r.similarity, render: (r) => fmtNum(r.similarity, 3) },
        ].filter(Boolean)}
        rows={rows}
        rowKey={(r) => `${r.entity_id}-${r.other}`}
        onRowClick={(r) => r.top_wallet && onSelect({ type: 'wallet', id: String(r.top_wallet) })}
      />
    </div>
  );
}

/** Listening ports with how often each was used; anything but the Bitcoin port is highlighted. */
export function PortChips({ ports }) {
  const list = asArray(ports);
  if (!list.length) return null;
  return (
    <ul className="chip-row" aria-label="Ports used">
      <li className="muted small" aria-hidden="true">Ports used</li>
      {list.map((p) => {
        const standard = isStandardPort(p.port);
        return (
          <li
            key={p.port}
            className={`chip chip-small${standard ? '' : ' chip-warn'}`}
            title={standard ? 'Standard Bitcoin port' : Number(p.port) > 0 ? 'Non-standard port' : 'Port not recorded'}
          >
            <code>{Number(p.port) > 0 ? `:${p.port}` : 'unknown'}</code> × {p.count}
          </li>
        );
      })}
    </ul>
  );
}

/** Detected structures a lead is part of; `withRole` adds what the wallet does inside each one. */
export function PatternList({ patterns, onSelect, withRole = false, emptyText = 'Not part of any detected structure.' }) {
  const list = asArray(patterns).map((p) => (typeof p === 'string' ? { type: p } : p)).filter(Boolean);
  if (!list.length) return <p className="muted small">{emptyText}</p>;
  const withId = list.filter((p) => p.pattern_id !== undefined && p.pattern_id !== null);
  const typeOnly = list.filter((p) => p.pattern_id === undefined || p.pattern_id === null);
  return (
    <>
      {withId.length > 0 && (
        <DataTable
          caption="Detected structures"
          maxHeight={320}
          columns={[
            { key: 'type', label: 'Type', sort: (p) => p.type, render: (p) => <span className="chip chip-small">{patternLabel(p.type)}</span> },
            withRole && { key: 'role', label: 'Role of this wallet', sort: (p) => p.role, render: (p) => (p.role ? roleLabel(p.role) : '—') },
            { key: 'strength', label: 'Strength', className: 'num', sort: (p) => p.strength, render: (p) => fmtPct(p.strength) },
            { key: 'summary', label: 'Summary', render: (p) => <span className="reason-cell" title={p.summary}>{p.summary || '—'}</span> },
          ].filter(Boolean)}
          rows={withId}
          rowKey={(p, i) => `${p.pattern_id}-${p.role || ''}-${i}`}
          onRowClick={(p) => onSelect({ type: 'pattern', id: String(p.pattern_id), data: p })}
        />
      )}
      {typeOnly.length > 0 && (
        <div className="chip-row">
          {typeOnly.map((p, i) => <span key={`${p.type}-${i}`} className="chip chip-small">{patternLabel(p.type)}</span>)}
        </div>
      )}
    </>
  );
}
