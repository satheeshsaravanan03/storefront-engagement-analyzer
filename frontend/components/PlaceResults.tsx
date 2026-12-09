'use client';

import { useEffect, useRef, useState } from 'react';
import { ArrowRight, Download, FileText, Info, SlidersHorizontal, Store, Users } from 'lucide-react';
import clsx from 'clsx';
import { PlaceAdjust } from '@/components/PlaceAdjust';
import { SHOW_FRONT } from '@/components/PlaceMarker';
import { SHOP_COLORS } from '@/components/PlaceMarks';
import type { AnalysisResult, PlaceEvent, PlaceEventKind, PlaceRow, PlacesResult, Visitor, VisitorLink } from '@/lib/api';
import { layoutSankey, movementOf, type Flow, type SankeyLayout, type VisitorPath } from '@/lib/movement';

/* A person is V001 when the video was analysed with visitor ids, and #1 on jobs from before them. */
const nameOf = (result: PlacesResult) => {
  const known = new Map((result.visitors ?? []).map(v => [v.id, v]));
  return (id: number) => known.get(id)?.label ?? `#${id}`;
};

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

/* The Events list: one row per thing the analysis saw, in time order. */
const EVENT_LABEL: Record<PlaceEventKind, string> = {
  enter: 'Entered',
  exit: 'Exited',
  peek: 'Peeked in',
  short: 'Short visit',
  stop: 'Attention',
  inside: 'Already inside',
  left: 'Left',
};
const EVENT_BADGE: Record<PlaceEventKind, string> = {
  enter: 'bg-cv-green/15 text-cv-green',
  exit: 'bg-cv-amber/15 text-cv-amber',
  peek: 'bg-cv-border text-cv-sub',
  short: 'bg-cv-border text-cv-sub',
  stop: 'bg-cv-cyan/15 text-cv-cyan',
  inside: 'bg-cv-accent/15 text-cv-accent',
  left: 'bg-cv-amber/15 text-cv-amber',
};
const REASON: Record<string, string> = {
  stay: 'stayed inside',
  vanish: 'went out of view',
  end_of_video: 'video ended first',
  'back out': 'came straight back out',
  'left polygon': 'left the shop area',
  'seen inside': 'first seen inside',
  'came out of the door': 'came out of the door',
  'no entry seen': 'no entry seen',
};

/* People still inside: a confirmed entry (or someone first seen inside) with no later exit. Peeks and short visits are
   not entries. A sighting inside while an entered person is still shown inside is taken to be that person, which the
   tracker lost and found again, as in the backend's summary. */
function insideNow(events: PlaceEvent[]): Record<string, number> {
  const open = new Map<string, Set<number>>();
  const absorbed = new Set<string>();
  for (const e of [...events].sort((a, b) => a.time_s - b.time_s || a.person_id - b.person_id)) {
    if (!['enter', 'exit', 'inside', 'left'].includes(e.event)) continue;
    const who = open.get(e.place) ?? new Set<number>();
    const key = `${e.place}|${e.person_id}`;
    if (e.event === 'enter') who.add(e.person_id);
    else if (e.event === 'exit') who.delete(e.person_id);
    else if (e.event === 'inside') {
      if (who.size > 0) absorbed.add(key);
      else who.add(e.person_id);
    } else if (absorbed.has(key)) {
      const first = who.values().next();
      if (!first.done) who.delete(first.value);
    } else who.delete(e.person_id);
    open.set(e.place, who);
  }
  return Object.fromEntries([...open].map(([shop, who]) => [shop, who.size]));
}

// Brief visit / Already inside / Left, no entry seen: still counted by the backend, hidden in the shop cards for now
const SHOW_EXTRA_COUNTS = false;

/* A small (i) that explains a value. Shown on hover, and on tap/keyboard focus so it also works on phones. */
function InfoTip({ text }: { text: string }) {
  return (
    <span className="relative inline-flex group align-middle">
      <button type="button" aria-label={text}
        className="text-cv-sub/70 hover:text-cv-accent focus:text-cv-accent focus:outline-none rounded-full transition-colors">
        <Info size={13} />
      </button>
      <span role="tooltip"
        className={clsx(
          'pointer-events-none absolute left-1/2 -translate-x-1/2 bottom-full mb-2 z-20 w-60 rounded-lg px-3 py-2',
          'bg-cv-text text-cv-surface text-xs font-sans leading-snug shadow-lg text-left normal-case',
          'opacity-0 invisible group-hover:opacity-100 group-hover:visible group-focus-within:opacity-100 group-focus-within:visible transition-opacity',
        )}>
        {text}
      </span>
    </span>
  );
}

type CardLine = [label: string, value: string | number, tip: string];

/* One card per shop. `inside` is set on the live screen, where someone can still be in a shop. */
export function ShopCards({ rows, inside }: { rows: PlaceRow[]; inside?: Record<string, number> }) {
  return (
    <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
      {rows.map(r => {
        const lines: CardLine[] = [
          // Entries beyond the first per person; the line is shown only when somebody did come back
          ...(r.reentries ? [['Came back again', r.reentries,
            'Extra times someone went in after already visiting this shop. Each visitor is still counted once above.'] as CardLine] : []),
          // Every exit through the door: people seen going in, and people who came out without being seen going in
          ['Walked out', r.exits + (r.left_no_entry ?? 0),
            'People seen leaving the shop through the door, including people who were not seen going in.'],
          ...(inside ? [['Inside now', inside[r.name] ?? 0, 'People in the shop right now: went in and have not come out yet.'] as CardLine] : []),
          // A peek (in and straight back out) and a short visit (left the shop area soon) are shown as one number
          ...(SHOW_EXTRA_COUNTS ? [['Brief visit, not counted', r.peeks + (r.shorts ?? 0),
            'Stepped in and came straight back out. Not counted as a visitor.'] as CardLine] : []),
          // Seen inside the shop without being seen coming in, and the same people going out (older results: left out)
          ...(SHOW_EXTRA_COUNTS && r.already_inside != null ? [
            ['Already inside', r.already_inside, 'Already in the shop when the video started.'],
            ['Left, no entry seen', r.left_no_entry ?? 0, 'Walked out without having been seen going in.'],
          ] as CardLine[] : []),
          // Stopped in the zone outside the door and never went in (an old result has no zone: left out)
          ...(r.attention != null ? [["Stopped outside, didn't enter", r.attention,
            'People who stood still near the door, showing interest, but never went in.'] as CardLine] : []),
          // Front-area values: only shown while the Front button is (SHOW_FRONT in PlaceMarker)
          ...(SHOW_FRONT ? [
            ['Stopped in front', r.stopped ?? 'no front area', 'Stopped inside the marked front area.'],
            ['Passed by', r.passed ?? 'no front area', 'Walked through the front area without stopping.'],
          ] as CardLine[] : []),
          ['Average time inside', r.avg_inside_s != null ? `${r.avg_inside_s}s` : 'no one seen leaving',
            'Average time between going in and walking out. Only people seen both entering and leaving are measured.'],
        ];
        return (
          <div key={r.name} className="glow-border bg-cv-card rounded-2xl p-4">
            <div className="flex items-center gap-2 mb-3">
              <Store size={15} className="text-cv-accent flex-shrink-0" />
              <span className="font-semibold text-cv-text truncate" title={r.name}>{r.name}</span>
            </div>
            <p className="font-display text-4xl text-cv-text">{r.entered}</p>
            <p className="text-cv-sub text-xs font-mono mt-1 mb-3 flex items-center gap-1.5">
              {r.entered === 1 ? 'visitor' : 'visitors'}
              <InfoTip text="Different people who went inside this shop. Someone who comes back again is still one visitor." />
            </p>
            <dl className="space-y-1.5">
              {lines.map(([k, v, tip]) => (
                <div key={k} className="flex items-center justify-between gap-3 text-xs">
                  <dt className="text-cv-sub flex items-center gap-1.5">{k}<InfoTip text={tip} /></dt>
                  <dd className="font-mono text-cv-text text-right">{v}</dd>
                </div>
              ))}
            </dl>
          </div>
        );
      })}
    </div>
  );
}

const shopColor = (name: string, order: string[]) => {
  const at = order.indexOf(name);
  return SHOP_COLORS[(at < 0 ? 0 : at) % SHOP_COLORS.length];
};

const textOn = (hex: string) => {
  const n = Number.parseInt(hex.slice(1), 16);
  const y = (0.2126 * ((n >> 16) & 255) + 0.7152 * ((n >> 8) & 255) + 0.0722 * (n & 255)) / 255;
  return y > 0.62 ? '#1B1D2A' : '#FFFFFF';
};

const clipName = (name: string, width: number) => {
  const max = Math.max(8, Math.floor((width - 16) / 7));
  return name.length > max ? `${name.slice(0, max - 1)}…` : name;
};

/* The diagram is drawn again from the latest snapshot. Nothing is added onto the previous one. */
function SankeyDiagram({ flows, order }: { flows: Flow[]; order: string[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const apply = () => {
      const next = Math.round(el.clientWidth);
      setWidth(current => (Math.abs(current - next) > 1 ? next : current));
    };
    apply();
    const watcher = new ResizeObserver(apply);
    watcher.observe(el);
    return () => watcher.disconnect();
  }, []);
  const layout: SankeyLayout | null = width > 0 ? layoutSankey(flows, order, width) : null;
  const summary = flows.map(flow => `${flow.from} to ${flow.to}, ${flow.count}`).join('. ');
  return (
    <div ref={ref} className="px-4 pt-4 pb-2">
      <div className="flex justify-between text-[11px] font-medium text-cv-sub px-0.5 mb-1">
        <span>From</span>
        <span>Went to</span>
      </div>
      {layout && (
        <svg viewBox={`0 0 ${layout.width} ${layout.height}`} width="100%" role="img"
          aria-label={`Shop movement. ${summary}`} className="block overflow-visible">
          {layout.links.map(link => {
            const color = shopColor(link.from, order);
            const pillW = Math.max(28, link.label.length * 6.4 + 14);
            return (
              <g key={`${link.from}->${link.to}`}>
                <path d={link.d} fill={color} fillOpacity={0.38}>
                  <title>{`${link.from} → ${link.to}: ${link.count} ${link.count === 1 ? 'visitor' : 'visitors'}`}</title>
                </path>
                <g>
                  <rect x={link.labelX} y={link.labelY - 9} width={pillW} height={18} rx={9} fill="#FFFFFF" stroke="#E2E4EE" />
                  <text x={link.labelX + pillW / 2} y={link.labelY + 4} textAnchor="middle" fontSize={11} fill="#1B1D2A" fontFamily="ui-monospace, monospace">
                    {link.label}
                  </text>
                </g>
              </g>
            );
          })}
          {layout.nodes.map(node => {
            const color = shopColor(node.name, order);
            return (
              <g key={`${node.side}:${node.name}`}>
                <title>{node.name}</title>
                <rect x={node.x} y={node.y} width={node.w} height={node.h} rx={10} fill={color} />
                <text x={node.x + node.w / 2} y={node.y + node.h / 2} textAnchor="middle" dominantBaseline="middle"
                  fontSize={12} fontWeight={600} fill={textOn(color)}>
                  {clipName(node.name, node.w)}
                </text>
              </g>
            );
          })}
        </svg>
      )}
      <p className="text-cv-sub text-[11px] mt-2">Thicker lines mean more visitors. Each line is the next shop they entered.</p>
    </div>
  );
}

const JOURNEYS_SHOWN = 6;

function JourneyList({ paths, order, name }: { paths: VisitorPath[]; order: string[]; name: (id: number) => string }) {
  const [open, setOpen] = useState(false);
  const shown = open ? paths : paths.slice(0, JOURNEYS_SHOWN);
  return (
    <div className="border-t border-cv-border px-4 py-4">
      <div className="flex items-center gap-2 mb-3">
        <span className="font-semibold text-cv-text text-sm">Individual Visitor Journeys</span>
        <span className="ml-auto text-cv-sub text-xs font-mono">{paths.length}</span>
      </div>
      <ul className="space-y-2">
        {shown.map(path => (
          <li key={path.id} className="flex items-start gap-3 rounded-xl bg-cv-surface border border-cv-border px-3 py-2.5">
            <span className="font-mono text-sm font-bold text-cv-text w-12 shrink-0 pt-0.5">{name(path.id)}</span>
            <div className="flex flex-wrap items-center gap-1.5 min-w-0">
              {path.places.map((place, index) => {
                const color = shopColor(place, order);
                return (
                  <span key={`${path.id}-${index}`} className="flex items-center gap-1.5">
                    {index > 0 && <ArrowRight size={13} className="text-cv-sub shrink-0" aria-hidden />}
                    <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-medium bg-white border border-cv-border">
                      <span className="w-2 h-2 rounded-full shrink-0" style={{ background: color }} aria-hidden />
                      {place}
                    </span>
                  </span>
                );
              })}
            </div>
          </li>
        ))}
      </ul>
      {paths.length > JOURNEYS_SHOWN && (
        <button type="button" onClick={() => setOpen(value => !value)}
          className="mt-3 text-sm font-medium text-cv-accent hover:text-cv-accentL">
          {open ? 'Show fewer' : `Show all ${paths.length}`}
        </button>
      )}
    </div>
  );
}

/* The flow diagram above the shop-to-shop paths is hidden for now; true shows it again. The path list stays. */
const SHOW_FLOW_DIAGRAM = false;

function MovementSection({ result }: { result: PlacesResult }) {
  const order = result.metrics.places.map(place => place.name);
  const { flows, paths } = movementOf(result.metrics.journeys);
  const name = nameOf(result);
  return (
    <div className="glow-border bg-cv-card rounded-2xl overflow-hidden">
      <div className="px-5 py-3 border-b border-cv-border">
        <span className="font-semibold text-cv-text text-sm">Shop-to-shop movement</span>
      </div>
      {paths.length === 0 ? (
        <p className="px-5 py-6 text-center text-cv-sub text-sm">No shop visits yet.</p>
      ) : (
        <>
          {SHOW_FLOW_DIAGRAM && flows.length > 0 && <SankeyDiagram flows={flows} order={order} />}
          <JourneyList paths={paths} order={order} name={name} />
        </>
      )}
    </div>
  );
}

const swatch = (hex: string | null, what: string) => (
  <span title={hex ? `${what} ${hex}` : `${what} not seen`} className="w-5 h-5 rounded-md border border-cv-border flex-shrink-0"
    style={{ background: hex ?? 'transparent' }} />
);

const linkText = (l: VisitorLink) => {
  const colours = l.appearance != null ? `colours ${Math.round(l.appearance * 100)}% alike` : 'judged by how they moved';
  if (l.kind === 'swap') return `Put back: the tracker swapped them with someone they walked past (${colours})`;
  const how = l.kind === 'door' ? `came back out of the same door after ${mmss(l.gap_s)}` : `out of sight ${l.gap_s.toFixed(1)}s`;
  const where = l.kind === 'gap' && l.motion != null ? `, ${l.motion <= 1 ? 'where they were heading' : 'a little off course'}` : '';
  return `${l.level === 'confirmed' ? 'Joined' : 'Possibly the same'}: ${colours}, ${how}${where}`;
};

function VisitorCard({ v }: { v: Visitor }) {
  return (
    <div className="bg-cv-surface border border-cv-border rounded-xl p-3">
      <div className="flex items-center gap-2">
        <span className="font-mono font-bold text-cv-text text-sm">{v.label}</span>
        {v.uncertain && (
          <span title="This may be the same person as another visitor: the evidence was not clear enough to join them"
            className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-cv-amber/15 text-cv-amber">uncertain</span>
        )}
        <span className="ml-auto flex gap-1.5">{swatch(v.shirt, 'Shirt')}{swatch(v.trousers, 'Trousers')}</span>
      </div>
      <p className="text-cv-sub text-[11px] font-mono mt-1.5">
        {mmss(v.first_s)}–{mmss(v.last_s)} · seen {v.seen_s.toFixed(0)}s
        {v.joined > 0 && ` · ${v.joined + 1} tracks joined`}
      </p>
      {v.links.length > 0 && (
        <details className="mt-1.5">
          <summary className="text-cv-sub text-[11px] cursor-pointer hover:text-cv-text">Why</summary>
          <ul className="mt-1 space-y-0.5">
            {v.links.map(l => (
              <li key={`${l.a}-${l.b}`} className={clsx('text-[11px] leading-snug', l.level === 'confirmed' ? 'text-cv-sub' : 'text-cv-amber')}>
                {linkText(l)}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

/* The people the video was followed through, with the colours they were recognised by. */
function VisitorsCard({ visitors }: { visitors: Visitor[] }) {
  const doubtful = visitors.filter(v => v.uncertain).length;
  return (
    <div className="glow-border bg-cv-card rounded-2xl overflow-hidden">
      <div className="px-5 py-3 border-b border-cv-border flex items-center gap-2 flex-wrap">
        <Users size={15} className="text-cv-accent" />
        <span className="font-semibold text-cv-text text-sm">Visitors</span>
        <span className="text-cv-sub text-xs font-mono ml-auto">
          {visitors.length} {visitors.length === 1 ? 'person' : 'people'}{doubtful > 0 && ` · ${doubtful} uncertain`}
        </span>
      </div>
      {visitors.length === 0 ? (
        <p className="px-5 py-6 text-center text-cv-sub text-sm">No visitors yet.</p>
      ) : (
        <div className="p-4 grid sm:grid-cols-2 lg:grid-cols-3 gap-3 max-h-96 overflow-y-auto">
          {visitors.map(v => <VisitorCard key={v.id} v={v} />)}
        </div>
      )}
    </div>
  );
}

/* Shop cards, movement and visitors. The live screen and the finished result share this order. */
function PlaceBody({ result, inside }: { result: PlacesResult; inside?: Record<string, number> }) {
  return (
    <>
      <ShopCards rows={result.metrics.places} inside={inside} />
      <MovementSection result={result} />
      <VisitorsCard visitors={result.visitors ?? []} />
    </>
  );
}

/* Confirmed results while the video is still being read. The snapshot replaces the previous one. */
export function LivePlacesBoard({ live }: { live: PlacesResult }) {
  return (
    <div className="space-y-4">
      <PlaceBody result={live} inside={insideNow(live.events)} />
    </div>
  );
}

function EventsCard({ result, eventsUrl }: { result: PlacesResult; eventsUrl?: string }) {
  const name = nameOf(result);
  const uncertain = new Set((result.visitors ?? []).filter(v => v.uncertain).map(v => v.id));
  const events = [...result.events].sort((a, b) => a.time_s - b.time_s || a.person_id - b.person_id);
  return (
    <div className="glow-border bg-cv-card rounded-2xl overflow-hidden">
      <div className="px-5 py-3 border-b border-cv-border flex items-center gap-2">
        <FileText size={15} className="text-cv-cyan" />
        <span className="font-semibold text-cv-text text-sm">Events</span>
        {eventsUrl && (
          <a href={eventsUrl} download
            className="ml-auto flex items-center gap-1.5 text-cv-accent hover:text-cv-accentL text-xs font-mono transition-colors">
            <Download size={12} /> place_events.csv
          </a>
        )}
      </div>
      <div className="max-h-96 overflow-auto">
        <table className="w-full text-sm">
          <thead className="sticky top-0 bg-cv-card text-cv-sub text-xs font-mono">
            <tr className="border-b border-cv-border">
              <th className="text-right px-5 py-2 font-normal">Time</th>
              <th className="text-left px-3 py-2 font-normal">Person</th>
              <th className="text-left px-3 py-2 font-normal">Event</th>
              <th className="text-left px-3 py-2 font-normal">Shop</th>
              <th className="text-right px-3 py-2 font-normal">Confidence</th>
              <th className="text-left px-5 py-2 font-normal">Note</th>
            </tr>
          </thead>
          <tbody>
            {events.map((e, i) => (
              <tr key={i} className="border-b border-cv-border/50 text-cv-text">
                <td className="px-5 py-2 text-right font-mono whitespace-nowrap">{e.time_s.toFixed(1)}s</td>
                <td className="px-3 py-2 font-mono whitespace-nowrap">
                  {name(e.person_id)}
                  {uncertain.has(e.person_id) && (
                    <span title="This may be the same person as another visitor"
                      className="ml-1.5 text-[10px] px-1.5 py-0.5 rounded bg-cv-amber/15 text-cv-amber">uncertain</span>
                  )}
                </td>
                <td className="px-3 py-2">
                  <span className={clsx('text-[11px] font-mono px-2 py-0.5 rounded whitespace-nowrap', EVENT_BADGE[e.event])}>
                    {EVENT_LABEL[e.event] ?? e.event}
                  </span>
                </td>
                <td className="px-3 py-2">{e.place}</td>
                <td className={clsx('px-3 py-2 text-right font-mono', e.confidence < 0.7 && 'text-cv-amber')}>{e.confidence.toFixed(2)}</td>
                <td className="px-5 py-2 text-cv-sub text-xs">
                  {e.event === 'stop' && e.duration_s != null ? `stood still ${e.duration_s}s` : (REASON[e.reason] ?? e.reason)}
                  {e.feet_estimated && ' · feet estimated'}
                </td>
              </tr>
            ))}
            {events.length === 0 && (
              <tr><td colSpan={6} className="px-5 py-6 text-center text-cv-sub text-xs font-mono">No events recorded</td></tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* Everything a mall-places job produced. */
export function PlaceResults({ result, eventsUrl, jobId, canAdjust, onChanged }: {
  result: PlacesResult;
  stats?: AnalysisResult['stats'];
  eventsUrl?: string;
  jobId?: string;
  canAdjust?: boolean;       // false for a job saved before the marks could be adjusted
  onChanged?: (updated: AnalysisResult) => void;   // called with the new result after new marks were applied
}) {
  return (
    <div className="space-y-4">
      {jobId && canAdjust && onChanged && (
        <div className="glow-border bg-cv-card rounded-2xl px-5 py-3 flex items-center gap-3 flex-wrap">
          <SlidersHorizontal size={15} className="text-cv-accent flex-shrink-0" />
          <div className="min-w-0">
            <p className="text-cv-text text-sm font-medium">A mark in the wrong place?</p>
            <p className="text-cv-sub text-xs">Move it and get the new result in seconds. The video is not analysed again.</p>
          </div>
          <div className="ml-auto"><PlaceAdjust jobId={jobId} places={result.places} onDone={onChanged} /></div>
        </div>
      )}
      <PlaceBody result={result} />
      <EventsCard result={result} eventsUrl={eventsUrl} />
    </div>
  );
}
