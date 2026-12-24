/** What a new user sees before there is any data: what the program does, three ways to begin, and what a file must hold. */

import FileFields from './FileFields.jsx';

function Way({ title, action, children }) {
  return (
    <section className="start-way">
      <h2>{title}</h2>
      <p>{children}</p>
      {action}
    </section>
  );
}

export default function Start({ onExample, onUpload, onMonitor, busy, readOnly, isPublic }) {
  return (
    <div className="panel start">
      <h1>Open a capture of Bitcoin traffic to begin</h1>
      <p className="start-lead">
        The analysis ties each transaction to the IP address that first announced it, groups addresses by owner, and ranks the
        wallets worth investigating with the reasons for each.{!isPublic && ' Nothing leaves this computer.'}
      </p>
      <div className="start-ways">
        <Way
          title="Try the example"
          action={<button type="button" className="btn btn-primary" onClick={onExample} disabled={busy || readOnly}>Analyse the example</button>}
        >
          10,000 synthetic transactions of ordinary users, exchanges and merchants. Two ransomware groups and a darknet vendor hide among them.
        </Way>
        <Way title="Use your own file" action={<button type="button" className="btn" onClick={onUpload} disabled={busy}>Upload dataset</button>}>
          CSV, TSV, JSON, JSON Lines or XML, plain or gzip-compressed. One row per sighting; a transaction seen from several IPs may take several rows.
        </Way>
        <Way title="Watch a folder" action={<button type="button" className="btn" onClick={onMonitor} disabled={busy || readOnly}>Monitor</button>}>
          Every file that arrives in a folder on this computer is analysed as it comes in. New findings raise an alert.
        </Way>
      </div>
      <h2>Fields it reads</h2>
      <FileFields />
    </div>
  );
}
