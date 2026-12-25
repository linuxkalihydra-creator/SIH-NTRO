#!/usr/bin/env python3
"""Build the dashboard's world map (frontend/src/assets/world.json) from Natural Earth.

Only needed to change the map; the result is committed. The dashboard draws it as plain
SVG shapes, so no map tiles and no network are needed.

Source: Natural Earth 1:10m countries, **India point-of-view edition** (public domain), which
draws India's boundaries as the Government of India does:
https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_10m_admin_0_countries_ind.geojson

    python3 scripts/build_world_map.py ne_10m_admin_0_countries_ind.geojson

The shapes are projected with Equal Earth (equal-area, so no country looks larger than it is)
and simplified border by border: a border shared by two countries is simplified once, so
neighbours neither overlap nor leave gaps.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

WIDTH = 10000               # map units across 360 degrees; the dashboard scales them
TOLERANCE = 5.0             # how far a simplified border may stray, in map units (0.5 px on a 1,000 px wide map)
MIN_AREA = 260.0            # islands smaller than this are dropped, in square map units (about 1.6 px)
SOUTH = -56.0               # everything further south is Antarctica
A1, A2, A3, A4 = 1.340264, -0.081106, 0.000893, 0.003796
Point = tuple[int, int]


def project(lon: float, lat: float) -> tuple[float, float]:
    """Equal Earth projection (Savric, Patterson, Jenny 2018) in map units, y pointing up."""
    theta = math.asin(math.sqrt(3) / 2 * math.sin(math.radians(lat)))
    square = theta * theta
    x = 2 * math.sqrt(3) * math.radians(lon) * math.cos(theta) / (3 * (9 * A4 * square**4 + 7 * A3 * square**3 + 3 * A2 * square + A1))
    y = theta * (A4 * square**4 + A3 * square**3 + A2 * square + A1)
    scale = WIDTH / (2 * 2 * math.sqrt(3) * math.pi / (3 * A1))
    return x * scale, y * scale


def area(ring: list[Point]) -> float:
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]))) / 2


def simplify(points: list[Point], tolerance: float = TOLERANCE) -> list[Point]:
    """Douglas-Peucker on an open line; both ends stay."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        first, last = stack.pop()
        (x1, y1), (x2, y2) = points[first], points[last]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        worst, at = 0.0, -1
        for index in range(first + 1, last):
            px, py = points[index]
            distance = abs(dy * (px - x1) - dx * (py - y1)) / length if length else math.hypot(px - x1, py - y1)
            if distance > worst:
                worst, at = distance, index
        if worst > tolerance:
            keep[at] = True
            stack += [(first, at), (at, last)]
    return [point for point, kept in zip(points, keep) if kept]


def rings_of(feature: dict) -> list[list[Point]]:
    geometry = feature["geometry"]
    polygons = geometry["coordinates"] if geometry["type"] == "MultiPolygon" else [geometry["coordinates"]]
    rings = []
    for polygon in polygons:
        if max(lat for _, lat, *_ in polygon[0]) < SOUTH:
            continue
        for ring in polygon:
            points: list[Point] = []
            for lon, lat, *_ in ring:
                x, y = project(lon, lat)
                point = (round(x), round(y))
                if not points or points[-1] != point:
                    points.append(point)
            if len(points) > 1 and points[0] == points[-1]:
                points.pop()
            if len(points) >= 3:
                rings.append(points)
    return rings


def build(source: dict) -> dict:
    countries = [(feature["properties"], rings_of(feature)) for feature in source["features"]]
    # A point where borders fork is a junction: it must survive, and the lines between junctions are simplified once.
    neighbours: dict[Point, set[Point]] = defaultdict(set)
    for _, rings in countries:
        for ring in rings:
            for index, point in enumerate(ring):
                neighbours[point].update((ring[index - 1], ring[(index + 1) % len(ring)]))
    done: dict[tuple[Point, ...], list[Point]] = {}

    def line(points: list[Point]) -> list[Point]:
        forward, backward = tuple(points), tuple(reversed(points))
        if forward in done:
            return done[forward]
        if backward in done:
            return list(reversed(done[backward]))
        done[forward] = simplify(points)
        return done[forward]

    def reduce(ring: list[Point]) -> list[Point]:
        corners = [index for index, point in enumerate(ring) if len(neighbours[point]) > 2]
        if len(corners) < 2:  # an island: anchor it at its two most distant points along the outline
            start = corners[0] if corners else min(range(len(ring)), key=ring.__getitem__)
            far = max(range(len(ring)), key=lambda index: math.dist(ring[start], ring[index]))
            corners = sorted({start, far})
        result: list[Point] = []
        for position, first in enumerate(corners):
            last = corners[(position + 1) % len(corners)]
            points = ring[first:last + 1] if last > first else ring[first:] + ring[:last + 1]
            result += line(points)[:-1]
        return result

    top = project(0, 83.7)[1]
    shapes = {}
    for properties, rings in countries:
        code = properties["ISO_A2_EH"]
        if not (len(code) == 2 and code.isalpha()):
            continue
        reduced = sorted((ring for ring in map(reduce, rings) if len(ring) >= 3 and area(ring) >= MIN_AREA), key=area, reverse=True)
        parts = []
        for ring in reduced:
            points = [(x + WIDTH // 2, round(top) - y) for x, y in ring]
            steps = [f"{x2 - x1} {y2 - y1}" for (x1, y1), (x2, y2) in zip(points, points[1:])]
            parts.append(f"M{points[0][0]} {points[0][1]}l{' '.join(steps)}z".replace(" -", "-"))
        x, y = project(properties["LABEL_X"], properties["LABEL_Y"])
        entry = shapes.setdefault(code, {"name": properties["NAME_EN"], "x": round(x) + WIDTH // 2, "y": round(top) - round(y), "d": ""})
        entry["d"] += "".join(parts)
    return {"width": WIDTH, "height": round(top - project(0, SOUTH)[1]), "source": "Natural Earth 1:10m, India point of view (public domain)",
            "countries": dict(sorted(shapes.items()))}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", help="ne_10m_admin_0_countries_ind.geojson")
    parser.add_argument("--output", default="frontend/src/assets/world.json")
    args = parser.parse_args()
    world = build(json.loads(Path(args.source).read_text(encoding="utf-8")))
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(world, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{output}: {len(world['countries'])} countries, {output.stat().st_size / 1000:.0f} kB, {world['width']} x {world['height']}")


if __name__ == "__main__":
    main()
