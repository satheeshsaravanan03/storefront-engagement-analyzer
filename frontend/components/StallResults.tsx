'use client';

/* Results of an open-stall analysis (no door): one card per stall, a summary of the whole video, the events
   list and adjusting the areas of a finished job. Separate from PlaceResults (shops with doors). */

import { useEffect, useState } from 'react';
import { Download, FileText, Info, Loader2, SlidersHorizontal, Store, Users, X } from 'lucide-react';
import clsx from 'clsx';
import { getDownloadUrl, recomputeStalls, type AnalysisResult, type StallEventKind, type StallRow, type StallsResult, type StallZone } from '@/lib/api';
import { StallMarker, cleanZones, stallsReady, zoneColor } from '@/components/StallMarker';

const secs = (s: number | null | undefined) => (s == null ? '—' : `${s}s`);
const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;

/* A small (i) that explains a value, on hover and on tap / keyboard focus. */
function InfoTip({ text }: { text: string }) {
  return (
    <span className="relative inline-flex group align-middle">
      <button type="button" aria-label={text}
        className="text-cv-sub/70 hover:text-cv-accent focus:text-cv-accent focus:outline-none rounded-full transition-colors">
        <Info size={13} />
      </button>
      <span role="tooltip" className={clsx(
        'pointer-events-none absolute left-1/2 -translate-x-1/2 bottom-full mb-2 z-20 w-60 rounded-lg px-3 py-2',
        'bg-cv-text text-cv-surface text-xs font-sans leading-snug shadow-lg text-left normal-case',
        'opacity-0 invisible group-hover:opacity-100 group-hover:visible group-focus-within:opacity-100 group-focus-within:visible transition-opacity')}>
        {text}
      </span>
    </span>
  );
}

type Line = [label: string, value: string | number, tip: string];

function StallCard({ row, color, browseSec }: { row: StallRow; color: string; browseSec: number }) {
  const seen = row.browsed + row.glanced + row.passed;
  const lines: Line[] = [
    ['Walked past', row.passed, "Walked through the stall's customer area without stopping."],
    ['Brief glances', row.glanced, `Stopped briefly (under ${browseSec} s) and moved on. Not counted as viewing the stall.`],
    ['Visitor stop rate', row.stop_rate == null ? '—' : `${row.browsed} of ${seen} (${Math.round(row.stop_rate * 100)}%)`,
      'Of everyone who came through the customer area, how many stopped to view the stall.'],
    ['Average viewing time', secs(row.avg_browse_s), 'Average time visitors spent viewing the stall.'],
    ['Longest viewing time', row.longest_browse_s == null ? '—' : `${row.longest_browse_s}s (${row.longest_label})`,
      'The longest time one visitor spent viewing the stall.'],
    ['Peak visitors at once', row.most_at_once ? `${row.most_at_once}${row.most_at_once_s != null ? ` at ${mmss(row.most_at_once_s)}` : ''}` : 0,
      'The most visitors viewing the stall at the same moment.'],
  ];
  const edge = row.there_at_start + row.still_there_at_end;
  return (
    <div className="glow-border bg-cv-card rounded-2xl p-4">
      <div className="flex items-center gap-2 mb-3">
        <span className="w-2.5 h-2.5 rounded-full flex-shrink-0" style={{ background: color }} />
        <Store size={15} className="text-cv-accent flex-shrink-0" />
        <span className="font-semibold text-cv-text truncate" title={row.name}>{row.name}</span>
      </div>
      <p className="font-display text-4xl text-cv-text">{row.browsed}</p>
      <p className="text-cv-sub text-xs font-mono mt-1 mb-3 flex items-center gap-1.5">
        {row.browsed === 1 ? 'Visitor who viewed this stall' : 'Visitors who viewed this stall'}
        <InfoTip text={`Different visitors who stood at the stall for at least ${browseSec} s.`} />
      </p>
      <dl className="space-y-1.5">
        {lines.map(([k, v, tip]) => (
          <div key={k} className="flex items-center justify-between gap-3 text-xs">
            <dt className="text-cv-sub flex items-center gap-1.5">{k}<InfoTip text={tip} /></dt>
            <dd className="font-mono text-cv-text text-right">{v}</dd>
          </div>
        ))}
      </dl>
      {edge > 0 && (
        <p className="text-cv-sub text-[11px] mt-3 leading-snug">
          {row.there_at_start > 0 && `${row.there_at_start} already viewing when the video started. `}
          {row.still_there_at_end > 0 && `${row.still_there_at_end} still viewing when it ended. `}
          Their times are a minimum.
        </p>
      )}
    </div>
  );
}

function SummaryRow({ result }: { result: StallsResult }) {
  const s = result.metrics.summary;
  const items: Line[] = [
    ['Total Visitors Detected', s.people, 'Everyone seen on camera, without the sellers and the ignored areas.'],
    ['Visitors Who Viewed a Stall', s.browsers, 'Different visitors who viewed at least one stall.'],
    ['Most Visited Stall', s.busiest_stall ?? '—', 'The stall viewed by the most visitors.'],
    ['Busiest Time', s.busiest_moment_people ? `${s.busiest_moment_people} at ${mmss(s.busiest_moment_s ?? 0)}` : '—',
      'The most visitors viewing stalls (all stalls together) at the same moment.'],
    ['Visitors Who Viewed Multiple Stalls', s.multi_stall.length, 'Visitors who viewed two or more stalls.'],
    ['Sellers Detected', s.staff, 'People found in the staff areas. They are never counted as visitors.'],
  ];
  return (
    <div className="glow-border bg-cv-card rounded-2xl p-4">
      <div className="flex items-center gap-2 mb-3">
        <Users size={15} className="text-cv-accent" />
        <span className="font-semibold text-cv-text">Overall Visitor Summary</span>
      </div>
      <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
        {items.map(([k, v, tip]) => (
          <div key={k} className="rounded-xl bg-cv-black/40 px-3 py-2.5">
            <p className="font-display text-2xl text-cv-text truncate" title={String(v)}>{v}</p>
            <p className="text-cv-sub text-xs mt-0.5 flex items-center gap-1.5">{k}<InfoTip text={tip} /></p>
          </div>
        ))}
      </div>
      {s.multi_stall.length > 0 && (
        <p className="text-cv-sub text-xs mt-3">
          {s.multi_stall.map(m => `${m.label}: ${m.stalls.join(' → ')}`).join(' · ')}
        </p>
      )}
    </div>
  );
}

const EVENT_LABEL: Record<StallEventKind, string> = { browse: 'Browsed', glance: 'Quick look', pass: 'Passed by' };
const EVENT_BADGE: Record<StallEventKind, string> = {
  browse: 'bg-cv-green/10 text-cv-green border-cv-green/30',
  glance: 'bg-cv-amber/10 text-cv-amber border-cv-amber/30',
  pass: 'bg-cv-black text-cv-sub border-cv-border',
};

function EventsCard({ result, eventsUrl }: { result: StallsResult; eventsUrl?: string }) {
  const [all, setAll] = useState(false);
  const shown = all ? result.events : result.events.filter(e => e.event !== 'pass');
  const passes = result.events.length - result.events.filter(e => e.event !== 'pass').length;
  return (
    <div className="glow-border bg-cv-card rounded-2xl overflow-hidden">
      <div className="px-5 py-3 border-b border-cv-border flex items-center gap-2 flex-wrap">
        <FileText size={15} className="text-cv-accent" />
        <span className="font-semibold text-cv-text text-sm">Events</span>
        {passes > 0 && (
          <button onClick={() => setAll(a => !a)} className="ml-2 text-xs text-cv-accent hover:text-cv-accentL">
            {all ? 'Hide passers-by' : `Show passers-by (${passes})`}
          </button>
        )}
        {eventsUrl && (
          <a href={eventsUrl} className="ml-auto flex items-center gap-1.5 text-cv-accent hover:text-cv-accentL text-xs font-mono">
            <Download size={12} /> stall_events.csv
          </a>
        )}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-cv-sub text-left border-b border-cv-border">
              {['Time', 'Person', 'Event', 'Stall', 'At the stall', 'Note'].map(h => <th key={h} className="px-4 py-2 font-medium">{h}</th>)}
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 && (
              <tr><td colSpan={6} className="px-4 py-4 text-cv-sub">Nobody browsed a stall.</td></tr>
            )}
            {shown.map((e, i) => (
              <tr key={i} className="border-b border-cv-border/60 last:border-0">
                <td className="px-4 py-2 font-mono text-cv-text">{mmss(e.start_s)}</td>
                <td className="px-4 py-2 font-mono text-cv-text">{e.label}</td>
                <td className="px-4 py-2">
                  <span className={clsx('px-2 py-0.5 rounded-full border text-[11px] font-medium', EVENT_BADGE[e.event])}>{EVENT_LABEL[e.event]}</span>
                </td>
                <td className="px-4 py-2 text-cv-text">{e.stall}</td>
                <td className="px-4 py-2 font-mono text-cv-text">{e.duration_s}s</td>
                <td className="px-4 py-2 text-cv-sub">
                  {[e.at_start && 'there when the video started', e.at_end && 'still there at the end',
                    e.event !== 'pass' && `stood ${e.still_s}s`].filter(Boolean).join(' · ')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/* Move the areas of a finished job and get the new result without detecting anyone again. */
function StallAdjust({ jobId, zones, onDone }: { jobId: string; zones: StallZone[]; onDone: (u: AnalysisResult) => void }) {
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<StallZone[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open || busy) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || (e.target as HTMLElement).tagName === 'INPUT') return;
      e.preventDefault();
      setOpen(false);
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [open, busy]);

  const apply = async () => {
    setBusy(true); setError(null);
    try {
      const updated = await recomputeStalls(jobId, cleanZones(draft));
      setOpen(false);
      onDone(updated);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not apply the new areas');
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <button onClick={() => { setDraft(zones.map(z => ({ ...z, area: [...z.area] }))); setError(null); setOpen(true); }}
        className="flex items-center gap-2 bg-cv-accent hover:bg-cv-accentL text-white text-xs font-semibold px-3.5 py-2 rounded-xl transition-colors">
        <SlidersHorizontal size={13} /> Adjust areas
      </button>
      {open && (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
          <div className="absolute inset-0 bg-black/50" onClick={() => !busy && setOpen(false)} />
          <div className="relative bg-cv-surface border border-cv-border rounded-2xl w-full max-w-4xl max-h-[92vh] overflow-y-auto">
            <div className="px-5 py-4 flex items-center gap-3 border-b border-cv-border">
              <div>
                <h2 className="font-display text-2xl text-cv-text">Adjust the areas</h2>
                <p className="text-cv-sub text-xs mt-0.5">The people are not detected again: the saved tracks are counted with the new areas.</p>
              </div>
              <button onClick={() => setOpen(false)} disabled={busy} aria-label="Close"
                className="ml-auto text-cv-sub hover:text-cv-text disabled:opacity-40"><X size={18} /></button>
            </div>
            <div className="p-4">
              <StallMarker source={getDownloadUrl(jobId, 'original')} zones={draft} onChange={setDraft} />
            </div>
            <div className="px-5 py-4 flex items-center justify-end gap-3 border-t border-cv-border">
              {error && <p className="mr-auto text-sm text-cv-red">{error}</p>}
              <button onClick={() => setOpen(false)} disabled={busy}
                className="px-4 py-2.5 rounded-xl text-sm font-medium text-cv-sub hover:text-cv-text disabled:opacity-40">Cancel</button>
              <button onClick={apply} disabled={busy || !stallsReady(draft)}
                className="bg-cv-accent hover:bg-cv-accentL disabled:opacity-50 disabled:cursor-not-allowed text-white px-4 py-2.5 rounded-xl text-sm font-semibold flex items-center gap-2 transition-colors">
                {busy && <Loader2 size={14} className="animate-spin" />} Apply and recount
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

export function StallResults({ result, eventsUrl, jobId, canAdjust, onChanged }: {
  result: StallsResult;
  eventsUrl?: string;
  jobId?: string;
  canAdjust?: boolean;
  onChanged?: (updated: AnalysisResult) => void;
}) {
  const browseSec = result.metrics.summary.browse_sec;
  return (
    <div className="space-y-4">
      {jobId && canAdjust && onChanged && (
        <div className="glow-border bg-cv-card rounded-2xl px-5 py-3 flex items-center gap-3 flex-wrap">
          <SlidersHorizontal size={15} className="text-cv-accent flex-shrink-0" />
          <div className="min-w-0">
            <p className="text-cv-text text-sm font-medium">An area in the wrong place?</p>
            <p className="text-cv-sub text-xs">Move it and get the new result in seconds. The video is not analysed again.</p>
          </div>
          <div className="ml-auto"><StallAdjust jobId={jobId} zones={result.zones} onDone={onChanged} /></div>
        </div>
      )}
      <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-3">
        {result.metrics.stalls.map(row => {
          const z = result.zones.find(q => q.kind === 'stall' && q.name === row.name);
          return <StallCard key={row.name} row={row} browseSec={browseSec}
            color={z ? zoneColor(result.zones, z) : '#4F46E5'} />;
        })}
      </div>
      <SummaryRow result={result} />
      <EventsCard result={result} eventsUrl={eventsUrl} />
    </div>
  );
}
