/**
 * Where transactions were first seen from: one circle per country, its area the number of
 * transactions. Counting all of them, the red disc inside a circle is the HIGH or CRITICAL
 * part on the same scale; counting only those, a grey dot marks a country that has none.
 * Circles rather than shaded countries, because shading would make large countries look
 * busier than small ones with more traffic.
 *
 * The map itself is a file of this build (no tile server): Natural Earth in its India
 * point of view, drawn in the Equal Earth projection. The ranked list beside the map
 * gives every figure, so nothing depends on hovering.
 *
 * countries: [{ key, name, transactions, flagged }], key = ISO 3166 alpha-2
 * measure: 'transactions' | 'flagged'
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { fmtInt, fmtPct } from '../../lib/format.js';
import { useWidth } from '../../lib/hooks.js';
import { Segmented, Spinner } from '../common.jsx';
import './charts.css';

const RATIO = 0.44;                 // height of the picture for its width
const LARGEST = 30;                 // radius in px of the busiest country
const LABELS = 7;
const REACH = 14;                   // a pointer this close to a circle still means it

/** Parts of the map (x, y and width in map units; the height follows from RATIO). */
const REGIONS = {
  world: { label: 'World', x: 0, y: -40, width: 10000 },
  europe: { label: 'Europe', x: 4420, y: 300, width: 1800 },
  asia: { label: 'Asia', x: 5950, y: 930, width: 3500 },
};
const REGION_OPTIONS = Object.entries(REGIONS).map(([value, region]) => ({ value, label: region.label, title: `Show ${region.label === 'World' ? 'the whole world' : region.label}` }));

let loading = null;
/** The outlines are 156 kB, so they come as a chunk of their own when the map is first shown. */
const loadWorld = () => {
  loading ??= import('../../assets/world.json').then((module) => module.default);
  return loading;
};

function useWorld() {
  const [world, setWorld] = useState(null);
  useEffect(() => {
    let alive = true;
    loadWorld().then((data) => alive && setWorld(data)).catch(() => alive && setWorld({ failed: true }));
    return () => { alive = false; };
  }, []);
  return world;
}

const overlaps = (a, b) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0;

/** Names for the busiest circles, each on the first side where it covers no other name and no other circle. */
function placeLabels(circles, width, height) {
  const boxes = [];
  const labels = [];
  for (const circle of circles) {
    if (labels.length >= LABELS || !circle.value) break;
    const w = circle.name.length * 6.5 + 2;
    const gap = circle.r + 5;
    const sides = [
      { x: circle.x + gap, y: circle.y, anchor: 'start', x0: circle.x + gap },
      { x: circle.x - gap, y: circle.y, anchor: 'end', x0: circle.x - gap - w },
      { x: circle.x, y: circle.y - gap - 5, anchor: 'middle', x0: circle.x - w / 2 },
      { x: circle.x, y: circle.y + gap + 6, anchor: 'middle', x0: circle.x - w / 2 },
    ];
    const side = sides.map((option) => ({ ...option, box: { x0: option.x0, x1: option.x0 + w, y0: option.y - 8, y1: option.y + 8 } }))
      .find(({ box }) => box.x0 > 2 && box.x1 < width - 2 && box.y0 > 2 && box.y1 < height - 2
        && !boxes.some((other) => overlaps(box, other))
        && !circles.some((other) => other !== circle && overlaps(box, { x0: other.x - other.r, x1: other.x + other.r, y0: other.y - other.r, y1: other.y + other.r })));
    if (!side) continue;
    boxes.push(side.box);
    labels.push({ key: circle.key, name: circle.name, x: side.x, y: side.y, anchor: side.anchor });
  }
  return labels;
}

function Land({ world }) {
  return useMemo(() => (
    <g className="map-land">
      {Object.entries(world.countries).map(([code, country]) => (country.d ? <path key={code} d={country.d} /> : null))}
    </g>
  ), [world]);
}

export default function WorldMap({ countries, measure = 'transactions', onPick }) {
  const world = useWorld();
  const wrapRef = useRef(null);
  const width = useWidth(wrapRef);
  const [region, setRegion] = useState('world');
  const [active, setActive] = useState(null);
  const height = Math.round(width * RATIO);
  const view = REGIONS[region];
  const scale = width / view.width;

  const circles = useMemo(() => {
    if (!world?.countries || !width) return [];
    const most = Math.max(1, ...countries.map((row) => row[measure]));
    const size = LARGEST * Math.min(1, Math.max(0.55, width / 900));
    return countries
      .filter((row) => world.countries[row.key] && row.transactions > 0)
      .map((row) => {
        const place = world.countries[row.key];
        const value = row[measure] || 0;
        return {
          ...row,
          value,
          x: (place.x - view.x) * scale,
          y: (place.y - view.y) * scale,
          r: value > 0 ? Math.max(4, size * Math.sqrt(value / most)) : 3,
          inner: measure === 'transactions' && row.flagged > 0 ? Math.max(2, size * Math.sqrt(row.flagged / most)) : 0,
        };
      })
      .filter((circle) => circle.x > -4 && circle.x < width + 4 && circle.y > -4 && circle.y < height + 4)
      .sort((a, b) => b.value - a.value || b.transactions - a.transactions);
  }, [world, countries, measure, view, width, height, scale]);
  const labels = useMemo(() => placeLabels(circles, width, height), [circles, width, height]);

  if (world?.failed) return <p className="muted small">The map could not be loaded. The list beside it holds the same figures.</p>;

  const index = circles.findIndex((circle) => circle.key === active);
  const current = index >= 0 ? circles[index] : null;

  const near = (event) => {
    const rect = wrapRef.current.getBoundingClientRect();
    const x = event.clientX - rect.left;
    const y = event.clientY - rect.top;
    let best = null;
    for (const circle of circles) {
      const distance = Math.hypot(circle.x - x, circle.y - y);
      // Inside several circles the smallest wins, so one lying on a larger one can be reached.
      const rank = distance <= circle.r ? circle.r : distance <= Math.max(circle.r + 4, REACH) ? 1000 + distance : null;
      if (rank !== null && (!best || rank < best.rank)) best = { key: circle.key, rank };
    }
    return best?.key ?? null;
  };

  const onKeyDown = (event) => {
    if (!circles.length) return;
    const move = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
    if (move) {
      event.preventDefault();
      setActive(circles[(index + move + circles.length) % circles.length].key);
    } else if ((event.key === 'Enter' || event.key === ' ') && current) {
      event.preventDefault();
      onPick?.(current);
    } else if (event.key === 'Escape') {
      setActive(null);
    }
  };

  const tipFlip = current && current.x > width - 210;
  return (
    <div className="map">
      <div className="map-tools">
        <ul className="legend-row" aria-label="Circle colours">
          <li><span className="swatch swatch-round series-flagged" aria-hidden="true" />HIGH or CRITICAL risk</li>
          <li><span className="swatch swatch-round series-all" aria-hidden="true" />{measure === 'flagged' ? 'country without any' : 'all transactions'}</li>
        </ul>
        <Segmented options={REGION_OPTIONS} value={region} onChange={(next) => { setRegion(next); setActive(null); }} label="Part of the world" />
      </div>
      <div
        ref={wrapRef}
        className={`map-stage${current ? ' is-picking' : ''}`}
        style={{ aspectRatio: `1 / ${RATIO}` }}
        tabIndex={0}
        role="group"
        aria-label="Map of origin countries. Use the arrow keys to go through the countries, Enter to list the IP addresses of one."
        onPointerMove={(event) => setActive(near(event))}
        onPointerLeave={() => setActive(null)}
        onFocus={(event) => { if (event.target.matches(':focus-visible')) setActive((value) => value ?? circles[0]?.key ?? null); }}
        onBlur={() => setActive(null)}
        onKeyDown={onKeyDown}
        onClick={(event) => {
          const picked = circles.find((circle) => circle.key === near(event));
          if (picked) onPick?.(picked);
        }}
      >
        {!world && <p className="map-wait"><Spinner label="Loading the map" /></p>}
        {world && width > 0 && (
          <svg width={width} height={height} aria-hidden="true">
            <g transform={`scale(${scale}) translate(${-view.x} ${-view.y})`}><Land world={world} /></g>
            {circles.map((circle) => (
              <g key={circle.key} className={`map-spot${active === circle.key ? ' is-active' : ''}`}>
                <circle className={`map-circle ${measure === 'flagged' && circle.value > 0 ? 'series-flagged' : 'series-all'}`} cx={circle.x} cy={circle.y} r={circle.r} />
                {circle.inner > 0 && <circle className="series-flagged" cx={circle.x} cy={circle.y} r={Math.min(circle.inner, circle.r)} />}
              </g>
            ))}
            {labels.map((label) => (
              <text key={label.key} className="map-label" x={label.x} y={label.y} dy="0.33em" textAnchor={label.anchor}>{label.name}</text>
            ))}
          </svg>
        )}
        {current && (
          <div className={`chart-tip${tipFlip ? ' flip' : ''}`} style={{ left: current.x, top: Math.max(0, Math.min(height - 78, current.y - 20)) }} role="status">
            <p className="chart-tip-head">{current.name}</p>
            <p><span className="line-key series-all" aria-hidden="true" /><strong>{fmtInt(current.transactions)}</strong> transactions first seen here</p>
            <p><span className="line-key series-flagged" aria-hidden="true" /><strong>{fmtInt(current.flagged)}</strong> HIGH or CRITICAL ({fmtPct(current.flagged / current.transactions, 1)})</p>
            <p>Click to list its IP addresses</p>
          </div>
        )}
      </div>
      <p className="muted small">Boundaries as depicted by the Government of India (Natural Earth, public domain).</p>
    </div>
  );
}
