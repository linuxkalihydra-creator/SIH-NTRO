/** Structure and community views. Neither has a detail endpoint, so the object is looked up in the
 * list of its kind, or taken from the selection (the row that was clicked). */

import { useState } from 'react';
import { getClusters, getPatterns } from '../../api/client.js';
import useApi from '../../lib/useApi.js';
import {
  asArray,
  fmtBtc,
  fmtInt,
  fmtMinutes,
  fmtPct,
  fmtScore,
  fmtTime,
  isNum,
  levelFromScore,
  patternLabel,
  plural,
  roleLabel,
} from '../../lib/format.js';
import { ApiState, EntityLink, RiskBadge, StatusBox } from '../common.jsx';
import DataTable from '../DataTable.jsx';
import { EvidenceTabs, GraphSection, Header, KeyValues, Section } from './parts.jsx';

function useResolved(selection, lead, fetchList, datasetId, refresh, kind, match) {
  const fromLead = asArray(lead?.data).find(match);
  const provided = selection.data && match(selection.data) ? selection.data : null;
  const needFetch = !provided && !fromLead && lead?.status !== 'loading';
  const list = useApi(needFetch ? `${kind}|${datasetId}|${refresh}` : null, (signal) => fetchList(signal));
  const found = fromLead || provided || asArray(list.data).find(match) || null;
  return { found, list, needFetch };
}

function IdList({ ids, type, onSelect, empty }) {
  const list = asArray(ids);
  if (!list.length) return <p className="muted small">{empty}</p>;
  return (
    <ul className="link-list columns">
      {list.map((id) => <li key={id}><EntityLink type={type} id={id} onSelect={onSelect} head={10} tail={6} /></li>)}
    </ul>
  );
}

/** What a detector measured, in the words of the interface: key -> [name, how to show the value, what it means]. */
const DETAILS = {
  hops: ['Hops', fmtInt],
  start_value: ['Enters the chain', fmtBtc],
  peeled_value: ['Peeled off on the way', fmtBtc],
  end_value: ['Left at the end', fmtBtc],
  recipients: ['Recipients of the peels', fmtInt],
  median_gap_minutes: ['Median time per hop', fmtMinutes],
  branches: ['Branches', fmtInt],
  converged_branches: ['Branches that reconverge', fmtInt],
  value_reaching_sink: ['Value that arrives there', fmtPct],
  duration_hours: ['Start to end', (hours) => fmtMinutes(hours * 60)],
  events: ['Payments forwarded', fmtInt],
  receipts: ['Payments received', fmtInt],
  median_minutes: ['Median time held', fmtMinutes],
  median_forward_ratio: ['Share passed on', fmtPct],
  collector_feeders: ['Addresses that forward there', fmtInt],
  inputs: ['Inputs', fmtInt],
  outputs: ['Outputs', fmtInt],
  equal_outputs: ['Outputs of equal size', fmtInt],
  denomination: ['Size of each', fmtBtc],
  equal_value_share: ['Their share of the value', fmtPct, 'Value in the equal outputs, out of everything the transaction pays'],
};
const DETAIL_WALLETS = { sink: 'Branches reconverge on', collector: 'Forwards to' };

function structureDetails(details, onSelect) {
  const measured = Object.keys(DETAILS)
    .filter((key) => isNum(details[key]))
    .map((key) => [DETAILS[key][0], DETAILS[key][1](details[key]), DETAILS[key][2]]);
  const wallets = Object.keys(DETAIL_WALLETS)
    .filter((key) => details[key])
    .map((key) => [DETAIL_WALLETS[key], <EntityLink key={key} type="wallet" id={details[key]} onSelect={onSelect} copy={false} />]);
  return [...measured, ...wallets];
}

function Resolving({ state, what }) {
  if (state.found) return null;
  if (state.list.status === 'error') return <ApiState result={state.list} operation={`Loading ${what.toLowerCase()}`} />;
  if (state.needFetch && state.list.status === 'success') {
    return (
      <StatusBox kind="empty" title={`${what} not found`}>
        It is not part of the current analysis. More traffic, or other seeds, can change what is found.
      </StatusBox>
    );
  }
  return <StatusBox kind="loading" title={`Loading ${what.toLowerCase()}…`} />;
}

// Wallets that carry the structure come first, recipients last.
const ROLE_ORDER = [
  'layering_source', 'chain_hop', 'pass_through', 'layering_intermediate', 'coinjoin_input', 'layering_sink',
  'chain_exit', 'layering_exit', 'layering_change', 'pass_through_change', 'coinjoin_change', 'coinjoin_output',
  'peel_recipient', 'pass_through_recipient',
];
const roleRank = (role) => {
  const index = ROLE_ORDER.indexOf(role);
  return index < 0 ? ROLE_ORDER.length : index;
};

function PatternWallets({ pattern, onSelect, seedSet }) {
  const roles = pattern.roles && typeof pattern.roles === 'object' ? pattern.roles : {};
  const rows = asArray(pattern.wallets).map((wallet) => ({ wallet: String(wallet), role: roles[wallet] || '' }));
  if (!rows.length) return <p className="muted small">No wallets are recorded for this structure.</p>;
  return (
    <DataTable
      caption="Wallets in this structure and what each one does"
      maxHeight={340}
      initialSort={{ key: 'role', dir: 'asc' }}
      columns={[
        {
          key: 'wallet',
          label: 'Wallet',
          sort: (r) => r.wallet,
          render: (r) => (
            <span className="id-cell">
              <EntityLink type="wallet" id={r.wallet} onSelect={onSelect} head={12} tail={8} />
              {seedSet?.has(r.wallet) && <span className="seed-tag">seed</span>}
            </span>
          ),
        },
        { key: 'role', label: 'Role in the structure', sort: (r) => roleRank(r.role), defaultDir: 'asc', render: (r) => (r.role ? roleLabel(r.role) : '—') },
      ]}
      rows={rows}
      rowKey={(r) => r.wallet}
      onRowClick={(r) => onSelect({ type: 'wallet', id: r.wallet })}
    />
  );
}

export function PatternView({ datasetId, selection, refresh, onSelect, patternsLead, seedSet, view, onViewChange }) {
  const state = useResolved(
    selection,
    patternsLead,
    (signal) => getPatterns(datasetId, {}, signal),
    datasetId,
    refresh,
    'patterns',
    (p) => String(p?.pattern_id) === String(selection.id),
  );
  const p = state.found;
  if (!p) return <Resolving state={state} what="Structure" />;

  return (
    <>
      <Header
        kind={patternLabel(p.type)}
        id={String(p.pattern_id)}
        chips={(
          <>
            <span className="chip chip-small" title="How closely the structure matches the textbook shape, and how fast it moved">Strength {fmtPct(p.strength)}</span>
            {isNum(p.total_value) && <span className="chip chip-small chip-muted">{fmtBtc(p.total_value)} moved</span>}
            {p.start_time && <span className="chip chip-small chip-muted">{fmtTime(p.start_time)} to {fmtTime(p.end_time)} UTC</span>}
          </>
        )}
      >
        {p.summary && <p className="inv-summary">{p.summary}</p>}
      </Header>
      <Section title="Structure details">
        <KeyValues
          items={[
            ['Wallets', fmtInt(asArray(p.wallets).length)],
            ['Transactions', fmtInt(asArray(p.transactions).length)],
            ...structureDetails(p.details || {}, onSelect),
          ]}
        />
      </Section>
      <GraphSection datasetId={datasetId} focusType="pattern" focusId={String(p.pattern_id)} refresh={refresh} onSelect={onSelect} view={view} onViewChange={onViewChange} />
      <EvidenceTabs
        active={view?.evidence}
        onChange={(tab) => onViewChange?.({ evidence: tab })}
        tabs={[
          { id: 'wallets', label: 'Wallets and roles', count: asArray(p.wallets).length, render: () => <PatternWallets pattern={p} onSelect={onSelect} seedSet={seedSet} /> },
          { id: 'transactions', label: 'Transactions', count: asArray(p.transactions).length, render: () => <IdList ids={p.transactions} type="transaction" onSelect={onSelect} empty="No transactions are recorded for this structure." /> },
        ]}
      />
    </>
  );
}

export function CommunityView({ datasetId, selection, refresh, onSelect, communitiesLead, seedSet, view, onViewChange }) {
  // Communities are numbered afresh by every analysis, so the one that was opened is followed by its riskiest wallet.
  const [anchor, setAnchor] = useState(selection.data?.top_wallets?.[0]?.wallet_id ?? null);
  const state = useResolved(
    selection,
    communitiesLead,
    (signal) => getClusters(datasetId, signal),
    datasetId,
    refresh,
    'clusters',
    (c) => (anchor ? asArray(c?.top_wallets).some((w) => w.wallet_id === anchor) : String(c?.cluster_id) === String(selection.id)),
  );
  const c = state.found;
  if (c && !anchor && asArray(c.top_wallets).length) setAnchor(c.top_wallets[0].wallet_id);
  if (!c) return <Resolving state={state} what="Community" />;
  const topWallets = asArray(c.top_wallets);
  const patternCounts = Object.entries(c.pattern_counts || {}).sort((a, b) => b[1] - a[1]);
  const unassigned = Number(c.cluster_id) === -1;

  return (
    <>
      <Header
        kind="Community"
        name={c.label || `Community ${c.cluster_id}`}
        score={c.max_risk}
        level={levelFromScore(c.max_risk)}
        chips={(
          <>
            <span className="chip chip-small chip-muted">Highest wallet risk</span>
            <span className="chip chip-small">Average risk {fmtScore(c.avg_risk)}</span>
            {c.flagged_count > 0 && <span className="chip chip-small chip-bad">{fmtInt(c.flagged_count)} HIGH or CRITICAL</span>}
          </>
        )}
      >
        <p className="muted small">
          {unassigned
            ? 'Services, entities that deal with nobody but services, and entities that fit no community.'
            : 'Entities that deal with each other more than with the rest of the network, found by clustering graph embeddings of the payments between them. Risk plays no part in it, so a community full of flagged wallets supports the leads independently. Services and CoinJoins are left out, because they connect everybody.'}
        </p>
      </Header>
      <Section title="Community profile">
        <KeyValues
          items={[
            ['Wallets', fmtInt(c.wallet_count)],
            ['Entities', fmtInt(c.entity_count)],
            ['Average risk', fmtScore(c.avg_risk)],
            ['Highest risk', fmtScore(c.max_risk)],
            ['Flagged wallets', fmtInt(c.flagged_count)],
          ]}
        />
      </Section>
      <GraphSection datasetId={datasetId} focusType="cluster" focusId={String(c.cluster_id)} refresh={refresh} onSelect={onSelect} view={view} onViewChange={onViewChange} />
      <EvidenceTabs
        active={view?.evidence}
        onChange={(tab) => onViewChange?.({ evidence: tab })}
        tabs={[
          {
            id: 'wallets',
            label: 'Riskiest wallets',
            render: () => (topWallets.length ? (
              <>
                <DataTable
                  caption="Riskiest wallets in this community"
                  initialSort={{ key: 'risk', dir: 'desc' }}
                  columns={[
                    {
                      key: 'wallet',
                      label: 'Wallet',
                      sort: (w) => w.wallet_id,
                      render: (w) => (
                        <span className="id-cell">
                          <EntityLink type="wallet" id={w.wallet_id} level={w.risk_level} onSelect={onSelect} head={12} tail={8} />
                          {seedSet?.has(String(w.wallet_id)) && <span className="seed-tag">seed</span>}
                        </span>
                      ),
                    },
                    { key: 'risk', label: 'Risk', sort: (w) => w.risk_score, render: (w) => <RiskBadge score={w.risk_score} level={w.risk_level} compact /> },
                  ]}
                  rows={topWallets}
                  rowKey={(w) => String(w.wallet_id)}
                  onRowClick={(w) => onSelect({ type: 'wallet', id: String(w.wallet_id) })}
                />
                {c.wallet_count > topWallets.length && <p className="muted small">The {fmtInt(topWallets.length)} riskiest of {plural(c.wallet_count, 'wallet')}.</p>}
              </>
            ) : <p className="muted small">No wallets are listed for this community.</p>),
          },
          {
            id: 'patterns',
            label: 'Structures',
            render: () => (patternCounts.length ? (
              <>
                <p className="muted small">Wallets of this community inside each kind of detected structure.</p>
                <KeyValues items={patternCounts.map(([type, n]) => [patternLabel(type), fmtInt(n)])} />
              </>
            ) : <p className="muted small">No detected structure involves this community.</p>),
          },
        ]}
      />
    </>
  );
}
