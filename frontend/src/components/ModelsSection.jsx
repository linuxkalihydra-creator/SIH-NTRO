/** Every model behind the scores, grouped by what it is for, and how well detection did when labels exist. */

import { Collapsible } from './common.jsx';
import { asArray, fmtInt, fmtPct, fmtSeconds, isNum, patternLabel } from '../lib/format.js';

const FAMILIES = [
  ['anomaly detection', 'Anomaly detection', 'Unsupervised detectors that learn what normal behaviour looks like; each runs on actors and on transactions.'],
  ['entity clustering', 'Entity resolution', 'From addresses to owners (entities), to operators (actors), to trading communities.'],
  ['pattern detection', 'Structure detection', 'Searches of the transaction flow for the shapes that laundering leaves behind.'],
  ['network correlation', 'Network correlation', 'Ties each transaction to the IP that most likely created it.'],
  ['risk propagation', 'Risk propagation', 'Carries evidence along the flow of funds and across shared infrastructure.'],
  ['risk scoring', 'Risk scoring', 'Fuses the anomaly, structure, taint and network signals into one explainable score.'],
];

const STAGES = { ingest: 'reading the file', enrich: 'locating the IPs', analyse: 'the analysis', graph: 'writing to Neo4j', outputs: 'writing the exports', save: 'storing the results' };

/** What a habit says in this capture, where it is not rare enough to count in full (weight from 0 to 1). */
const weightText = (weight) => (weight === 0 ? 'too common here to be evidence' : `common here, so counted at ${fmtPct(weight)}`);

function KeyFigures({ items }) {
  const rows = items.filter((item) => item && item[1] !== null && item[1] !== undefined);
  if (!rows.length) return null;
  return (
    <dl className="facts">
      {rows.map(([label, value, title]) => (
        <div key={label} title={title}><dt>{label}</dt><dd>{value}</dd></div>
      ))}
    </dl>
  );
}

/** A family's models; detectors that run at several levels get one row with a column per level. */
function ModelTable({ models, caption }) {
  const names = [...new Set(models.map((model) => model.name))];
  const levels = [...new Set(models.map((model) => model.level))];
  const pivot = names.length < models.length && levels.length > 1;
  return (
    <div className="table-wrap">
      <table className="data-table model-table">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">Model</th>
            {!pivot && <th scope="col">Works on</th>}
            <th scope="col">What it does</th>
            {pivot
              ? levels.map((level) => <th key={level} scope="col" className="num" title="Rows scored in the top 5% by this detector">Flagged: {level}</th>)
              : <th scope="col" className="num" title="What the model found: groups, structures, attributed or affected items">Found</th>}
          </tr>
        </thead>
        <tbody>
          {pivot ? names.map((name) => {
            const rows = models.filter((model) => model.name === name);
            return (
              <tr key={name}>
                <th scope="row">{name}</th>
                <td>{rows[0].description}</td>
                {levels.map((level) => {
                  const match = rows.find((model) => model.level === level);
                  return <td key={level} className="num">{match ? fmtInt(match.flagged) : '—'}</td>;
                })}
              </tr>
            );
          }) : models.map((model, index) => (
            <tr key={`${model.name}-${index}`}>
              <th scope="row">{model.name || 'Model'}</th>
              <td className="nowrap">{model.level || '—'}</td>
              <td>{model.description || '—'}</td>
              <td className="num">{fmtInt(model.flagged)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Meter({ value }) {
  if (!isNum(value)) return '—';
  return (
    <span className="attr-bar">
      <span className="attr-track" aria-hidden="true"><span className="attr-fill" style={{ width: `${Math.max(0, Math.min(1, value)) * 100}%` }} /></span>
      <span className="attr-value wide">{fmtPct(value, 1)}</span>
    </span>
  );
}

const GROUPS = { illicit: 'illicit', ordinary: 'ordinary', other: 'counts neither way' };

/** What the labels say against what the analysis found: how many labelled transactions lead the investigator to a finding. */
function LabelTable({ rows }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <caption className="sr-only">Labelled transactions, and how many of them lead to a finding</caption>
        <thead>
          <tr>
            <th scope="col">Label in the file</th>
            <th scope="col">Meaning</th>
            <th scope="col" className="num">Transactions</th>
            <th scope="col" className="num" title="The transaction itself is rated HIGH or CRITICAL">Flagged</th>
            <th scope="col" title="The transaction, or a wallet that takes part in it, is rated HIGH or CRITICAL">Lead to a finding</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.label}>
              <th scope="row"><code>{row.label}</code></th>
              <td>{GROUPS[row.group] || row.group}</td>
              <td className="num">{fmtInt(row.transactions)}</td>
              <td className="num">{fmtPct(row.flagged / row.transactions, 1)}</td>
              <td><Meter value={row.reached / row.transactions} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DetectorTable({ detectors }) {
  return (
    <div className="table-wrap">
      <table className="data-table">
        <caption className="sr-only">Precision and recall of each structure detector against the labels</caption>
        <thead>
          <tr>
            <th scope="col">Structure detector</th>
            <th scope="col" title="Share of the detector’s transactions that carry the label">Precision</th>
            <th scope="col" title="Share of the labelled transactions that the detector found">Recall</th>
          </tr>
        </thead>
        <tbody>
          {detectors.map((d) => (
            <tr key={`${d.label}-${d.detector}`}>
              <th scope="row" title={`Compared with the label ${d.label}`}>{patternLabel(d.detector)}</th>
              <td><Meter value={d.precision} /></td>
              <td><Meter value={d.recall} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** "305 of 305 transactions labelled illicit": the figure that sums up the evaluation. */
function reachText(illicit) {
  return `${fmtInt(illicit.reached)} of ${fmtInt(illicit.transactions)} transactions labelled illicit`;
}

function Evaluation({ evaluation }) {
  const { illicit, ordinary } = evaluation;
  const detectors = asArray(evaluation.detectors);
  const labels = asArray(evaluation.labels);
  if (!evaluation.labels_available) {
    return (
      <p className="muted small">
        {evaluation.notes || 'The dataset carries no behaviour labels, so detection quality cannot be measured.'}
        {' '}Upload a dataset with a <code>behavior_type</code> column to see how the findings compare with it.
      </p>
    );
  }
  return (
    <>
      {illicit?.transactions > 0 && (
        <p>
          <strong>{reachText(illicit)}</strong> lead to a finding at HIGH or above: the transaction itself, or a wallet that takes part in it.
          {ordinary?.transactions > 0 && ` So do ${fmtInt(ordinary.reached)} of the ${fmtInt(ordinary.transactions)} ordinary ones (${fmtPct(ordinary.reached / ordinary.transactions, 1)}).`}
        </p>
      )}
      <div className="eval-tables">
        {labels.length > 0 && <LabelTable rows={labels} />}
        {detectors.length > 0 && <DetectorTable detectors={detectors} />}
      </div>
      {evaluation.notes && <p className="muted small">{evaluation.notes}</p>}
    </>
  );
}

export default function ModelsSection({ overview, open, onToggle }) {
  const models = asArray(overview.models);
  const evaluation = overview.evaluation || {};
  const network = overview.network || {};
  const stats = overview.stats || {};
  const links = Object.entries(overview.entity_links || {}).sort((a, b) => b[1] - a[1]);
  const actorLinks = Object.entries(overview.actor_links || {}).sort((a, b) => b[1] - a[1]);
  const known = FAMILIES.map(([key]) => key);
  const families = [
    ...FAMILIES,
    ...[...new Set(models.map((model) => model.family).filter((family) => family && !known.includes(family)))].map((family) => [family, family, '']),
  ].map(([key, title, description]) => ({ key, title, description, models: models.filter((model) => model.family === key) }))
    .filter((family) => family.models.length > 0);
  const orphans = models.filter((model) => !model.family);
  const stages = overview.stage_seconds && typeof overview.stage_seconds === 'object'
    ? Object.entries(overview.stage_seconds).filter(([, seconds]) => isNum(seconds) && seconds >= 0.005)
    : [];

  const hint = [
    `${models.length} model${models.length === 1 ? '' : 's'} in ${families.length} famil${families.length === 1 ? 'y' : 'ies'}`,
    evaluation.illicit?.transactions > 0 ? `${reachText(evaluation.illicit)} lead to a finding` : null,
    !evaluation.labels_available ? 'no labels to test against' : null,
  ].filter(Boolean).join(', ');

  const extras = {
    'entity clustering': (
      <>
        {links.length > 0 && (
          <>
            <h4 className="family-subhead">Address links made, by ownership heuristic</h4>
            <KeyFigures items={links.map(([name, count]) => [name, fmtInt(count)])} />
          </>
        )}
        {actorLinks.length > 0 && (
          <>
            <h4 className="family-subhead">Entities joined into actors, by the two clues that agreed</h4>
            <KeyFigures items={actorLinks.map(([name, count]) => [name, fmtInt(count)])} />
          </>
        )}
        <KeyFigures
          items={[
            ['Multi-address entities', isNum(stats.multi_address_entities) ? fmtInt(stats.multi_address_entities) : null],
            ['CoinJoins kept out of co-spend clustering', isNum(stats.coinjoins_excluded_from_cio) ? fmtInt(stats.coinjoins_excluded_from_cio) : null,
              'Inputs of a CoinJoin belong to different people, so they are never merged into one owner'],
            ['Actors spanning several entities', isNum(stats.multi_entity_actors) ? fmtInt(stats.multi_entity_actors) : null],
            ['Widely shared IPs ignored when linking actors', isNum(network.skipped_shared_ips) ? fmtInt(network.skipped_shared_ips) : null,
              'An IP used by many unrelated entities (a relay, VPN or public node) is not evidence of common operation'],
          ]}
        />
      </>
    ),
    'network correlation': (
      <KeyFigures
        items={[
          ['Network sightings', isNum(network.observations) ? fmtInt(network.observations) : null],
          ['Transactions seen more than once', isNum(network.multi_observed_transactions) ? fmtInt(network.multi_observed_transactions) : null],
          ['Attributed to an origin IP', isNum(network.attributed_transactions)
            ? `${fmtInt(network.attributed_transactions)}${isNum(network.attributed_share) ? ` (${fmtPct(network.attributed_share, 1)})` : ''}` : null],
          ['Origin heard late, recognised by its operator', network.revised_origins > 0 ? fmtInt(network.revised_origins) : null,
            'Somebody else’s relay was logged first, but a later sighting came from an IP the operator of the wallet is known to use'],
          ['Mean origin confidence', isNum(network.mean_origin_confidence) ? fmtPct(network.mean_origin_confidence) : null],
          ['Relay nodes identified', isNum(network.relay_nodes) ? fmtInt(network.relay_nodes) : null,
            'IPs that mostly pass on transactions first seen elsewhere; what they announce first is not attributed'],
          ['Non-standard ports', network.nonstandard_port_share > 0
            ? `${fmtPct(network.nonstandard_port_share, 1)} of transactions${network.ports_count < 1 ? ` (${weightText(network.ports_count)})` : ''}` : null,
            'Evidence only as far as they are the exception: in full up to a quarter of the capture, not at all from a half on'],
          ['Rotation across networks', network.rotation_counts < 1 ? weightText(network.rotation_counts) : null,
            'Evidence only as far as it is the exception among the operators who broadcast often enough to show it'],
        ]}
      />
    ),
    'risk scoring': (
      <KeyFigures
        items={[
          ['CRITICAL', 'score 80 or more'],
          ['HIGH', '60 to 79'],
          ['MEDIUM', '35 to 59'],
          ['LOW', 'below 35'],
        ]}
      />
    ),
  };

  return (
    <Collapsible id="models" title="Models and evaluation" hint={hint} open={open} onToggle={onToggle}>
      {models.length === 0 ? (
        <p className="muted small">No model information was stored with this analysis.</p>
      ) : (
        <div className="model-families">
          {families.map((family) => (
            <section key={family.key} className="model-family">
              <h3>{family.title} <span className="count-pill">{family.models.length}</span></h3>
              {family.description && <p className="muted small">{family.description}</p>}
              <ModelTable models={family.models} caption={`${family.title} models`} />
              {extras[family.key]}
            </section>
          ))}
          {orphans.length > 0 && (
            <section className="model-family">
              <h3>Other models</h3>
              <ModelTable models={orphans} caption="Other models" />
            </section>
          )}
        </div>
      )}

      <section className="model-family">
        <h3>Evaluation against labels</h3>
        <Evaluation evaluation={evaluation} />
      </section>

      {stages.length > 0 && <p className="muted small">Time taken: {stages.map(([stage, seconds]) => `${STAGES[stage] || stage} ${fmtSeconds(seconds)}`).join(', ')}.</p>}
    </Collapsible>
  );
}
