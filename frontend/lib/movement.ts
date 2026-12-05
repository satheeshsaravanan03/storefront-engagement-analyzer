/* Shop-to-shop pictures built from the journeys the backend already saved.
   A journey is the shops one person entered, in order. Peeks and short visits are not steps.
   Only the next shop counts: Shop 1 → Shop 2 → Shop 3 is two movements, not a jump from 1 to 3. */

export interface Flow {
  from: string;
  to: string;
  ids: number[];
  count: number;
}

export interface VisitorPath {
  id: number;
  places: string[];
}

export function movementOf(journeys: { places: string[]; person_ids: number[] }[]): {
  flows: Flow[];
  paths: VisitorPath[];
} {
  const seen = new Set<number>();
  const paths: VisitorPath[] = [];
  for (const journey of journeys) {
    if (journey.places.length === 0) continue;
    for (const id of journey.person_ids) {
      if (seen.has(id)) continue;
      seen.add(id);
      paths.push({ id, places: journey.places });
    }
  }
  paths.sort((a, b) => a.id - b.id);

  const grouped = new Map<string, Flow>();
  for (const path of paths) {
    for (let i = 0; i < path.places.length - 1; i++) {
      const from = path.places[i];
      const to = path.places[i + 1];
      if (from === to) continue;
      const key = `${from}\0${to}`;
      const row = grouped.get(key) ?? { from, to, ids: [], count: 0 };
      if (!row.ids.includes(path.id)) row.ids.push(path.id);
      row.count = row.ids.length;
      grouped.set(key, row);
    }
  }
  return { flows: [...grouped.values()].filter(flow => flow.count > 0), paths };
}

export interface SankeyNode {
  name: string;
  x: number;
  y: number;
  w: number;
  h: number;
  side: 'from' | 'to';
}

export interface SankeyLink {
  from: string;
  to: string;
  count: number;
  ids: number[];
  d: string;
  labelX: number;
  labelY: number;
  label: string;
}

export interface SankeyLayout {
  width: number;
  height: number;
  nodeW: number;
  nodes: SankeyNode[];
  links: SankeyLink[];
}

const NODE_GAP = 12;
const LINK_GAP = 4;
const PAD_Y = 6;
const MIN_NODE = 34;

const ribbon = (x0: number, y0a: number, y0b: number, x1: number, y1a: number, y1b: number) => {
  const dx = Math.max((x1 - x0) * 0.45, 24);
  const n = (v: number) => Math.round(v * 10) / 10;
  return [
    `M ${n(x0)} ${n(y0a)}`,
    `C ${n(x0 + dx)} ${n(y0a)}, ${n(x1 - dx)} ${n(y1a)}, ${n(x1)} ${n(y1a)}`,
    `L ${n(x1)} ${n(y1b)}`,
    `C ${n(x1 - dx)} ${n(y1b)}, ${n(x0 + dx)} ${n(y0b)}, ${n(x0)} ${n(y0b)}`,
    'Z',
  ].join(' ');
};

/* Left column is the shop they left. Right column is the shop they entered next.
   The same shop can sit on both sides, so Shop 1 → Shop 2 and Shop 2 → Shop 1 stay apart. */
export function layoutSankey(flows: Flow[], shopOrder: string[], width: number): SankeyLayout {
  const rankOf = new Map(shopOrder.map((name, i) => [name, i]));
  const rank = (name: string) => rankOf.get(name) ?? shopOrder.length;
  const byShop = (a: string, b: string) => rank(a) - rank(b) || a.localeCompare(b);

  const sources = [...new Set(flows.map(flow => flow.from))].sort(byShop);
  const targets = [...new Set(flows.map(flow => flow.to))].sort(byShop);
  const outgoing = new Map<string, Flow[]>(sources.map(name => [name, []]));
  const incoming = new Map<string, Flow[]>(targets.map(name => [name, []]));
  for (const flow of [...flows].sort((a, b) => byShop(a.from, b.from) || byShop(a.to, b.to))) {
    outgoing.get(flow.from)?.push(flow);
    incoming.get(flow.to)?.push(flow);
  }
  for (const links of incoming.values()) links.sort((a, b) => byShop(a.from, b.from));

  const busiest = Math.max(
    1,
    ...[...outgoing.values()].map(links => links.reduce((sum, flow) => sum + flow.count, 0)),
    ...[...incoming.values()].map(links => links.reduce((sum, flow) => sum + flow.count, 0)),
  );
  const scale = Math.max(8, Math.min(26, 200 / busiest));
  const thick = (count: number) => count * scale;
  const nodeW = width < 480 ? 96 : 132;
  const chartW = Math.max(width, nodeW * 2 + 96);

  const place = (names: string[], groups: Map<string, Flow[]>) => {
    let y = PAD_Y;
    const nodes: { name: string; y: number; h: number; bands: { flow: Flow; y0: number; y1: number }[] }[] = [];
    for (const name of names) {
      const links = groups.get(name) ?? [];
      const stackH = links.reduce((sum, flow) => sum + thick(flow.count), 0) + Math.max(0, links.length - 1) * LINK_GAP;
      const h = Math.max(MIN_NODE, stackH);
      let cursor = y + (h - stackH) / 2;
      const bands = links.map(flow => {
        const y0 = cursor;
        const y1 = cursor + thick(flow.count);
        cursor = y1 + LINK_GAP;
        return { flow, y0, y1 };
      });
      nodes.push({ name, y, h, bands });
      y += h + NODE_GAP;
    }
    return { nodes, bottom: names.length ? y - NODE_GAP : PAD_Y };
  };

  const left = place(sources, outgoing);
  const right = place(targets, incoming);
  const x0 = 0;
  const x1 = chartW - nodeW;
  const gap = x1 - (x0 + nodeW);
  const arrived = new Map<string, { y0: number; y1: number }>();
  for (const node of right.nodes) {
    for (const band of node.bands) arrived.set(`${band.flow.from}\0${band.flow.to}`, band);
  }

  const links: SankeyLink[] = [];
  for (const node of left.nodes) {
    let lastLabel = -Infinity;
    for (const band of node.bands) {
      const dest = arrived.get(`${band.flow.from}\0${band.flow.to}`);
      if (!dest) continue;
      const count = band.flow.count;
      let labelY = (band.y0 + band.y1) / 2;
      if (labelY < lastLabel + 20) labelY = lastLabel + 20;
      lastLabel = labelY;
      links.push({
        from: band.flow.from,
        to: band.flow.to,
        count,
        ids: band.flow.ids,
        d: ribbon(x0 + nodeW, band.y0, band.y1, x1, dest.y0, dest.y1),
        labelX: x0 + nodeW + 8,
        labelY,
        label: gap > 108 ? `${count} ${count === 1 ? 'visitor' : 'visitors'}` : String(count),
      });
    }
  }

  const height = Math.max(left.bottom, right.bottom, MIN_NODE) + PAD_Y;
  return {
    width: chartW,
    height,
    nodeW,
    nodes: [
      ...left.nodes.map(node => ({ name: node.name, x: x0, y: node.y, w: nodeW, h: node.h, side: 'from' as const })),
      ...right.nodes.map(node => ({ name: node.name, x: x1, y: node.y, w: nodeW, h: node.h, side: 'to' as const })),
    ],
    links,
  };
}
