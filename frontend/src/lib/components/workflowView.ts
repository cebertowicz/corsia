import type { BarPoint } from './measurementBarChart';

export interface WorkflowRun {
  run_id: string;
  focus_node_id: string;
  plan_target: { thread_id: string; step_id: string | null } | null;
  started: string;
  version: string;
  version_id: string;
  agent: { id: string; label: string | null } | null;
  cost: number | null;
  worked: boolean | null;
  minutes: number | null;
  failed_step: string | null;
  caught: 'agent_closed' | 'sent_back' | 'corrected_later' | null;
  gate_rounds: number | null;
  corrections: number | null;
  finished: boolean;
  first_try: boolean | null;
  owner_measure: number | null;
}
export interface WeeklyWorkflow {
  start: string;
  version: string;
  version_id: string;
  runs: number;
  failed: number;
  measures: Record<Measure, MeasureValue>;
}
export interface MeasureValue { numerator: number | null; n: number; value: number | null }
export interface WorkflowVersion { id: string; label: string; started: string; runs: number; measures: Record<Measure, MeasureValue> }
/** `viewer` marks the person looking, whom the read calls "the user" for its agent readers. */
export interface WorkflowOwner { id: string; label: string; viewer?: boolean }
export interface WorkflowEntry {
  ref: string;
  name: string | null;
  owner: WorkflowOwner | null;
  runs: WorkflowRun[];
  history: WorkflowRun[];
  weekly: WeeklyWorkflow[];
  versions: WorkflowVersion[];
  measures: Record<Measure, MeasureValue>;
  agent_measures: Record<string, Record<Measure, MeasureValue>>;
  summary: string[];
  steps: string[];
  verdict: { word: string; reason: string; look: number; inputs: Record<string, unknown> } | null;
  test_start: string | null;
}
/** One row of the Workflows table: the figures the table shows, read over the same runs as the opened entry. */
export interface WorkflowRow {
  ref: string;
  name: string | null;
  owner: WorkflowOwner | null;
  /** Runs that started in the window. */
  runs: number;
  /** The scope's judged runs from the first. */
  history_runs: number;
  versions: number;
  version: { id: string; label: string; started: string };
  verdict: WorkflowEntry['verdict'];
  measures: Record<RowMeasure, MeasureValue>;
  /** Some of the window's runs are priced and some are not. */
  cost_partial: boolean;
}
/** One page of the table; `next_offset` is null on the last page. */
export interface WorkflowTable {
  window: { from: string; to: string };
  coverage: { under_workflow: number; all_tasks: number };
  workflows: WorkflowRow[];
  total: number;
  offset: number;
  next_offset: number | null;
}
/** One page of an opened workflow (`workflow=<ref>`): its entry with a page of its run history, in start order,
 * weekly points, versions and agents' figures. */
export interface WorkflowDetail {
  window: { from: string; to: string };
  workflows: (Omit<WorkflowEntry, 'runs' | 'history'> & { history: (WorkflowRun & { in_window: boolean })[] })[];
  total: number;
  offset: number;
  next_offset: number | null;
}
export type Measure = 'corrections' | 'gate_rounds' | 'first_try' | 'cost' | 'minutes' | 'owner_measure';
export type RowMeasure = 'first_try' | 'corrections' | 'gate_rounds' | 'cost';
export const measures: { key: Measure; label: string }[] = [
  { key: 'corrections', label: 'Your corrections per run' },
  { key: 'gate_rounds', label: 'Gate rounds per run' },
  { key: 'first_try', label: 'First-try success' },
  { key: 'cost', label: 'Cost per run' },
  { key: 'minutes', label: 'Agent working time per run' },
  { key: 'owner_measure', label: "Workflow owner's measure" },
];
export const caughtText: Record<NonNullable<WorkflowRun['caught']>, string> = {
  agent_closed: 'the agent closed it as failed', sent_back: 'you sent it back', corrected_later: 'corrected later',
};
export const dayName = (value: string) => new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' }).format(new Date(`${value}T00:00:00Z`));
export const agentName = (run: WorkflowRun) => run.agent?.label ?? '—';
/** The table's Owner cell; a dash only when no owner is recorded. */
export const ownerName = (owner: WorkflowOwner | null) => owner?.viewer ? 'You' : owner?.label ?? '—';
export const workflowName = (entry: { ref: string; name: string | null }) => entry.name ?? entry.ref;
export function value<M extends Measure>(measures: Record<M, MeasureValue>, measure: M): number | null {
  const result = measures[measure].value;
  return result === null ? null : measure === 'first_try' ? result * 100 : result;
}
export function format(value: number | null, measure: Measure): string {
  if (value === null) return '—';
  if (measure === 'cost') return `$${value.toFixed(2)}`;
  if (measure === 'first_try') return `${Math.round(value)}%`;
  return measure === 'minutes' ? `${value.toFixed(1)} min` : value.toFixed(1);
}
export function versions(entry: WorkflowEntry): string[] {
  return entry.versions.map((version) => version.id);
}
/** A shared weekly axis; values themselves are served by Measurement. `n` is the version's runs that week,
 * so a week it ran with nothing recorded reads as missing rather than as a week with no runs. */
export function chartPoints(entry: WorkflowEntry, version: string, measure: Measure): BarPoint[] {
  const starts = [...new Set(entry.weekly.map((point) => point.start))].sort();
  if (!starts.length) return [];
  const days: string[] = [];
  let at = new Date(`${starts[0]}T00:00:00Z`);
  const end = starts[starts.length - 1];
  while (at.toISOString().slice(0, 10) <= end) {
    days.push(at.toISOString().slice(0, 10));
    at = new Date(at.getTime() + 7 * 24 * 60 * 60 * 1000);
  }
  return days.map((start) => {
    const point = entry.weekly.find((item) => item.start === start && item.version_id === version);
    const observation = point?.measures[measure];
    const raw = observation?.value ?? null;
    return { start, n: point?.runs ?? 0, value: raw === null ? null : measure === 'first_try' ? raw * 100 : raw, ma: null };
  });
}
