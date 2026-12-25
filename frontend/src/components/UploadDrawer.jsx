import { useEffect, useRef, useState } from 'react';
import { DATASET_ACCEPT, uploadProblem } from '../api/client.js';
import FileFields from './FileFields.jsx';
import Icon from './Icon.jsx';
import { Drawer } from './common.jsx';

/** On a public address, adding a dataset takes the key of the owner. Once it was right, the drawer shows the file chooser instead. */
function OwnerKey({ onUnlock }) {
  const [text, setText] = useState('');
  const [checking, setChecking] = useState(false);
  const [problem, setProblem] = useState('');
  const submit = async (event) => {
    event.preventDefault();
    if (checking || !text.trim()) return;
    setChecking(true);
    setProblem('');
    setProblem(await onUnlock(text));
    setChecking(false);
  };
  return (
    <form className="owner-key" onSubmit={submit}>
      <p>Everybody with this address can look at the results. Adding a dataset takes the owner key, once in each browser.</p>
      <label className="field-label" htmlFor="owner-key">Owner key</label>
      <input
        id="owner-key"
        type="password"
        autoComplete="current-password"
        value={text}
        onChange={(event) => setText(event.target.value)}
        aria-invalid={Boolean(problem)}
        aria-describedby="owner-key-hint"
      />
      <p id="owner-key-hint" className="muted small">The part after “key=” in the owner link. You can also paste the whole link.</p>
      {problem && <p className="error-text" role="alert">{problem}</p>}
      <button type="submit" className="btn btn-primary" disabled={checking || !text.trim()}>{checking ? 'Checking…' : 'Unlock uploads'}</button>
    </form>
  );
}

function FileChooser({ maxMb, onUpload }) {
  const inputRef = useRef(null);
  const [over, setOver] = useState(false);
  const [problem, setProblem] = useState('');
  const take = (files) => {
    if (!files.length) return;
    const found = files.length > 1 ? 'Add one file at a time.' : uploadProblem(files[0], maxMb);
    setProblem(found);
    if (!found) onUpload(files[0]);
  };

  // The whole window takes the file: one that is dropped beside the box would otherwise replace the page.
  const takeRef = useRef(take);
  useEffect(() => { takeRef.current = take; });
  useEffect(() => {
    const hasFile = (event) => Boolean(event.dataTransfer?.types.includes('Files'));
    const onOver = (event) => { if (hasFile(event)) { event.preventDefault(); setOver(true); } };
    const onLeave = (event) => { if (!event.relatedTarget) setOver(false); };
    const onDrop = (event) => { if (hasFile(event)) { event.preventDefault(); setOver(false); takeRef.current([...event.dataTransfer.files]); } };
    window.addEventListener('dragover', onOver);
    window.addEventListener('dragleave', onLeave);
    window.addEventListener('drop', onDrop);
    return () => {
      window.removeEventListener('dragover', onOver);
      window.removeEventListener('dragleave', onLeave);
      window.removeEventListener('drop', onDrop);
    };
  }, []);

  return (
    <>
      <div className={`drop-zone${over ? ' over' : ''}`}>
        <Icon name="upload" size={28} />
        <p>Drop a file here, or</p>
        <button type="button" className="btn btn-primary" autoFocus onClick={() => inputRef.current?.click()}>Choose a file</button>
        <input
          ref={inputRef}
          type="file"
          accept={DATASET_ACCEPT}
          className="sr-only"
          tabIndex={-1}
          aria-hidden="true"
          onChange={(event) => {
            const files = [...event.target.files];
            event.target.value = '';
            take(files);
          }}
        />
        <p className="muted small">CSV, TSV, JSON, JSON Lines or XML, plain or as .gz{maxMb ? `, up to ${maxMb >= 1024 ? `${maxMb / 1024} GB` : `${maxMb} MB`}` : ''}</p>
      </div>
      {problem && <p className="error-text" role="alert">{problem}</p>}
    </>
  );
}

/** Adding a dataset: drop or choose a file, with what it must hold next to it. */
export default function UploadDrawer({ service, onUnlock, onUpload, onClose }) {
  return (
    <Drawer id="upload-title" title="Upload a dataset" onClose={onClose} focus="input:not([type=file]), button">
      {service.read_only ? <OwnerKey onUnlock={onUnlock} /> : <FileChooser maxMb={service.max_upload_mb} onUpload={onUpload} />}
      {service.public && !service.read_only && (
        <p className="note small">Everybody with the address of this demo can see what you upload. Do not add real case data.</p>
      )}
      <h3 className="drawer-subhead">Fields it reads, one row per sighting</h3>
      <FileFields />
    </Drawer>
  );
}
