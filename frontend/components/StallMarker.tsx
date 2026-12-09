'use client';

/* The marking editor for open stalls (no door): one customer area per stall, plus staff and ignore areas.
   Separate from PlaceMarker (shops with doors) so the door flow is never affected. Every area is a polygon
   drawn on one frame of the video, stored as fractions of the frame. */

import { useCallback, useEffect, useRef, useState } from 'react';
import { AlertTriangle, Check, Loader2, Maximize2, Minimize2, Plus, Store, Trash2, Undo2, UserX, Users, ZoomIn, ZoomOut } from 'lucide-react';
import clsx from 'clsx';
import type { Point, StallZone, StallZoneKind } from '@/lib/api';
import { SHOP_COLORS } from '@/components/PlaceMarks';

const MAX_POINTS = 32;
const MAX_AREAS = 16;
const MAX_STALLS = 8;
const MIN_AREA = 1e-4;     // the same limits as backend/stalls.py
const MAX_ZOOM = 8;
const CLOSE_PX = 12;       // clicking this near the first corner closes the area

export const STAFF_COLOR = '#9CA3AF';
export const IGNORE_COLOR = '#4B5563';

export function zoneColor(zones: StallZone[], z: StallZone): string {
  if (z.kind === 'staff') return STAFF_COLOR;
  if (z.kind === 'ignore') return IGNORE_COLOR;
  const i = zones.filter(q => q.kind === 'stall').indexOf(z);
  return SHOP_COLORS[Math.max(i, 0) % SHOP_COLORS.length];
}

const KIND_LABEL: Record<StallZoneKind, string> = { stall: 'Stall', staff: 'Staff area', ignore: 'Ignore area' };

function nextName(zones: StallZone[], kind: StallZoneKind): string {
  const used = new Set(zones.map(z => z.name.trim().toLowerCase()));
  let n = zones.filter(z => z.kind === kind).length + 1;
  while (used.has(`${KIND_LABEL[kind]} ${n}`.toLowerCase())) n++;
  return `${KIND_LABEL[kind]} ${n}`;
}

export const newZone = (zones: StallZone[], kind: StallZoneKind): StallZone => ({ kind, name: nextName(zones, kind), area: [] });

const clamp01 = (v: number) => Math.min(1, Math.max(0, v));

function polygonArea(p: Point[]): number {
  let s = 0;
  p.forEach((a, i) => { const b = p[(i + 1) % p.length]; s += a[0] * b[1] - b[0] * a[1]; });
  return Math.abs(s) / 2;
}
function orient(a: Point, b: Point, c: Point) { return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]); }
function crosses(p: Point[]): boolean {
  const n = p.length;
  for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
    if (j === i + 1 || (i === 0 && j === n - 1)) continue;
    const [a, b, c, d] = [p[i], p[(i + 1) % n], p[j], p[(j + 1) % n]];
    if (orient(a, b, c) * orient(a, b, d) < 0 && orient(c, d, a) * orient(c, d, b) < 0) return true;
  }
  return false;
}

/* What is still wrong with an area, or null when it is ready. */
export function zoneProblem(z: StallZone): string | null {
  if (z.area.length < 3) return 'needs at least 3 corners';
  if (polygonArea(z.area) < MIN_AREA) return 'the area is too small';
  if (crosses(z.area)) return 'the outline crosses itself';
  return null;
}

/* The areas to send: a staff or ignore area with no corners yet (offered after a stall, never drawn) is left out. */
export const cleanZones = (zones: StallZone[]): StallZone[] =>
  zones.filter(z => z.kind === 'stall' || z.area.length > 0).map(({ kind, name, area }) => ({ kind, name, area }));

/* What still stops the analysis, said so the user knows which area to fix; null when ready. */
export function stallsProblem(zones: StallZone[]): string | null {
  const use = cleanZones(zones);
  const stalls = use.filter(z => z.kind === 'stall');
  if (!stalls.length) return 'Add a stall and draw its customer area to continue.';
  if (stalls.length > MAX_STALLS) return `Mark at most ${MAX_STALLS} stalls.`;
  const bad = use.find(z => zoneProblem(z) !== null);
  if (bad) return `${bad.name || KIND_LABEL[bad.kind]}: ${zoneProblem(bad)}.`;
  const names = stalls.map(z => z.name.trim().toLowerCase());
  if (new Set(names).size !== names.length) return 'Two stalls have the same name. Give each stall its own name.';
  return null;
}

export const stallsReady = (zones: StallZone[]): boolean => stallsProblem(zones) === null;

/* The areas drawn over a picture of the given size (pixels). */
export function StallZonesSvg({ zones, width, height, active, unit = 1 }: {
  zones: StallZone[]; width: number; height: number; active?: number; unit?: number;
}) {
  return (
    <g>
      {zones.map((z, i) => {
        if (!z.area.length) return null;
        const c = zoneColor(zones, z);
        const pts = z.area.map(([x, y]) => `${x * width},${y * height}`).join(' ');
        const top = z.area.reduce((m, p) => (p[1] < m[1] ? p : m), z.area[0]);
        const closed = z.area.length >= 3;
        return (
          <g key={i} opacity={active === undefined || active === i ? 1 : 0.75}>
            {closed
              ? <polygon points={pts} fill={c} fillOpacity={z.kind === 'stall' ? 0.18 : 0.25} stroke={c}
                  strokeWidth={(active === i ? 2.5 : 1.8) * unit} strokeDasharray={z.kind === 'stall' ? undefined : `${6 * unit} ${4 * unit}`} />
              : <polyline points={pts} fill="none" stroke={c} strokeWidth={2 * unit} />}
            <text x={top[0] * width} y={top[1] * height - 6 * unit} fill="#fff" stroke="rgba(0,0,0,0.65)" strokeWidth={3 * unit}
              paintOrder="stroke" fontSize={12 * unit} fontWeight={600} fontFamily="sans-serif">
              {z.kind === 'stall' ? z.name : z.kind === 'staff' ? 'Staff' : 'Ignored'}
            </text>
          </g>
        );
      })}
    </g>
  );
}

type Drag = { zone: number; idx: number };

export function StallMarker({ source, zones, onChange, busy = null, resetKey = 0 }: {
  source: File | string;
  zones: StallZone[];
  onChange: (z: StallZone[]) => void;
  busy?: string | null;     // a message while the editor is locked (restoring saved areas)
  resetKey?: number;        // goes up when the areas were replaced from outside (restored)
}) {
  const wrapRef = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const frameRef = useRef<HTMLCanvasElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const press = useRef<{ x: number; y: number; vx: number; vy: number; moved: boolean } | null>(null);
  const drag = useRef<Drag | null>(null);
  const history = useRef<StallZone[][]>([]);

  const [url, setUrl] = useState<string | null>(null);
  const [duration, setDuration] = useState(0);
  const [time, setTime] = useState(0);
  const [frameNo, setFrameNo] = useState(0);
  const [failed, setFailed] = useState(false);
  const [size, setSize] = useState({ w: 16, h: 9 });
  const [box, setBox] = useState(0);
  const [view, setView] = useState({ z: 1, x: 0, y: 0 });
  const [cursor, setCursor] = useState<Point | null>(null);
  const [active, setActive] = useState(0);
  // the area being drawn: clicks add corners to it. Starts on the first area when it has no corners yet.
  const [drawing, setDrawing] = useState<number | null>(() => (zones[0] && zones[0].area.length < 3 ? 0 : null));
  const [canUndo, setCanUndo] = useState(false);
  const [full, setFull] = useState(false);
  const locked = busy !== null;

  useEffect(() => {
    const u = typeof source === 'string' ? source : URL.createObjectURL(source);
    setUrl(u); setFailed(false); setFrameNo(0); setDuration(0); setTime(0); setView({ z: 1, x: 0, y: 0 });
    history.current = []; setCanUndo(false);
    return () => { if (typeof source !== 'string') URL.revokeObjectURL(u); };
  }, [source]);

  useEffect(() => {
    if (!resetKey) return;
    setActive(0); setDrawing(null); history.current = []; setCanUndo(false);
  }, [resetKey]);

  useEffect(() => {
    if (!full) return;
    const before = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.body.style.overflow = before; };
  }, [full]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setBox(el.clientWidth));
    ro.observe(el);
    setBox(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  const capture = useCallback(() => {
    const v = videoRef.current;
    if (!v || !v.videoWidth) return;
    if (!frameRef.current) frameRef.current = document.createElement('canvas');
    const c = frameRef.current;
    c.width = Math.min(v.videoWidth, 1920);
    c.height = Math.round((c.width * v.videoHeight) / v.videoWidth);
    c.getContext('2d')?.drawImage(v, 0, 0, c.width, c.height);
    setSize({ w: c.width, h: c.height });
    setFrameNo(n => n + 1);
  }, []);

  useEffect(() => {
    const cv = canvasRef.current, fr = frameRef.current;
    if (!cv || !fr) return;
    cv.width = fr.width; cv.height = fr.height;
    cv.getContext('2d')?.drawImage(fr, 0, 0);
  }, [frameNo]);

  const seek = (t: number) => { setTime(t); if (videoRef.current) videoRef.current.currentTime = t; };

  const height = (box * size.h) / size.w;
  const unit = box > 0 ? size.w / (box * view.z) : 1;

  const clampView = useCallback((x: number, y: number, z: number) => ({
    z, x: Math.min(0, Math.max(box - box * z, x)), y: Math.min(0, Math.max(height - height * z, y)),
  }), [box, height]);
  const zoomAt = useCallback((sx: number, sy: number, f: number) => {
    setView(v => {
      const z = Math.min(MAX_ZOOM, Math.max(1, v.z * f));
      const k = z / v.z;
      return clampView(sx - (sx - v.x) * k, sy - (sy - v.y) * k, z);
    });
  }, [clampView]);
  useEffect(() => { setView(v => clampView(v.x, v.y, v.z)); }, [clampView]);

  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoomAt(e.clientX - r.left, e.clientY - r.top, Math.exp(-e.deltaY * 0.0015));
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [zoomAt]);

  const toPoint = (e: { clientX: number; clientY: number }): Point => {
    const r = wrapRef.current!.getBoundingClientRect();
    return [clamp01((e.clientX - r.left - view.x) / (box * view.z)), clamp01((e.clientY - r.top - view.y) / (height * view.z))];
  };
  const toScreen = (p: Point) => [p[0] * box * view.z + view.x, p[1] * height * view.z + view.y];

  const commit = (next: StallZone[]) => {
    history.current.push(zones.map(z => ({ ...z, area: [...z.area] })));
    if (history.current.length > 100) history.current.shift();
    setCanUndo(true);
    onChange(next);
  };
  const edit = (i: number, f: (z: StallZone) => StallZone) => zones.map((z, k) => (k === i ? f(z) : z));

  const undo = () => {
    const prev = history.current.pop();
    if (!prev) return;
    setCanUndo(history.current.length > 0);
    onChange(prev);
    const a = Math.min(active, prev.length - 1);
    setActive(Math.max(a, 0));
    setDrawing(prev[a] && prev[a].area.length < 3 ? a : null);
  };

  /* Close the area being drawn. After a stall, the staff area is offered next while there is none. */
  const finish = (list: StallZone[] = zones) => {
    if (drawing === null || list[drawing].area.length < 3) return;
    const done = list[drawing];
    if (done.kind === 'stall' && !list.some(z => z.kind === 'staff') && list.length < MAX_AREAS) {
      const next = [...list, newZone(list, 'staff')];
      commit(next);
      setActive(next.length - 1); setDrawing(next.length - 1);
      return;
    }
    setDrawing(null);
  };

  const addZone = (kind: StallZoneKind) => {
    if (zones.length >= MAX_AREAS || (kind === 'stall' && zones.filter(z => z.kind === 'stall').length >= MAX_STALLS)) return;
    const next = [...zones, newZone(zones, kind)];
    commit(next);
    setActive(next.length - 1); setDrawing(next.length - 1);
  };

  const removeZone = (i: number) => {
    const rest = zones.filter((_, k) => k !== i);
    const next = rest.some(z => z.kind === 'stall') ? rest : [newZone(rest, 'stall'), ...rest];
    commit(next);
    setActive(0);
    setDrawing(next[0].area.length < 3 ? 0 : null);
  };

  const click = (p: Point, e: { clientX: number; clientY: number }) => {
    if (locked) return;
    if (drawing !== null) {
      const z = zones[drawing];
      if (z.area.length >= 3) {
        const [fx, fy] = toScreen(z.area[0]);
        const r = wrapRef.current!.getBoundingClientRect();
        if (Math.hypot(e.clientX - r.left - fx, e.clientY - r.top - fy) <= CLOSE_PX) { finish(); return; }
      }
      if (z.area.length >= MAX_POINTS) return;
      commit(edit(drawing, q => ({ ...q, area: [...q.area, p] })));
      return;
    }
    // not drawing: a click inside an area selects it (the smallest one, so a stall inside the staff area wins)
    const inside = (poly: Point[]) => {
      let c = false;
      for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
        const [xi, yi] = poly[i], [xj, yj] = poly[j];
        if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) c = !c;
      }
      return c;
    };
    const hits = zones.map((z, i) => ({ i, a: polygonArea(z.area) })).filter(({ i }) => zones[i].area.length >= 3 && inside(zones[i].area));
    if (hits.length) setActive(hits.sort((a, b) => a.a - b.a)[0].i);
  };

  const onPointerDown = (e: React.PointerEvent) => {
    if (locked || frameNo === 0) return;
    press.current = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, moved: false };
    (e.target as Element).setPointerCapture?.(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    if (frameNo === 0) return;
    setCursor(toPoint(e));
    if (drag.current) {
      const { zone, idx } = drag.current;
      onChange(edit(zone, z => ({ ...z, area: z.area.map((q, k) => (k === idx ? toPoint(e) : q)) })));
      return;
    }
    const pr = press.current;
    if (!pr) return;
    const dx = e.clientX - pr.x, dy = e.clientY - pr.y;
    if (!pr.moved && Math.hypot(dx, dy) > 4) pr.moved = true;
    if (pr.moved && view.z > 1) setView(clampView(pr.vx + dx, pr.vy + dy, view.z));
  };
  const onPointerUp = (e: React.PointerEvent) => {
    const pr = press.current;
    const wasDrag = !!drag.current;
    press.current = null; drag.current = null;
    if (!wasDrag && pr && !pr.moved) click(toPoint(e), e);
  };
  const startDrag = (e: React.PointerEvent, zone: number, idx: number) => {
    if (locked || drawing !== null) return;
    e.stopPropagation();
    history.current.push(zones.map(z => ({ ...z, area: [...z.area] })));
    setCanUndo(true);
    drag.current = { zone, idx };
    setActive(zone);
    (e.target as Element).setPointerCapture?.(e.pointerId);
  };

  const keyRef = useRef<(e: KeyboardEvent) => void>(() => {});
  keyRef.current = (e: KeyboardEvent) => {
    if (locked) return;
    const tag = (e.target as HTMLElement).tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA') return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z') { e.preventDefault(); undo(); }
    else if ((e.key === 'Enter' || e.key === 'Escape') && drawing !== null && zones[drawing]?.area.length >= 3) { e.preventDefault(); finish(); }
    else if (e.key === 'Escape' && full) { e.preventDefault(); setFull(false); }
  };
  useEffect(() => {
    const l = (e: KeyboardEvent) => keyRef.current(e);
    window.addEventListener('keydown', l, true);
    return () => window.removeEventListener('keydown', l, true);
  }, []);

  const cur = zones[Math.min(active, zones.length - 1)];
  const problem = cur ? zoneProblem(cur) : null;
  const stallCount = zones.filter(z => z.kind === 'stall').length;
  const names = zones.filter(z => z.kind === 'stall').map(z => z.name.trim().toLowerCase());
  const dupName = cur?.kind === 'stall' && names.filter(n => n === cur.name.trim().toLowerCase()).length > 1;

  const hint = drawing !== null
    ? (zones[drawing].kind === 'stall'
        ? (zones[drawing].area.length < 3
            ? 'Click the corners of the floor where shoppers stand to look at this stall'
            : 'Click another corner, or press Done (or click the first corner) to close the area')
        : zones[drawing].kind === 'staff'
          ? 'Outline where the sellers sit or stand, so they are not counted. Press Skip if there are none'
          : 'Outline an area to leave out, such as benches. People there are not counted')
    : 'Drag a corner to move it. Click an area to select it. Scroll to zoom';

  // what the next click adds, drawn before it is made
  const shown = zones.map((z, i) => (i === drawing && cursor && z.area.length >= 1 ? { ...z, area: [...z.area, cursor] } : z));
  const tb = 'p-1.5 rounded-md text-cv-text hover:bg-cv-black disabled:opacity-35 disabled:cursor-not-allowed transition-colors';
  const kindIcon = { stall: Store, staff: Users, ignore: UserX };

  return (
    <div className={clsx('bg-cv-card', full ? 'fixed inset-0 z-[100] overflow-y-auto' : 'glow-border rounded-2xl overflow-hidden relative')} aria-busy={locked}>
      {busy !== null && (
        <div role="status" className="absolute inset-0 z-20 flex items-center justify-center gap-2 bg-cv-card/70 text-cv-text text-sm font-medium">
          <Loader2 size={16} className="animate-spin text-cv-accent" /> {busy}
        </div>
      )}
      <video ref={videoRef} src={url ?? undefined} muted playsInline preload="auto"
        className="absolute h-px w-px opacity-0 pointer-events-none"
        onLoadedMetadata={e => setDuration(e.currentTarget.duration || 0)}
        onLoadedData={capture} onSeeked={capture} onError={() => setFailed(true)} />

      {/* areas */}
      <div className="px-4 pt-4 pb-3 flex flex-wrap items-center gap-2">
        {zones.map((z, i) => {
          const Icon = kindIcon[z.kind];
          return (
            <button key={i} onClick={() => { setActive(i); setDrawing(z.area.length < 3 ? i : null); }}
              className={clsx('px-3 py-1.5 rounded-full text-xs font-semibold border flex items-center gap-1.5 transition-colors',
                i === active ? 'border-cv-accent bg-cv-accent/[0.06] text-cv-text' : 'border-cv-border bg-cv-card text-cv-sub hover:border-cv-accent/40')}>
              <span className="w-2.5 h-2.5 rounded-full" style={{ background: zoneColor(zones, z) }} />
              <Icon size={12} /> {z.name || KIND_LABEL[z.kind]}
              {zoneProblem(z) === null && <Check size={12} className="text-cv-green" />}
            </button>
          );
        })}
        <button onClick={() => addZone('stall')} disabled={stallCount >= MAX_STALLS || zones.length >= MAX_AREAS}
          className="px-3 py-1.5 rounded-full text-xs font-semibold border border-dashed border-cv-accent/50 text-cv-accent flex items-center gap-1 hover:bg-cv-accent/[0.06] disabled:opacity-40">
          <Plus size={12} /> Stall
        </button>
        <button onClick={() => addZone('staff')} disabled={zones.length >= MAX_AREAS}
          className="px-3 py-1.5 rounded-full text-xs font-semibold border border-dashed border-cv-border text-cv-sub flex items-center gap-1 hover:border-cv-accent/40 disabled:opacity-40">
          <Plus size={12} /> Staff area
        </button>
        <button onClick={() => addZone('ignore')} disabled={zones.length >= MAX_AREAS}
          className="px-3 py-1.5 rounded-full text-xs font-semibold border border-dashed border-cv-border text-cv-sub flex items-center gap-1 hover:border-cv-accent/40 disabled:opacity-40">
          <Plus size={12} /> Ignore area
        </button>
      </div>

      {cur && (
        <div className="px-4 pb-3 flex flex-wrap items-center gap-2">
          {cur.kind === 'stall' ? (
            <input value={cur.name} maxLength={40} placeholder="Stall name"
              onChange={e => onChange(edit(active, z => ({ ...z, name: e.target.value })))}
              className={clsx('px-3 py-1.5 rounded-lg border text-sm bg-cv-card text-cv-text w-48', dupName ? 'border-cv-red' : 'border-cv-border')} />
          ) : (
            <span className="text-sm font-medium text-cv-text px-1">{cur.kind === 'staff' ? 'Staff area: never counted' : 'Ignore area: never counted'}</span>
          )}
          {drawing === active ? (
            <>
              <button onClick={() => finish()} disabled={cur.area.length < 3}
                className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-cv-accent text-white disabled:opacity-40 flex items-center gap-1">
                <Check size={13} /> Done
              </button>
              {cur.kind !== 'stall' && cur.area.length === 0 && (
                <button onClick={() => removeZone(active)} className="px-3 py-1.5 rounded-lg text-xs font-semibold border border-cv-border text-cv-sub hover:text-cv-text">
                  Skip
                </button>
              )}
            </>
          ) : (
            <button onClick={() => { commit(edit(active, z => ({ ...z, area: [] }))); setDrawing(active); }}
              className="px-3 py-1.5 rounded-lg text-xs font-semibold border border-cv-border text-cv-text hover:border-cv-accent/40">
              Redraw
            </button>
          )}
          <button onClick={() => removeZone(active)} aria-label={`Remove ${cur.name}`}
            className="p-1.5 rounded-lg text-cv-sub hover:text-cv-red hover:bg-cv-red/10 transition-colors"><Trash2 size={15} /></button>
          {dupName && <span className="text-cv-red text-xs">Two stalls have this name</span>}
        </div>
      )}

      {/* the picture */}
      <div ref={wrapRef} onPointerDown={onPointerDown} onPointerMove={onPointerMove} onPointerUp={onPointerUp}
        onPointerLeave={() => setCursor(null)} onPointerCancel={() => { press.current = null; drag.current = null; }}
        className={clsx('relative bg-black overflow-hidden touch-none select-none', drawing !== null ? 'cursor-crosshair' : 'cursor-grab', full && 'mx-auto')}
        style={{
          ...(box > 0 && frameNo > 0 ? { height } : { aspectRatio: '16/9' }),
          ...(full ? { maxWidth: `calc((100vh - 200px) * ${size.w / size.h})` } : {}),
        }}>
        {frameNo > 0 && (
          <div className="absolute left-0 top-0"
            style={{ width: box, height, transform: `translate(${view.x}px, ${view.y}px) scale(${view.z})`, transformOrigin: '0 0' }}>
            <canvas ref={canvasRef} className="block w-full h-full" />
            <svg viewBox={`0 0 ${size.w} ${size.h}`} className="absolute inset-0 w-full h-full" style={{ pointerEvents: 'none' }}>
              <StallZonesSvg zones={shown} width={size.w} height={size.h} active={active} unit={unit} />
              {zones.map((z, zi) => z.area.map((p, k) => (
                <g key={`${zi}-${k}`} style={{ pointerEvents: drawing === null && !locked ? 'all' : 'none', cursor: 'grab' }}
                  onPointerDown={e => startDrag(e, zi, k)}>
                  <circle cx={p[0] * size.w} cy={p[1] * size.h} r={14 * unit} fill="transparent" />
                  <circle cx={p[0] * size.w} cy={p[1] * size.h} r={(zi === drawing && k === 0 && z.area.length >= 3 ? 7 : 5) * unit}
                    fill="#fff" stroke={zoneColor(zones, z)} strokeWidth={2 * unit} />
                </g>
              )))}
            </svg>
          </div>
        )}
        {frameNo === 0 && !failed && (
          <div className="absolute inset-0 flex items-center justify-center gap-2 text-white/70 text-xs font-mono">
            <Loader2 size={14} className="animate-spin" /> Reading a frame...
          </div>
        )}
        {failed && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 px-6 text-center bg-cv-surface">
            <AlertTriangle size={26} className="text-cv-amber" />
            <p className="text-cv-text font-semibold text-sm">This browser cannot read this video</p>
            <p className="text-cv-sub text-xs max-w-sm">Marking needs a frame from the file. Use an H.264 MP4 instead.</p>
          </div>
        )}
        {frameNo > 0 && (
          <>
            <div className="absolute top-3 right-3 flex items-center gap-0.5 rounded-xl bg-cv-card/90 backdrop-blur px-1 py-1 shadow-sm"
              onPointerDown={e => e.stopPropagation()} onPointerUp={e => e.stopPropagation()}>
              <button className={tb} aria-label="Zoom out" onClick={() => zoomAt(box / 2, height / 2, 1 / 1.5)}><ZoomOut size={15} /></button>
              <button type="button" title="Reset zoom to 100%" onClick={() => setView({ z: 1, x: 0, y: 0 })}
                className="w-11 text-center text-[11px] font-mono text-cv-sub hover:text-cv-text hover:bg-cv-black rounded-md py-1">
                {Math.round(view.z * 100)}%
              </button>
              <button className={tb} aria-label="Zoom in" onClick={() => zoomAt(box / 2, height / 2, 1.5)}><ZoomIn size={15} /></button>
              <button className={tb} aria-label={full ? 'Exit full screen' : 'Full screen'} title={full ? 'Exit full screen (Esc)' : 'Full screen'}
                onClick={() => { setFull(f => !f); setView({ z: 1, x: 0, y: 0 }); }}>
                {full ? <Minimize2 size={14} /> : <Maximize2 size={14} />}
              </button>
              <span className="w-px h-4 bg-cv-border mx-1" />
              <button className={tb} aria-label="Undo" title="Undo (Ctrl+Z)" onClick={undo} disabled={!canUndo}><Undo2 size={15} /></button>
            </div>
            {cur && (
              <div className={clsx('absolute top-3 left-3 max-w-[55%] truncate rounded-full px-3 py-1 text-[11px] font-mono text-white pointer-events-none',
                problem === null ? 'bg-cv-green/90' : 'bg-black/60')}>
                {cur.name}: {problem ?? 'ready'}
              </div>
            )}
            <div className="absolute bottom-3 left-1/2 -translate-x-1/2 max-w-[92%] rounded-full bg-black/70 backdrop-blur px-4 py-1.5 text-center text-xs text-white pointer-events-none">
              {hint}
            </div>
          </>
        )}
      </div>

      <div className="px-4 py-3 flex items-center gap-3">
        <span className="text-cv-sub text-xs font-mono whitespace-nowrap">Frame at {time.toFixed(1)} s</span>
        <input type="range" min={0} max={Math.max(duration - 0.05, 0)} step={0.1} value={time} disabled={!duration}
          onChange={e => seek(parseFloat(e.target.value))} className="cv-range flex-1" />
      </div>
    </div>
  );
}
