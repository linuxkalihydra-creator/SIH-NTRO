const FIELDS = [
  ['Seen when and where', ['timestamp', 'src_ip', 'src_port', 'dst_ip', 'dst_port']],
  ['The transaction', ['txid', 'input_addresses', 'input_amounts', 'output_addresses', 'output_amounts']],
  ['If you have them', ['fee', 'script_type', 'geo_country', 'asn', 'behavior_type']],
];

/** What a file must hold. */
export default function FileFields() {
  return (
    <>
      <dl className="file-fields">
        {FIELDS.map(([name, fields]) => (
          <div key={name}>
            <dt>{name}</dt>
            <dd>{fields.map((field) => <code key={field}>{field}</code>)}</dd>
          </div>
        ))}
      </dl>
      <p className="muted small">Other common names for these fields are recognised, and the order of the columns does not matter. Country and network are looked up offline.</p>
    </>
  );
}
