/** Where the traffic came from and when it happened. */

import { useMemo, useState } from 'react';
import { Collapsible, Segmented } from './common.jsx';
import Timeline from './charts/Timeline.jsx';
import RankedBars from './charts/RankedBars.jsx';
import WorldMap from './charts/WorldMap.jsx';
import { asArray, countryName, fmtInt, fmtPct, isNum, plural, rankBy } from '../lib/format.js';

const VISIBLE_ROWS = 10;
/** What the map and the lists count. */
const MEASURES = [
  { value: 'flagged', label: 'HIGH or CRITICAL' },
  { value: 'transactions', label: 'All transactions' },
];

/** `total` is how many origins exist in all; the backend lists those with the most flagged transactions. */
function OriginCard({ title, hint, rows, measure, total, noun, nameHeader, emptyText, onPick }) {
  const [all, setAll] = useState(false);
  const sorted = rankBy(rows, measure);
  const shown = all ? sorted : sorted.slice(0, VISIBLE_ROWS);
  // Counting flagged transactions, a listed origin without any means that none is missing from the list.
  const complete = Number(total) <= rows.length || (measure === 'flagged' && sorted.length < rows.length);
  return (
    <figure className="chart-card">
      <figcaption>
        {title}
        <span className="muted">{hint}</span>
      </figcaption>
      <RankedBars rows={shown} measure={measure} nameHeader={nameHeader} emptyText={emptyText} onPick={onPick} />
      {sorted.length > VISIBLE_ROWS && (
        <button type="button" className="link-button chart-more" onClick={() => setAll((value) => !value)} aria-expanded={all}>
          {all ? 'Show fewer' : `Show all ${sorted.length}`}
        </button>
      )}
      {!complete && (
        <p className="muted small chart-note">
          The {fmtInt(rows.length)} {noun} with the most HIGH or CRITICAL transactions, of {fmtInt(total)} in all.
        </p>
      )}
    </figure>
  );
}

export default function ActivitySection({ overview, open, onToggle, onPick }) {
  const timeline = asArray(overview.timeline);
  const geography = overview.geography || {};
  const network = overview.network || {};
  const stats = overview.stats || {};

  const countries = useMemo(() => asArray(geography.countries).map((row) => {
    const name = countryName(row.country);
    return { key: row.country, name, detail: name !== row.country ? row.country : '', transactions: row.transactions, flagged: row.flagged };
  }), [geography.countries]);
  const networks = useMemo(() => asArray(geography.asns).map((row) => ({
    key: String(row.asn),
    name: row.as_org || `AS${row.asn}`,
    detail: row.as_org ? `AS${row.asn}` : '',
    transactions: row.transactions,
    flagged: row.flagged,
  })), [geography.asns]);

  const hasIps = Number(stats.ips) > 0;
  const [chosen, setChosen] = useState(null);
  const measure = chosen ?? (countries.some((row) => row.flagged > 0) ? 'flagged' : 'transactions');
  const flaggedTotal = timeline.reduce((acc, bucket) => acc + (bucket.flagged || 0), 0);
  const hint = [
    timeline.length ? `${plural(flaggedTotal, 'transaction')} at HIGH or CRITICAL` : null,
    hasIps && isNum(network.attributed_share) ? `${fmtPct(network.attributed_share)} tied to the IP they came from` : null,
    hasIps ? null : 'no source IPs recorded',
  ].filter(Boolean).join(', ');
  const hasNetwork = Number(stats.observations) > 0 && (countries.length > 0 || networks.length > 0 || Number(network.attributed_transactions) > 0);
  const noOriginText = hasIps
    ? 'No transaction could be tied to an origin IP: every first sighting came from a relay node.'
    : 'The dataset records no source IPs, so origins are unknown.';
  // All IPs of the capture are loaded, since the country is matched in the page.
  const pickIps = (text) => onPick('ips', { level: '', limit: 5000 }, { q: text });

  return (
    <Collapsible id="activity" title="Origin and activity" hint={hint} open={open} onToggle={onToggle}>
      {countries.length > 0 && (
        <div className="row gap wrap">
          <span className="field-label">Count</span>
          <Segmented label="Transactions the map and the lists count" options={MEASURES} value={measure} onChange={setChosen} />
        </div>
      )}
      {hasNetwork && (
        <p className="reading">
          <strong>{fmtInt(network.multi_observed_transactions)}</strong> transactions were seen from several IPs, so timing shows which one announced them first.{' '}
          <strong>{fmtInt(network.attributed_transactions)}</strong> of {fmtInt(stats.transactions)} could be tied to the IP they came from, with a mean confidence
          of <strong>{isNum(network.mean_origin_confidence) ? fmtPct(network.mean_origin_confidence) : '—'}</strong>.{' '}
          <strong>{fmtInt(network.relay_nodes)}</strong> IPs mostly pass on the transactions of others; what is first seen there is not counted as theirs.
        </p>
      )}
      <div className="activity-grid">
        {countries.length > 0 && (
          <figure className="chart-card">
            <figcaption>
              {measure === 'flagged' ? 'Where HIGH or CRITICAL transactions came from' : 'Where transactions came from'}
              <span className="muted">by the country of the IP</span>
            </figcaption>
            <WorldMap countries={countries} measure={measure} onPick={(country) => pickIps(country.name)} />
          </figure>
        )}
        {(countries.length > 0 || !hasNetwork) && (
          <OriginCard
            title="Origin countries"
            hint="click one to list its IPs"
            rows={countries}
            measure={measure}
            total={geography.country_count}
            noun="countries"
            nameHeader="Country"
            emptyText={noOriginText}
            onPick={(row) => pickIps(row.name)}
          />
        )}
        <figure className="chart-card">
          <figcaption>
            Transactions over time
            <span className="muted">UTC</span>
          </figcaption>
          <Timeline data={timeline} />
        </figure>
        <OriginCard
          title="Origin networks"
          hint="by autonomous system"
          rows={networks}
          measure={measure}
          total={geography.asn_count}
          noun="networks"
          nameHeader="Network"
          emptyText={noOriginText}
          onPick={(row) => pickIps(`AS${row.key}`)}
        />
      </div>
      {hasNetwork && (
        <p className="muted small">
          A country or network is where the announcing IP address is registered. Behind a VPN, a Tor exit or a hosting provider the person can be somewhere else.
        </p>
      )}
    </Collapsible>
  );
}
