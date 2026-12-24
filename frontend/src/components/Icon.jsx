/** Line icons drawn on a 16-unit grid. Inline, so no glyph depends on the fonts of the machine. */

const SHAPES = {
  copy: <><rect x="5.5" y="5.5" width="8" height="8" rx="1.5" /><path d="M10.5 3.3v-.05a.75.75 0 0 0-.75-.75h-6.5a.75.75 0 0 0-.75.75v6.5c0 .41.34.75.75.75h.05" /></>,
  check: <path d="m3 8.5 3.2 3.2L13 4.8" />,
  close: <path d="m4 4 8 8M12 4l-8 8" />,
  down: <path d="m4.5 6.5 3.5 3.5 3.5-3.5" />,
  right: <path d="M6.5 4.5 10 8l-3.5 3.5" />,
  arrow: <path d="M1 8h13M10.5 4.8 14 8l-3.5 3.2" />,
  back: <path d="M7 4 3 8l4 4M3.4 8H13" />,
  dots: <path d="M3.5 8h.01M8 8h.01M12.5 8h.01" strokeWidth="2.4" />,
  download: <path d="M8 2.5v7M5 6.8 8 9.8l3-3M3 13h10" />,
  upload: <path d="M8 10.3v-7M5 6l3-3 3 3M2.8 10v2.2c0 .5.4.8.9.8h8.6c.5 0 .9-.3.9-.8V10" />,
  print: <path d="M4.5 6V2.5h7V6M4.5 11.5h-1a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v3.5a1 1 0 0 1-1 1h-1M4.5 9.5h7v4h-7z" />,
  sort: <path d="m5 6.5 3-3 3 3M5 9.5l3 3 3-3" />,
  asc: <path d="m4.5 9.5 3.5-3.5 3.5 3.5" />,
  desc: <path d="m4.5 6.5 3.5 3.5 3.5-3.5" />,
  flag: <path d="M4 14V2.8M4 3.2h7.6L10 6l1.6 2.8H4" />,
  circle: <circle cx="8" cy="8" r="4.2" />,
};

export default function Icon({ name, size = 16, className = '' }) {
  return (
    <svg
      className={`icon ${className}`.trim()}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {SHAPES[name]}
    </svg>
  );
}

/**
 * The mark of the platform, in the shapes of its link graph: an IP address (diamond)
 * tied to a flagged wallet (circle). Same drawing as public/favicon.svg.
 */
export function Mark({ size = 28 }) {
  return (
    <svg className="brand-mark" width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="7" className="mark-ground" />
      <path d="M11.5 20.5 20 12" className="mark-line" />
      <path d="m10.2 15.6 6.2 6.2-6.2 6.2L4 21.8z" transform="translate(0 -1)" className="mark-ip" />
      <circle cx="21.5" cy="10.5" r="5.2" className="mark-wallet" />
    </svg>
  );
}
