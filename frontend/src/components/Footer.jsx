import { fmtDay } from '../lib/format.js';

/** What the results are (and are not), what this installation runs with, and who made it. */
export default function Footer({ overview, health }) {
  const made = overview?.provenance || {};
  const editions = [made.geoip?.country, made.geoip?.asn].filter(Boolean);
  const dbip = editions.some((item) => String(item.name).includes('DB-IP'));
  const built = [...new Set(editions.map((item) => item.built).filter(Boolean))].map(fmtDay).join(' and ');
  const system = health.data || {};
  return (
    <footer className="page-end">
      <div className="footer">
        <p>Leads are a starting point for an investigation. They do not prove identity, ownership or a crime.</p>
        <p>
          Version {made.version || system.version || 'unknown'}, {system.read_only ? 'view-only demo' : system.public ? 'public demo, unlocked in this browser' : 'running offline'}.
          {editions.length > 0 && <> Locations from {dbip ? 'DB-IP Lite' : editions.map((item) => item.name).join(' and ')}{built && `, edition of ${built}`}.</>}
          {dbip && <> <a href="https://db-ip.com" rel="noreferrer">IP Geolocation by DB-IP</a>.</>}
          {health.status === 'success' && (system.graph_available
            ? <> Graphs are also stored in Neo4j.</>
            : <> The optional Neo4j database is not connected; nothing here depends on it.</>)}
          {' '}Licences: <a href="./assets/licenses.txt">software</a>, <a href="./assets/licenses-fonts.txt">fonts</a>.
        </p>
      </div>
      <p className="credits">Made by <strong>Team Utkarsh</strong> <span>(SIH 2025 Winners in NTRO Problem Statement)</span></p>
      <div className="flag-band" aria-hidden="true" />
    </footer>
  );
}
