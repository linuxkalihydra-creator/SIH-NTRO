/**
 * What the analysis found, before anything else: how many actors reach HIGH risk, how many
 * of those contain no wallet that was known beforehand, and how the raw sightings of the
 * capture narrow down to them. Every figure that names leads opens that list.
 */

import { Fragment } from 'react';
import Icon from './Icon.jsx';
import { ACTOR_RULE, RISK_LEVELS, asArray, fmtDay, fmtInt, fmtCompact, fmtSeconds, fmtTime, isNum, patternLabel, plural, sumValues } from '../lib/format.js';

const LEAD_ROWS = [
  { tab: 'wallets', label: 'Wallets', key: 'risk_distribution' },
  { tab: 'transactions', label: 'Transactions', key: 'transaction_risk_distribution' },
  { tab: 'actors', label: 'Actors', key: 'actor_risk_distribution' },
  { tab: 'ips', label: 'Origin IPs', key: 'ip_risk_distribution' },
];

const SHORT = { CRITICAL: 'Critical', HIGH: 'High', MEDIUM: 'Medium', LOW: 'Low' };
const PATTERN_NOUN = {
  peeling_chain: ['peeling chain'],
  layering: ['layering structure'],
  rapid_passthrough: ['rapid pass-through'],
  coinjoin: ['CoinJoin'],
};

/**
 * Leads of every kind by risk level. A table, not a bar: LOW outnumbers the rest by
 * orders of magnitude, so any bar would hide exactly the figures that matter.
 */
function RiskTable({ overview, onPick }) {
  const rows = LEAD_ROWS.filter((row) => overview[row.key] && sumValues(overview[row.key]) > 0);
  if (!rows.length) return null;
  return (
    <table className="risk-table">
      <caption className="sr-only">Leads by risk level</caption>
      <thead>
        <tr>
          <th scope="col">Leads</th>
          {RISK_LEVELS.map((level) => (
            <th key={level} scope="col" className="num">
              <span className={`dot risk-dot-${level.toLowerCase()}`} aria-hidden="true" /> {SHORT[level]}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.tab}>
            <th scope="row">
              <button type="button" className="link-button" onClick={() => onPick(row.tab, { level: '' })} title={`Open the ${row.label} list`}>{row.label}</button>
            </th>
            {RISK_LEVELS.map((level) => {
              const count = overview[row.key][level];
              const hot = (level === 'CRITICAL' || level === 'HIGH') && count > 0;
              return (
                <td key={level} className="num">
                  {count > 0 ? (
                    <button
                      type="button"
                      className={`link-button figure${hot ? ' hot' : ''}`}
                      onClick={() => onPick(row.tab, { level })}
                      title={`Show the ${fmtInt(count)} ${level} ${row.label}`}
                    >
                      {fmtInt(count)}
                    </button>
                  ) : <span className="muted">0</span>}
                </td>
              );
            })}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Headline({ flagged, seeds, onPick }) {
  const total = flagged.total || 0;
  const unknown = flagged.without_seed || 0;
  if (!total) {
    return <h1 className="headline">No actor reaches HIGH risk in this capture.</h1>;
  }
  const all = <button type="button" onClick={() => onPick('actors', { level: '' })}>{plural(total, 'actor')}</button>;
  if (!seeds) {
    return (
      <h1 className="headline">
        {all} reach{total === 1 ? 'es' : ''} HIGH risk. No known wallet was supplied, so the analysis found {total === 1 ? 'it' : 'all of them'} by {total === 1 ? 'its' : 'their'} behaviour.
      </h1>
    );
  }
  return (
    <h1 className="headline">
      {all} reach{total === 1 ? 'es' : ''} HIGH risk.{' '}
      {unknown > 0
        ? <><button type="button" onClick={() => onPick('actors', { level: '' }, { hideKnown: true })}>{fmtInt(unknown)} of them</button> contain{unknown === 1 ? 's' : ''} none of the {plural(seeds, 'wallet')} known to be illicit beforehand.</>
        : <>All of them contain a wallet that was known to be illicit beforehand.</>}
    </h1>
  );
}

export default function Findings({ overview, onPick }) {
  const stats = overview.stats || {};
  const flagged = overview.flagged_actors || {
    total: (overview.actor_risk_distribution?.CRITICAL || 0) + (overview.actor_risk_distribution?.HIGH || 0),
    without_seed: 0,
  };
  const seeds = asArray(overview.seeds).length;
  const structures = Object.entries(overview.patterns || {}).filter(([, count]) => count > 0);
  const structureText = structures.map(([type, count]) => plural(count, PATTERN_NOUN[type]?.[0] || patternLabel(type).toLowerCase())).join(', ');
  const period = stats.start_time ? `${fmtDay(stats.start_time)} to ${fmtDay(stats.end_time)}` : '';

  // The way from the raw capture to the leads; each step says what turned the one before into it.
  const steps = [
    {
      key: 'sightings', value: stats.observations, label: 'sightings',
      note: Number(stats.ips) > 0 ? `from ${fmtInt(stats.ips)} IPs in ${plural(stats.countries, 'country', 'countries')}` : 'no source IPs recorded',
      title: 'Rows of network metadata: one per time a transaction was seen being announced',
    },
    { key: 'transactions', value: stats.transactions, label: 'transactions', note: period, title: `First to last transaction (UTC): ${fmtTime(stats.start_time)} to ${fmtTime(stats.end_time)}` },
    { key: 'wallets', value: stats.wallets, label: 'wallets', note: isNum(stats.total_value) ? `${fmtCompact(stats.total_value)} BTC moved` : '', title: 'Distinct Bitcoin addresses' },
    { key: 'entities', value: stats.entities, label: 'entities', note: 'wallets with one owner', title: 'Addresses grouped by the ownership heuristics (common input ownership, change, structure)' },
    { key: 'actors', value: stats.actors, label: 'actors', note: 'entities operated together', title: ACTOR_RULE },
    { key: 'leads', value: flagged.total, label: flagged.total === 1 ? 'lead' : 'leads', note: 'actors at HIGH or CRITICAL', title: 'Actors with a risk of 60 or more', hot: flagged.total > 0 },
  ].filter((step) => isNum(step.value));

  return (
    <section className="findings" aria-label="What the analysis found">
      <div className="findings-main">
        <Headline flagged={flagged} seeds={seeds} onPick={onPick} />
        <ol className="funnel" aria-label="From sightings to leads">
          {steps.map((step, index) => (
            <Fragment key={step.key}>
              {index > 0 && <li className="funnel-arrow" aria-hidden="true"><Icon name="right" size={14} /></li>}
              <li className={`funnel-step${step.hot ? ' hot' : ''}`} title={step.title}>
                <span className="nowrap"><strong>{fmtInt(step.value)}</strong> {step.label}</span>{' '}
                <small>{step.note}</small>
              </li>
            </Fragment>
          ))}
        </ol>
        <p className="findings-meta">
          {structureText && (
            <span>
              <button type="button" className="link-button" onClick={() => onPick('patterns')}>Structures found</button>: {structureText}.
            </span>
          )}
          {overview.analyzed_at && (
            <span>
              Analysed {fmtTime(overview.analyzed_at)} UTC
              {isNum(overview.processing_seconds) && ` in ${fmtSeconds(overview.processing_seconds)}`}.
            </span>
          )}
        </p>
      </div>
      <RiskTable overview={overview} onPick={onPick} />
    </section>
  );
}
