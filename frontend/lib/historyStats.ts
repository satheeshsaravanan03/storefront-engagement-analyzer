import type { AnalysisResult, JobSummary } from '@/lib/api';

export interface HistoryStat {
  label: string;
  value: number | string;
  accent: boolean;
}

const isMall = (job: JobSummary) => job.mode === 'places';
const isStalls = (job: JobSummary) => job.mode === 'stalls';   // open stalls: counted on their own, never as stand viewers
const browsedLabel = (n: number) => `${n} ${n === 1 ? 'person' : 'people'} browsed`;

/* Stand videos keep their own viewer and engagement totals.
   Mall videos add unique visitor identities, never shop entries and never a 0% engagement rate. */
export function historyStats(jobs: JobSummary[]): HistoryStat[] {
  const done = jobs.filter(job => job.status === 'done');
  const stand = done.filter(job => !isMall(job) && !isStalls(job));
  const mall = done.filter(isMall);
  const standViewers = stand.reduce((sum, job) => sum + job.viewers, 0);
  const engaged = stand.reduce((sum, job) => sum + job.engaged + job.strong, 0);
  const rate = standViewers > 0 ? Math.round((engaged / standViewers) * 100) : null;

  const visitorCounts = mall.map(job => job.visitor_count);
  const visitorsKnown = visitorCounts.every(count => typeof count === 'number');
  const uniqueVisitors = visitorsKnown
    ? visitorCounts.reduce<number>((sum, count) => sum + (count as number), 0)
    : null;
  const enteredCounts = mall.map(job => job.entered);
  const enteredKnown = mall.length > 0 && enteredCounts.every(count => typeof count === 'number');
  const entered = enteredKnown
    ? enteredCounts.reduce<number>((sum, count) => sum + (count as number), 0)
    : null;

  const videos: HistoryStat = { label: 'Videos analysed', value: done.length, accent: false };

  if (mall.length === 0) {
    return [
      videos,
      { label: 'Viewers detected', value: standViewers, accent: false },
      { label: 'Engaged or more', value: engaged, accent: true },
      { label: 'Engagement rate', value: `${rate ?? 0}%`, accent: false },
    ];
  }

  const visitors: HistoryStat = {
    label: 'Unique visitors',
    value: uniqueVisitors ?? '—',
    accent: stand.length === 0,
  };
  const shopEntries: HistoryStat | null = entered == null
    ? null
    : { label: 'Entered a shop', value: entered, accent: true };

  if (stand.length === 0) {
    return shopEntries ? [videos, visitors, shopEntries] : [videos, visitors];
  }

  const cards: HistoryStat[] = [
    videos,
    { label: 'Display viewers', value: standViewers, accent: false },
    visitors,
  ];
  if (rate != null) cards.push({ label: 'Display engagement', value: `${rate}%`, accent: false });
  else if (shopEntries) cards.push({ ...shopEntries, accent: false });
  return cards;
}

export interface RowSummary {
  type: string;
  count: string;
}

const peopleEntered = (n: number) => `${n} ${n === 1 ? 'person' : 'people'} entered`;
const viewerLabel = (n: number) => `${n} ${n === 1 ? 'viewer' : 'viewers'}`;

/* The line under the file name. Mall uses people who entered at least one shop, not shop entries added together. */
export function rowSummary(job: JobSummary): RowSummary {
  if (isStalls(job)) {
    const type = 'Open Stalls';
    if (job.status === 'error') return { type, count: '' };
    if (job.status !== 'done' || typeof job.browsers !== 'number') return { type, count: 'Waiting for results' };
    return { type, count: browsedLabel(job.browsers) };
  }
  const mall = isMall(job);
  const type = mall ? 'Mall Footfall' : 'Stand Attention';
  if (job.status === 'error') return { type, count: '' };
  if (job.status !== 'done') return { type, count: 'Waiting for results' };
  if (mall) {
    return typeof job.entered === 'number'
      ? { type, count: peopleEntered(job.entered) }
      : { type, count: 'Waiting for results' };
  }
  return typeof job.viewers === 'number'
    ? { type, count: viewerLabel(job.viewers) }
    : { type, count: 'Waiting for results' };
}

/* A live update replaces the previous snapshot. If a message arrives without shop results, keep the last ones. */
export function keepLiveSnapshot(previous: AnalysisResult | null, update: AnalysisResult): AnalysisResult {
  if (update.status === 'done' || update.live_places || !previous?.live_places) return update;
  return { ...update, live_places: previous.live_places };
}

/* The people column: display viewers for a stand video, unique visitors for a mall video. */
export function rowPeople(job: JobSummary): string {
  if (job.status !== 'done') return '—';
  if (isStalls(job)) return typeof job.stall_people === 'number' ? String(job.stall_people) : '—';
  if (isMall(job)) return typeof job.visitor_count === 'number' ? String(job.visitor_count) : '—';
  return String(job.viewers);
}

/* Stand rows keep the engagement bar. Mall rows show how many people entered a shop. */
export function rowResult(job: JobSummary): { bar: number | null; text: string } {
  if (job.status !== 'done') return { bar: null, text: '—' };
  if (isStalls(job)) return { bar: null, text: typeof job.browsers === 'number' ? `${job.browsers} browsed` : '—' };
  if (isMall(job)) {
    return { bar: null, text: typeof job.entered === 'number' ? `${job.entered} entered` : '—' };
  }
  const interested = job.engaged + job.strong;
  const bar = job.viewers > 0 ? Math.round((interested / job.viewers) * 100) : 0;
  return { bar, text: String(interested) };
}
