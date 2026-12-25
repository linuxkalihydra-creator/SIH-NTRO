import { useRef, useState } from 'react';
import { parseIds } from '../lib/format.js';
import { CopyButton, Drawer } from './common.jsx';
import Icon from './Icon.jsx';

export default function SeedsDrawer({ seeds, analysed, busy, readOnly, unknownSeeds, onApply, onClose, onSelectWallet }) {
  const [draft, setDraft] = useState(() => [...seeds]);
  const [text, setText] = useState('');
  const [fileError, setFileError] = useState(null);
  const fileRef = useRef(null);

  const addIds = (ids) => setDraft((current) => [...new Set([...current, ...ids])]);
  const pasted = parseIds(text);
  const changed = draft.length !== seeds.length || draft.some((id, i) => id !== seeds[i]);
  const unknown = new Set(unknownSeeds);

  const loadFile = async (file) => {
    setFileError(null);
    try {
      const content = await file.text();
      const ids = parseIds(content).filter((id) => !/^(wallet(_id)?|address|id|seed(_wallet)?s?)$/i.test(id));
      if (!ids.length) setFileError(`No wallet ids found in ${file.name}.`);
      addIds(ids);
    } catch {
      setFileError(`Could not read ${file.name}.`);
    }
  };

  const apply = async () => {
    const ok = await onApply(draft);
    if (ok) setText('');
  };

  return (
    <Drawer id="seeds-title" title="Known illicit wallets (seeds)" onClose={onClose} focus={readOnly ? 'button' : 'textarea'}>
        <p className="muted small">
          Wallets you already know to be illicit. Their money is traced forward in time, and every score is computed again. Leads are found without seeds too.
        </p>
        {!analysed && (
          <p className="note small">This dataset has not been analysed yet. The seeds are used when you run the analysis.</p>
        )}

        {readOnly ? <p className="note small">The seeds cannot be changed in this view-only demo.</p> : (
          <>
            <label className="field-label" htmlFor="seed-input">Add wallet ids (one per line or comma separated)</label>
            <textarea
              id="seed-input"
              rows={4}
              value={text}
              onChange={(event) => setText(event.target.value)}
              placeholder="bc1q…&#10;1A1zP1…"
              spellCheck={false}
            />
            <div className="row gap wrap">
              <button type="button" className="btn btn-small" disabled={!pasted.length} onClick={() => { addIds(pasted); setText(''); }}>
                Add {pasted.length || ''} id{pasted.length === 1 ? '' : 's'}
              </button>
              <input
                ref={fileRef}
                type="file"
                accept=".txt,.csv,text/plain,text/csv"
                className="sr-only"
                tabIndex={-1}
                aria-hidden="true"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = '';
                  if (file) loadFile(file);
                }}
              />
              <button type="button" className="btn btn-small" onClick={() => fileRef.current?.click()}>Load a file</button>
              {draft.length > 0 && (
                <button type="button" className="btn btn-small" onClick={() => setDraft([])}>Clear all</button>
              )}
            </div>
            {fileError && <p className="error-text small">{fileError}</p>}
          </>
        )}

        <h3 className="drawer-subhead">{readOnly ? 'Seeds in use' : 'Seeds to apply'} ({draft.length})</h3>
        {draft.length === 0 ? (
          <p className="muted small">No seed wallets. Leads then rest on unusual behaviour, detected structures and network evidence alone.</p>
        ) : (
          <ul className="seed-list">
            {draft.map((id) => (
              <li key={id} className={unknown.has(id) ? 'unknown' : undefined}>
                <button type="button" className="entity-link" onClick={() => onSelectWallet(id)} title={`Investigate ${id}`}>
                  <code>{id}</code>
                </button>
                {unknown.has(id) && <span className="chip chip-warn chip-small">not in dataset</span>}
                <CopyButton text={id} />
                {!readOnly && <button type="button" className="icon-button" onClick={() => setDraft((c) => c.filter((s) => s !== id))} aria-label={`Remove seed ${id}`}><Icon name="close" size={14} /></button>}
              </li>
            ))}
          </ul>
        )}

        {unknownSeeds.length > 0 && (
          <div className="note small" role="status">
            <strong>{unknownSeeds.length} unknown seed(s)</strong> were not found in the dataset and have no effect:
            <ul className="plain-list">
              {unknownSeeds.map((id) => <li key={id}><code>{id}</code></li>)}
            </ul>
          </div>
        )}

        <div className="drawer-foot">
          <button type="button" className="btn" onClick={onClose}>Close</button>
          {!readOnly && (
            <button type="button" className="btn btn-primary" onClick={apply} disabled={busy || !changed}>
              {busy ? 'Working…' : analysed ? 'Apply seeds' : 'Save for the analysis'}
            </button>
          )}
        </div>
    </Drawer>
  );
}
