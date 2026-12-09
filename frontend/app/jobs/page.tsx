'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Loader2, Trash2, X, Download, RefreshCw, Plus, Film, AlertTriangle, Search,
} from 'lucide-react';
import clsx from 'clsx';
import { listJobs, deleteJob, getJobStatus, streamJobUpdates, type JobSummary, type AnalysisResult } from '@/lib/api';
import { historyStats, keepLiveSnapshot, rowPeople, rowResult, rowSummary } from '@/lib/historyStats';
import { EngagementResults } from '@/components/EngagementResults';
import { LivePlacesBoard, PlaceResults } from '@/components/PlaceResults';
import { StallResults } from '@/components/StallResults';
import { AnnotatedVideo, MallResultVideos } from '@/components/AnnotatedVideo';
import { AppShell } from '@/components/AppShell';
import { SHOW_FRONT } from '@/components/PlaceMarker';

const BACKEND = process.env.NEXT_PUBLIC_BACKEND_URL || 'http://localhost:8000';

type Filter = 'all' | 'done' | 'processing' | 'error';

const PILL: Record<Filter, { label: string; cls: string; dot: string }> = {
  all:        { label: 'All',        cls: '', dot: '' },
  done:       { label: 'Done',       cls: 'bg-cv-green/10 text-cv-green', dot: 'bg-cv-green' },
  processing: { label: 'Processing', cls: 'bg-cv-cyan/10 text-cv-cyan',   dot: 'bg-cv-cyan' },
  error:      { label: 'Failed',     cls: 'bg-cv-red/10 text-cv-red',     dot: 'bg-cv-red' },
};
const bucket = (j: JobSummary): Filter => (j.status === 'queued' ? 'processing' : j.status);

/* ── Side drawer: viewers of one job ──────────────────────── */
function AnalysisProgress({ result }: { result: AnalysisResult }) {
  const pct = Math.max(0, Math.min(100, Math.round(result.progress ?? 0)));
  const phase = result.phase ? result.phase.replace(/^./, letter => letter.toUpperCase()) : 'Analysing';
  return (
    <div className="glow-border bg-cv-card rounded-2xl p-4">
      <div className="flex items-center justify-between gap-3 mb-2">
        <span className="text-sm font-semibold text-cv-text">{phase}</span>
        <span className="font-mono text-sm font-bold text-cv-accent">{pct}%</span>
      </div>
      <div className="h-2 bg-cv-border rounded-full overflow-hidden">
        <div className="h-full bg-cv-accent rounded-full" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function JobDrawer({ job, onClose, onChanged }: { job: JobSummary; onClose: () => void; onChanged: () => void }) {
  const [detail, setDetail] = useState<AnalysisResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const changedRef = useRef(onChanged);
  changedRef.current = onChanged;

  useEffect(() => {
    let alive = true;
    let stop = () => {};
    setDetail(null);
    setError(null);
    getJobStatus(job.job_id)
      .then(first => {
        if (!alive) return;
        setDetail(first);
        if (first.status !== 'queued' && first.status !== 'processing') return;
        stop = streamJobUpdates(
          job.job_id,
          update => { if (alive) setDetail(prev => keepLiveSnapshot(prev, update)); },
          final => {
            if (!alive) return;
            setDetail(final);
            changedRef.current();
          },
          message => { if (alive) setError(message); },
        );
      })
      .catch(e => { if (alive) setError(e instanceof Error ? e.message : 'Failed to load this video'); });
    return () => { alive = false; stop(); };
  }, [job.job_id]);

  // Freeze the page behind the drawer, and close on Escape
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    const { body, documentElement: html } = document;
    const prev = { overflow: body.style.overflow, pad: body.style.paddingRight };
    const scrollbar = window.innerWidth - html.clientWidth;
    body.style.overflow = 'hidden';
    if (scrollbar > 0) body.style.paddingRight = `${scrollbar}px`; // avoid a layout jump
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape' && !e.defaultPrevented) closeRef.current(); };
    window.addEventListener('keydown', onKey);
    return () => {
      body.style.overflow = prev.overflow;
      body.style.paddingRight = prev.pad;
      window.removeEventListener('keydown', onKey);
    };
  }, []);

  // Thresholds this job was processed with (read-only)
  const thr = {
    glance: detail?.stats?.glance_sec ?? 2,
    engage: detail?.stats?.engage_sec ?? 5,
    strong: detail?.stats?.strong_sec ?? 10,
  };

  return (
    <>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
        onClick={onClose} className="fixed inset-0 bg-black/60 backdrop-blur-sm z-40 overscroll-contain" />
      {/* A large card raised over the page. The wrapper lets clicks beside the card reach the backdrop. */}
      <div className="fixed inset-0 z-50 flex items-center justify-center p-2 sm:p-6 pointer-events-none">
      <motion.aside
        initial={{ opacity: 0, scale: 0.96, y: 16 }} animate={{ opacity: 1, scale: 1, y: 0 }} exit={{ opacity: 0, scale: 0.96, y: 16 }}
        transition={{ type: 'tween', duration: 0.2 }}
        role="dialog" aria-modal="true" aria-label={job.filename}
        className={clsx(
          'pointer-events-auto w-full max-w-[1400px] h-full max-h-[94vh] bg-cv-surface border border-cv-border',
          // the card itself does not scroll: only the part under the header does, so the scrollbar stays inside the
          // rounded card instead of running down its edge and through its corners
          'rounded-2xl sm:rounded-3xl shadow-2xl shadow-black/40 overflow-hidden flex flex-col',
          // every text size inside the card one step larger
          '[&_.text-xs]:text-[13.5px] [&_.text-sm]:text-[15.5px]',
        )}
      >
        <div className="flex-shrink-0 bg-cv-surface border-b border-cv-border px-6 sm:px-8 py-5 flex items-center gap-3 z-10">
          <div className="min-w-0">
            <p className="font-semibold text-cv-text text-xl truncate">{job.filename}</p>
            <p className="text-cv-sub text-sm font-mono">{job.job_id} · {new Date(job.created_at * 1000).toLocaleString()}</p>
          </div>
          <div className="ml-auto flex items-center gap-3">
            {(detail?.status ?? job.status) === 'done' && (
              <a href={`${BACKEND}/api/download/${job.job_id}/zip`}
                className="flex items-center gap-1.5 bg-cv-accent hover:bg-cv-accentL text-white text-sm font-semibold px-4 py-2.5 rounded-xl transition-colors">
                <Download size={15} /> ZIP
              </a>
            )}
            <button onClick={onClose} aria-label="Close"
              className="text-cv-sub hover:text-cv-text hover:bg-cv-muted rounded-xl p-2 transition-colors"><X size={22} /></button>
          </div>
        </div>

        <div className={clsx('flex-1 min-h-0 overflow-y-auto overscroll-contain p-6 sm:p-8 space-y-5',
          // a slim scrollbar in the card's colours, with room at the bottom corner
          '[scrollbar-width:thin] [scrollbar-color:#C9CCF7_transparent]',
          '[&::-webkit-scrollbar]:w-2 [&::-webkit-scrollbar-track]:bg-transparent [&::-webkit-scrollbar-track]:my-3',
          '[&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-[#C9CCF7] hover:[&::-webkit-scrollbar-thumb]:bg-[#8F8AF0]')}>
          {!detail && !error && (
            <div className="flex items-center gap-2 text-cv-sub text-sm"><Loader2 size={14} className="animate-spin" /> {job.mode === 'places' || job.mode === 'stalls' ? 'Loading results...' : 'Loading viewers...'}</div>
          )}
          {error && <p className="text-cv-red text-sm font-mono">{error}</p>}
          {detail?.status === 'error' && (
            <div className="glow-border bg-cv-red/5 border-cv-red/30 rounded-2xl p-4 flex gap-3">
              <AlertTriangle size={18} className="text-cv-red flex-shrink-0" />
              <p className="text-cv-sub text-xs font-mono whitespace-pre-wrap">{detail.error}</p>
            </div>
          )}
          {detail && (detail.status === 'queued' || detail.status === 'processing') && (
            <>
              <AnalysisProgress result={detail} />
              {detail.mode === 'places' ? (
                detail.live_places
                  ? <LivePlacesBoard live={detail.live_places} />
                  : <p className="text-cv-sub text-sm">Waiting for the first results...</p>
              ) : (
                <p className="text-cv-sub text-sm">Waiting for the first results...</p>
              )}
            </>
          )}
          {detail?.status === 'done' && detail.mode === 'places' && detail.places_result && (
            <>
              <div className="glow-border bg-cv-card rounded-2xl p-4 flex items-center gap-6 flex-wrap text-sm text-cv-sub">
                <span className="text-xs font-mono">SETTINGS USED</span>
                <span>Entered after <span className="font-mono text-cv-text">{detail.stats?.stay_sec ?? 2.5} s</span></span>
                {SHOW_FRONT && <span>Stopped after <span className="font-mono text-cv-text">{detail.stats?.stop_sec ?? 3} s</span></span>}
              </div>
              <MallResultVideos result={detail} jobId={job.job_id} filename={job.filename} />
              <PlaceResults result={detail.places_result} stats={detail.stats} eventsUrl={detail.events_url}
                jobId={job.job_id} canAdjust={detail.can_adjust} onChanged={updated => { setDetail(updated); onChanged(); }} />
            </>
          )}
          {detail?.status === 'done' && detail.mode === 'stalls' && detail.stalls_result && (
            <>
              <div className="glow-border bg-cv-card rounded-2xl p-4 flex items-center gap-6 flex-wrap text-sm text-cv-sub">
                <span className="text-xs font-mono">SETTINGS USED</span>
                <span>Browsing after <span className="font-mono text-cv-text">{detail.stats?.browse_sec ?? 2} s</span></span>
                <span>Camera view <span className="font-mono text-cv-text">{detail.stats?.view === 'side' ? 'side' : 'above'}</span></span>
              </div>
              <MallResultVideos result={detail} jobId={job.job_id} filename={job.filename} />
              <StallResults result={detail.stalls_result} eventsUrl={detail.events_url}
                jobId={job.job_id} canAdjust={detail.can_adjust} onChanged={updated => { setDetail(updated); onChanged(); }} />
            </>
          )}
          {detail?.status === 'done' && detail.mode !== 'places' && detail.mode !== 'stalls' && (
            <>
              <div className="glow-border bg-cv-card rounded-2xl p-4 flex items-center gap-6 flex-wrap text-sm text-cv-sub">
                <span className="text-xs font-mono">THRESHOLDS USED</span>
                <span>Looked from <span className="font-mono text-cv-text">{thr.glance} s</span></span>
                <span>Engaged from <span className="font-mono text-cv-text">{thr.engage} s</span></span>
                <span>Strong from <span className="font-mono text-cv-text">{thr.strong} s</span></span>
              </div>
              <AnnotatedVideo result={detail} />
              <EngagementResults
                viewers={detail.viewers ?? []}
                glanceSec={thr.glance} engageSec={thr.engage} strongSec={thr.strong}
                durationSec={detail.stats?.duration_sec ?? 0}
                ignored={detail.stats?.ignored ?? 0}
                csvUrl={detail.viewers_url}
                jsonUrl={detail.engaged_json_url}
                imageBase={`${BACKEND}/api/file/${job.job_id}/`}
                jobId={job.job_id}
                filename={job.filename}
              />
            </>
          )}
        </div>
      </motion.aside>
      </div>
    </>
  );
}

/* ── Jobs page ────────────────────────────────────────────── */
export default function JobsPage() {
  const [jobs, setJobs] = useState<JobSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<JobSummary | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [filter, setFilter] = useState<Filter>('all');
  const [query, setQuery] = useState('');

  const refresh = useCallback(() => {
    listJobs().then(j => { setJobs(j); setError(null); })
      .catch(e => setError(e instanceof Error ? e.message : 'Failed to load the video history'));
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  // Keep running jobs fresh
  useEffect(() => {
    if (!jobs?.some(j => j.status === 'queued' || j.status === 'processing')) return;
    const t = setInterval(refresh, 3000);
    return () => clearInterval(t);
  }, [jobs, refresh]);

  const handleDelete = async (j: JobSummary) => {
    if (!window.confirm(`Delete ${j.filename} and all its files?`)) return;
    setBusy(j.job_id);
    try {
      await deleteJob(j.job_id);
      if (selected?.job_id === j.job_id) setSelected(null);
      refresh();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Delete failed');
    } finally {
      setBusy(null);
    }
  };

  const all = jobs ?? [];
  const count = (f: Filter) => (f === 'all' ? all.length : all.filter(j => bucket(j) === f).length);
  const kpis = historyStats(all);

  const q = query.trim().toLowerCase();
  const rows = all.filter(j =>
    (filter === 'all' || bucket(j) === filter) &&
    (!q || j.filename.toLowerCase().includes(q) || j.job_id.toLowerCase().includes(q)));

  return (
    <AppShell>
      <div>
        <div className="mb-6 flex items-end justify-between gap-4">
          <div>
            <p className="text-xs font-semibold tracking-wider text-cv-accent mb-2">HISTORY</p>
            <h1 className="font-display text-4xl text-cv-text mb-2">Uploaded videos</h1>
            <p className="text-cv-sub">Select a video to see its results.</p>
          </div>
          <div className="flex items-center gap-3 flex-shrink-0">
            <button onClick={refresh}
              className="glow-border bg-cv-card text-cv-text hover:border-cv-accent/40 px-4 py-2.5 rounded-xl text-sm font-medium flex items-center gap-2 transition-colors">
              <RefreshCw size={14} /> Refresh
            </button>
            <Link href="/dashboard"
              className="bg-cv-accent hover:bg-cv-accentL text-white px-4 py-2.5 rounded-xl text-sm font-semibold flex items-center gap-2 transition-colors">
              <Plus size={15} /> New video
            </Link>
          </div>
        </div>

        {error && <p className="text-cv-red text-sm font-mono mb-4">{error}</p>}

        <div className={clsx('grid grid-cols-2 gap-4 mb-6', kpis.length > 3 ? 'lg:grid-cols-4' : 'lg:grid-cols-3')}>
          {kpis.map(k => (
            <div key={k.label} className="glow-border bg-cv-card p-5">
              <p className="text-cv-sub text-sm mb-2">{k.label}</p>
              <p className={clsx('font-display text-4xl', k.accent ? 'text-cv-accent' : 'text-cv-text')}>{k.value}</p>
            </div>
          ))}
        </div>

        <div className="glow-border bg-cv-card overflow-hidden">
          <div className="p-5 flex items-center gap-3 flex-wrap">
            {(['all', 'done', 'processing', 'error'] as Filter[]).map(f => (
              <button key={f} onClick={() => setFilter(f)}
                className={clsx('px-4 py-2 rounded-full text-sm font-medium border transition-colors flex items-center gap-2',
                  filter === f ? 'bg-cv-accent text-white border-cv-accent' : 'bg-cv-card text-cv-text border-cv-border hover:border-cv-accent/40')}>
                {PILL[f].label}
                <span className={clsx('text-xs', filter === f ? 'text-white/80' : 'text-cv-sub')}>{count(f)}</span>
              </button>
            ))}
            <div className="relative ml-auto w-full sm:w-72">
              <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-cv-sub" />
              <input value={query} onChange={e => setQuery(e.target.value)} placeholder="Search file name or ID"
                className="w-full pl-10 pr-3 py-2.5 rounded-xl border border-cv-border bg-cv-card text-sm text-cv-text placeholder:text-cv-sub focus:outline-none focus:border-cv-accent" />
            </div>
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-cv-black text-cv-sub text-xs font-semibold tracking-wider">
                <tr className="border-y border-cv-border">
                  <th className="text-left px-5 py-3 font-semibold">VIDEO</th>
                  <th className="text-left px-3 py-3 font-semibold">UPLOADED</th>
                  <th className="text-left px-3 py-3 font-semibold">STATUS</th>
                  <th className="text-right px-3 py-3 font-semibold">LENGTH</th>
                  <th className="text-right px-3 py-3 font-semibold">VIEWERS</th>
                  <th className="text-right px-3 py-3 font-semibold">ENGAGED+</th>
                  <th className="px-5 py-3" />
                </tr>
              </thead>
              <tbody>
                {jobs === null && !error && (
                  <tr><td colSpan={7} className="px-5 py-10 text-center text-cv-sub text-sm">
                    <Loader2 size={14} className="animate-spin inline mr-2" />Loading...
                  </td></tr>
                )}
                {jobs && rows.length === 0 && (
                  <tr><td colSpan={7} className="px-5 py-12 text-center text-cv-sub text-sm">
                    {all.length === 0
                      ? <>No videos yet. <Link href="/dashboard" className="text-cv-accent font-medium">Upload one</Link>.</>
                      : 'No videos match this filter.'}
                  </td></tr>
                )}
                {rows.map(j => {
                  const b = bucket(j);
                  const people = rowPeople(j);
                  const result = rowResult(j);
                  const summary = rowSummary(j);
                  const d = new Date(j.created_at * 1000);
                  return (
                    <tr key={j.job_id} onClick={() => setSelected(j)}
                      className={clsx('border-b border-cv-border/60 text-cv-text cursor-pointer hover:bg-cv-black/70 transition-colors',
                        selected?.job_id === j.job_id && 'bg-cv-accent/5')}>
                      <td className="px-5 py-3.5">
                        <div className="flex items-center gap-3">
                          <div className="w-9 h-9 rounded-lg bg-cv-accent/10 flex items-center justify-center flex-shrink-0">
                            <Film size={15} className="text-cv-accent" />
                          </div>
                          <div className="min-w-0">
                            <p className="font-medium truncate max-w-[260px]" title={j.filename}>{j.filename}</p>
                            <p className="text-xs mt-0.5 truncate">
                              <span className="font-medium text-cv-accent">{summary.type}</span>
                              {summary.count && <span className="text-cv-text"> · {summary.count}</span>}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="px-3 py-3.5 whitespace-nowrap">
                        <p className="font-medium">{d.toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric' })}</p>
                        <p className="text-cv-sub text-xs">{d.toLocaleTimeString('en-US')}</p>
                      </td>
                      <td className="px-3 py-3.5">
                        <span className={clsx('inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-1 rounded-full', PILL[b].cls)}>
                          <span className={clsx('w-1.5 h-1.5 rounded-full', PILL[b].dot)} />{PILL[b].label}
                        </span>
                        {b === 'processing' && (
                          <div className="flex items-center gap-2 mt-1.5">
                            <div className="h-1 w-24 bg-cv-border rounded-full overflow-hidden">
                              <div className="h-full bg-cv-cyan" style={{ width: `${Math.round(j.progress)}%` }} />
                            </div>
                            <span className="text-cv-cyan text-[11px] font-medium">{Math.round(j.progress)}%</span>
                          </div>
                        )}
                      </td>
                      <td className="px-3 py-3.5 text-right">{j.duration_sec != null ? `${j.duration_sec.toFixed(0)}s` : '—'}</td>
                      <td className="px-3 py-3.5 text-right">{people}</td>
                      <td className="px-3 py-3.5">
                        <div className="flex items-center justify-end gap-3">
                          {result.bar != null && (
                            <div className="h-1.5 w-16 bg-cv-border rounded-full overflow-hidden">
                              <div className="h-full bg-cv-accent" style={{ width: `${result.bar}%` }} />
                            </div>
                          )}
                          <span className={clsx('font-semibold text-right', result.bar != null ? 'text-cv-accent w-5' : 'text-cv-text')}>{result.text}</span>
                        </div>
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap cursor-default" onClick={e => e.stopPropagation()}>
                        {/* padded buttons give a bigger target, so a click near the icon never opens the row's sidebar */}
                        <button onClick={e => { e.stopPropagation(); setSelected(j); }}
                          className="text-cv-accent hover:text-cv-accentL hover:bg-cv-accent/10 active:scale-95 text-sm font-semibold px-3 py-2 rounded-lg transition-all align-middle">View</button>
                        <button onClick={e => { e.stopPropagation(); handleDelete(j); }}
                          disabled={busy === j.job_id || b === 'processing'}
                          className="ml-2 p-2.5 rounded-lg text-cv-sub hover:text-cv-red hover:bg-cv-red/10 active:scale-90 active:bg-cv-red/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cv-red/40 disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:active:scale-100 transition-all align-middle"
                          title="Delete">
                          {busy === j.job_id ? <Loader2 size={14} className="animate-spin" /> : <Trash2 size={14} />}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="px-5 py-3.5 flex items-center justify-between text-sm text-cv-sub">
            <span>Showing {rows.length} of {all.length} videos</span>
            <span>Newest first</span>
          </div>
        </div>
      </div>

      <AnimatePresence>
        {selected && <JobDrawer key={selected.job_id} job={selected} onClose={() => setSelected(null)} onChanged={refresh} />}
      </AnimatePresence>
    </AppShell>
  );
}
