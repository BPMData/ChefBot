import { useEffect, useState } from 'react';

type Point = [number, number];
type Bounds = [number, number, number, number];
type Region = {
  id: string;
  label: string;
  color: string;
  bbox: Bounds;
  center: Point;
  polygons: Point[][];
  label_pos: Point;
  callout?: { pos: Point; anchor: Point; label: string };
};
type Level = { id: string; any_id?: string; regions: Region[]; background: Point[][]; inset_boxes?: Bounds[] };

const levels = import.meta.glob<Level>(['../../src/chefbot/maps/*.json', '!../../src/chefbot/maps/globe.json'], {
  import: 'default',
});

export const regionColors: Record<string, string> = {
  coral: '#ea946d',
  amber: '#e9bf64',
  teal: '#70b9ae',
  blue: '#86acdd',
  purple: '#b99acb',
  green: '#94bd83',
  pink: '#da98b2',
  cyan: '#83c4da',
  orange: '#e6a965',
  indigo: '#a4a8da',
  lime: '#b2c785',
};

export function useMapLevel(id: string) {
  const [loaded, setLoaded] = useState<{ id: string; data: Level | null }>();
  useEffect(() => {
    let active = true;
    const load = levels['../../src/chefbot/maps/' + id + '.json'];
    async function read() {
      try {
        const data = await load();
        if (active) setLoaded({ id, data });
      } catch {
        if (active) setLoaded({ id, data: null });
      }
    }
    void read();
    return () => {
      active = false;
    };
  }, [id]);
  return loaded?.id === id ? loaded.data : undefined;
}

function outline(polygons: Point[][]) {
  return polygons.map((ring) => 'M' + ring.map((point) => point.join(',')).join('L') + 'Z').join('');
}

function viewBox([x0, y0, x1, y1]: Bounds, pad: number) {
  return [x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad].join(' ');
}

export function RegionIcon({ level, id }: { level?: Level | null; id: string }) {
  const region = level?.regions.find((item) => item.id === id);
  if (!region) return null;
  return (
    <svg className="region-icon" viewBox={viewBox(region.bbox, 1)} aria-hidden="true">
      <path d={outline(region.polygons)} fill={regionColors[region.color]} />
    </svg>
  );
}

export function CuisineMap({ levelId, regionId, label }: { levelId: string; regionId: string; label: string }) {
  const parent = useMapLevel(levelId);
  const region = parent?.regions.find((item) => item.id === regionId);
  // A layer with no outline on its parent's map (Native American in the US) shows its own map, all of it lit.
  const own = useMapLevel(parent && !region ? regionId : '');
  const level = region ? parent : own;
  const picked = region ? [region] : (own?.regions ?? []);
  if (!level || !picked.length) return null;
  const bounds: Bounds = [Infinity, Infinity, -Infinity, -Infinity];
  for (const ring of [...level.background, ...level.regions.flatMap((region) => region.polygons)]) {
    for (const [x, y] of ring) {
      bounds[0] = Math.min(bounds[0], x);
      bounds[1] = Math.min(bounds[1], y);
      bounds[2] = Math.max(bounds[2], x);
      bounds[3] = Math.max(bounds[3], y);
    }
  }
  const tiny = picked.filter(({ bbox }) => bbox[2] - bbox[0] < 15 || bbox[3] - bbox[1] < 15);
  return (
    <svg className="cuisine-map" viewBox={viewBox(bounds, 9)} role="img" aria-label={label + ' region highlighted'}>
      {level.inset_boxes?.map(([x, y, x1, y1]) => (
        <rect key={x + ',' + y} x={x} y={y} width={x1 - x} height={y1 - y} fill="none" stroke="var(--border)" rx="2" />
      ))}
      <path className="map-land" d={outline(level.background)} />
      {level.regions.map((region) => (
        <path className="map-land" key={region.id} d={outline(region.polygons)} />
      ))}
      <path className="map-pick" d={outline(picked.flatMap((item) => item.polygons))} />
      {tiny.map(({ id, center }) => (
        <circle key={id} cx={center[0]} cy={center[1]} r="4" className="map-pick" />
      ))}
    </svg>
  );
}
