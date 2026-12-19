#!/usr/bin/env python3
"""Publish Superbus 43 (Holon–Sheba) from official GTFS trip, stop and shape data."""
import csv
import io
import json
import math
import sys
import tempfile
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

URL = 'https://gtfs.mot.gov.il/gtfsfiles/israel-public-transportation.zip'
OUT = Path('driver/82/routes/43')
OPERATOR = 'סופרבוס'
# Full-length Gush Dan route: stop codes identify each direction unambiguously.
TERMINALS = {
    ('31881', '31738'): 'outbound',  # Holon to Sheba
    ('38160', '37012'): 'inbound',   # Sheba to Holon
}

def rows(z, name):
    with z.open(name) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding='utf-8-sig', newline=''))

def distance(a, b):
    return math.hypot((a[0]-b[0])*111000, (a[1]-b[1])*95000)

def project_stop(stop, shape):
    """Return distance and forward segment progress using Driver's projection."""
    lat, lon = stop['lat'], stop['lon']
    lon_scale = 111195 * math.cos(math.radians(lat))
    best = (math.inf, 0)
    for i, (a, b) in enumerate(zip(shape, shape[1:])):
        x, y = (lon-a[1])*lon_scale, (lat-a[0])*111195
        dx, dy = (b[1]-a[1])*lon_scale, (b[0]-a[0])*111195
        den = dx*dx + dy*dy
        t = max(0, min(1, (x*dx+y*dy)/den)) if den else 0
        best = min(best, (math.hypot(x-t*dx, y-t*dy), i+t))
    return best


def build(source):
    with zipfile.ZipFile(source) as z:
        feed_date = '%04d-%02d-%02d' % z.getinfo('routes.txt').date_time[:3]
        agencies = {r['agency_id']: r['agency_name'] for r in rows(z, 'agency.txt')}
        routes = {r['route_id'] for r in rows(z, 'routes.txt')
                  if r.get('route_short_name', '').strip() == '43'
                  and OPERATOR in agencies.get(r.get('agency_id'), '')}
        if not routes:
            raise ValueError('Superbus route 43 not found')
        trips = {r['trip_id']: r for r in rows(z, 'trips.txt')
                 if r.get('route_id') in routes and r.get('shape_id')}
        trip_stops = defaultdict(list)
        for r in rows(z, 'stop_times.txt'):
            if r['trip_id'] in trips:
                trip_stops[r['trip_id']].append((int(r['stop_sequence']), r['stop_id']))
        stop_ids = {sid for values in trip_stops.values() for _, sid in values}
        stops = {r['stop_id']: r for r in rows(z, 'stops.txt') if r['stop_id'] in stop_ids}
        groups = defaultdict(list)
        for tid, values in trip_stops.items():
            seq = tuple(sid for _, sid in sorted(values))
            if len(seq) < 20 or any(sid not in stops for sid in seq):
                continue
            key = TERMINALS.get((stops[seq[0]].get('stop_code', '').strip(),
                                 stops[seq[-1]].get('stop_code', '').strip()))
            if key:
                groups[key].append((tid, seq))
        if set(groups) != {'outbound', 'inbound'}:
            raise ValueError('Both full Holon–Sheba directions not found; review terminal codes')
        selected = {}
        for direction, candidates in groups.items():
            # Match a real shape to the most common complete stop sequence.
            seq, count = Counter(seq for _, seq in candidates).most_common(1)[0]
            tid_list = [tid for tid, pattern in candidates if pattern == seq]
            shape_id = Counter(trips[tid]['shape_id'] for tid in tid_list).most_common(1)[0][0]
            tid = next(t for t in tid_list if trips[t]['shape_id'] == shape_id)
            selected[direction] = (seq, shape_id, count, trips[tid]['route_id'])
        wanted = {v[1] for v in selected.values()}
        geometry = defaultdict(list)
        for r in rows(z, 'shapes.txt'):
            if r['shape_id'] in wanted:
                geometry[r['shape_id']].append((int(r['shape_pt_sequence']),
                    float(r['shape_pt_lat']), float(r['shape_pt_lon'])))
        packages = {}
        for direction, (seq, shape_id, count, gtfs_id) in selected.items():
            shape = [[lat, lon] for _, lat, lon in sorted(geometry[shape_id])]
            points = [{'code': stops[sid]['stop_code'].strip(), 'name': stops[sid]['stop_name'],
                       'lat': float(stops[sid]['stop_lat']), 'lon': float(stops[sid]['stop_lon'])}
                      for sid in seq]
            if len(shape) < 10 or any(not p['code'] or not p['name'] for p in points):
                raise ValueError(f'Incomplete GTFS package: {direction}')
            if not all(math.isfinite(v) and abs(v) <= lim
                       for a in shape + [[p['lat'], p['lon']] for p in points]
                       for v, lim in zip(a, [90, 180])):
                raise ValueError(f'Invalid coordinates: {direction}')
            if distance(shape[0], (points[0]['lat'], points[0]['lon'])) > 1500 or distance(shape[-1], (points[-1]['lat'], points[-1]['lon'])) > 1500:
                raise ValueError(f'Shape and terminal mismatch: {direction}')
            matches = [project_stop(p, shape) for p in points]
            if max(m[0] for m in matches) > 70:
                raise ValueError(f'Stop more than 70 m from the shape: {direction}')
            if any(b[1] < a[1] for a, b in zip(matches, matches[1:])):
                raise ValueError(f'Stops do not progress along the shape: {direction}')
            title = '43 · ' + points[0]['name'] + ' → ' + points[-1]['name']
            packages[direction] = {'route_id': '43', 'operator': OPERATOR, 'direction': direction,
                'approved': True, 'source': URL, 'gtfs_feed_date': feed_date,
                'gtfs_route_id': gtfs_id, 'shape_id': shape_id,
                'title': title, 'stops': points, 'geometry': shape}
            print(direction, gtfs_id, len(points), 'stops', len(shape), 'shape points', count, 'trips')
        return packages

def publish(packages):
    # Do not replace either direction unless both have been extracted and validated.
    OUT.mkdir(parents=True, exist_ok=True)
    for direction, pkg in packages.items():
        target = OUT / (direction + '.json')
        tmp = target.with_suffix('.tmp')
        tmp.write_text(json.dumps(pkg, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
        tmp.replace(target)

def main():
    if len(sys.argv) > 1:
        packages = build(sys.argv[1])
    else:
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'gtfs.zip'
            urllib.request.urlretrieve(URL, source)
            packages = build(source)
    publish(packages)

if __name__ == '__main__':
    main()
