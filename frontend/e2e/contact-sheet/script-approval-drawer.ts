import { expect, type Page, type APIRequestContext } from '@playwright/test';
import { createThread, loginByUrl, sidebarThread } from '../support/corsia';
import { setDebugVersionOverlay } from '../support/heldComments';
import type { HostAccessScript, HostAccessScriptRule } from '../../src/lib/api/hostAccess';

// The script approval drawer (a script asking to run as the agent, with saved items and the rules that can start it) in the
// states its lists change with. Each state is its own chat with one pending script request. The request is a route mock of
// `GET /api/host-access/leases`, shaped as the backend returns it: each rule carries the names its source declares
// (`events.connectors.readable`), so no script, rule or saved item is created.
type Rule = HostAccessScriptRule;
const LABELS = { source_label: null, event_label: null, field_labels: {}, field_phrases: {}, value_labels: {} };
const rule = (connector: string, event_type: string, written_by: string | null, match: Rule['match'], labels: Partial<Rule>): Rule =>
  ({ connector, event_type, written_by, match, ...LABELS, ...labels });
const is = (field: string, value: unknown) => ({ field, op: 'eq', value });
const oneOf = (field: string, value: string[]) => ({ field, op: 'in', value });

const GITHUB = { source_label: 'GitHub' };
const PR_OPENED = rule('github', 'pr.opened', 'Release checks', [is('repo', 'example/weather-report'), is('draft', false)],
  { ...GITHUB, event_label: 'a pull request is opened', field_labels: { repo: 'the repository', draft: 'draft' },
    field_phrases: { draft: ['it’s a draft', 'it isn’t a draft'] } });
const WEATHER_KEY = { label: 'Weather service key', place: 'api.weather.example' };

const MANY: Rule[] = [
  PR_OPENED,
  rule('github', 'issue.labeled', 'Release checks', [is('repo', 'example/weather-report'), oneOf('labels', ['daily', 'urgent'])],
    { ...GITHUB, event_label: 'an issue gets a label', field_labels: { repo: 'the repository', labels: 'any of its labels' } }),
  rule('github', 'head.checks_completed', 'Release checks', [is('conclusion', 'failure')],
    { ...GITHUB, event_label: 'all checks finish on a pull request’s latest commit', field_labels: { conclusion: 'the result' } }),
  rule('github', 'issue_comment.created', 'Forecast questions', [oneOf('author_association', ['OWNER', 'MEMBER'])],
    { ...GITHUB, event_label: 'a comment is posted on an issue or pull request',
      field_labels: { author_association: 'the author’s role in the repository' },
      value_labels: { author_association: { OWNER: 'the owner', MEMBER: 'a member of the organization that owns it' } } }),
  rule('gmail', 'email.received', 'Inbox helper', [is('from_domain', 'weather.example')],
    { source_label: 'Gmail', event_label: 'an email arrives', field_labels: { from_domain: 'the sender’s domain' } }),
  rule('gmail', 'email.received', '', [is('from_address', 'alerts@weather.example')],
    { source_label: 'Gmail', event_label: 'an email arrives', field_labels: { from_address: 'the sender’s address' } }),
  rule('microsoft', 'email.received', 'Work inbox', [is('from', 'Weather Desk')],
    { source_label: 'Outlook', event_label: 'an email arrives', field_labels: { from: 'the sender' } }),
  rule('plan', 'plan.node_completed', 'Weekly planner', [is('node_id', 'weekly-forecast')],
    { source_label: 'Plan', event_label: 'a task is done', field_labels: { node_id: 'the task' } }),
  rule('plan', 'plan.review_requested', 'Weekly planner', [],
    { source_label: 'Plan', event_label: 'a task is sent for review' }),
  rule('library', 'library.pack_changed', 'Community updates', [],
    { source_label: 'Community', event_label: 'an update to something you installed from CORSIA’s community' }),
  rule('library', 'library.item_withdrawn', 'Community updates', [],
    { source_label: 'Community', event_label: 'a skill you installed is withdrawn' }),
  rule('measurement', 'measurement.movement_digest', 'Weekly planner', [is('scope', 'workspace')],
    { source_label: 'Measurement', event_label: 'a measure moves outside its normal range', field_labels: { scope: 'the scope it measures' },
      value_labels: { scope: { workspace: 'the workspace' } } }),
  rule('worker', 'result', 'Forecast questions', [],
    { source_label: 'Agent started by a trigger', event_label: 'the agent finishes with a result' }),
  rule('worker', 'no_result', 'Forecast questions', [],
    { source_label: 'Agent started by a trigger', event_label: 'the agent stops without a result' }),
];

// A short last word, so it fits beside "Northwind" at phone width whichever fonts the machine has.
const LONG_CHAT = 'Northwind regional supply cooperative: accounts payable quarter-end reconciliation and vendor statement audit';
const LONG_RULE = rule('github', 'pr.ready_for_review', LONG_CHAT, [
  is('repo', 'northwind-regional-supply-cooperative/accounts-payable-reconciliation-and-reporting-service'),
  { field: 'head_branch', op: 'prefix', value: 'release/accounts-payable-quarter-end-reconciliation-' },
], { ...GITHUB, event_label: 'a pull request is marked ready for review', field_labels: { repo: 'the repository', head_branch: 'the branch' } });

// A source CORSIA doesn't declare, an event a declared source doesn't name, and a field it doesn't name: each has a plain fallback.
const UNMAPPED: Rule[] = [
  rule('qa', 'route', 'Release checks', [{ field: 'code', op: 'present', value: null }], {}),
  rule('github', 'deployment.created', 'Release checks', [is('repo', 'example/weather-report')],
    { ...GITHUB, field_labels: { repo: 'the repository' } }),
  rule('github', 'pr.opened', 'Release checks', [is('repo', 'example/weather-report'), is('base_sha', '4f2a9c1')],
    { ...GITHUB, event_label: 'a pull request is opened', field_labels: { repo: 'the repository' } }),
];

type State = { title: string; script_chat?: string; script?: string; rules: Rule[]; items: HostAccessScript['saved_items']; approving?: boolean; cadence_seconds?: number;
  purpose: string; user_request: string; reviewer_reason: string };
const STATES: Record<string, State> = {
  one: { title: 'Weather reports', rules: [PR_OPENED], items: [WEATHER_KEY], cadence_seconds: 86400,
    purpose: 'Post a weather summary when the report changes', user_request: 'Share the latest forecast when a report is opened',
    reviewer_reason: 'The weather key goes only to the forecast service' },
  many: { title: 'Weather alerts setup', rules: MANY, items: [
    WEATHER_KEY,
    { label: 'Map tiles key', place: 'tiles.maps.example' },
    { label: 'Station login', place: null },
    { label: 'Alert pager key', place: 'pager.alerts.example' },
  ], purpose: 'Collect weather alerts from the team’s sources', user_request: 'Notify the team when a station needs attention',
    reviewer_reason: 'The request names the services used for the alerts' },
  long: { title: LONG_CHAT, script: 'northwind_accounts_payable_quarter_end_reconciliation_and_vendor_statement_matching_report.py',
    rules: [LONG_RULE], items: [{ label: 'Northwind accounts payable reporting service key', place: 'reporting.northwind-cooperative.example' }],
    purpose: 'Reconcile Northwind accounts payable and vendor statements at quarter end',
    user_request: 'Prepare the quarter-end reconciliation and vendor statement matching report',
    reviewer_reason: 'The reporting key goes only to the Northwind reporting service' },
  none: { title: 'Morning summary', rules: [], items: [], purpose: 'Prepare a morning summary',
    user_request: 'Summarize the team’s updates each morning', reviewer_reason: 'The script prepares the requested summary' },
  scheduled: { title: 'Daily weather summary', rules: [], items: [WEATHER_KEY], cadence_seconds: 86400,
    purpose: 'Prepare a daily weather summary', user_request: 'Share the forecast each morning',
    reviewer_reason: 'The weather key goes only to the forecast service' },
  unmapped: { title: 'Release checks', rules: UNMAPPED, items: [WEATHER_KEY], purpose: 'Check release events',
    user_request: 'Report the results of release checks', reviewer_reason: 'The script reports the checks to the team' },
  // Approve pressed and its answer not yet back: both buttons show they are working.
  pending: { title: 'Weather reports today', rules: [PR_OPENED], items: [WEATHER_KEY], approving: true,
    purpose: 'Post today’s forecast', user_request: 'Share today’s weather report', reviewer_reason: 'The weather key goes only to the forecast service' },
};

export const states = Object.keys(STATES);
export const scrollAnchor = '.pending-drawer .decision-body';

function request(threadId: string, { title, script_chat, script, rules, items, cadence_seconds, purpose, user_request, reviewer_reason }: State): HostAccessScript {
  const name = script ?? 'weather_report.py';
  return {
    id: `script-${threadId}`, kind: 'script', state: 'awaiting_user', thread_id: threadId, root_thread_id: threadId,
    application_hash: 'a'.repeat(64), decision_capability: 'decision-contact-sheet', rules_hash: 'rules-contact-sheet',
    saved_items: items, rules, script_name: name, script_path: `/workspace/scripts/${name}`, script_chat: script_chat ?? title,
    trigger: { cadence_seconds: cadence_seconds ?? null }, purpose, user_request, reviewer_reason,
    created_at: '2026-07-18T16:00:00.000Z', updated_at: '2026-07-18T16:00:00.000Z',
  } as HostAccessScript;
}

export async function seed(page: Page, api: APIRequestContext, overrides: Record<string, Partial<State>> = {}) {
  const scenarioStates = Object.fromEntries(Object.entries(STATES).map(([key, state]) => [key, { ...state, ...overrides[key] }]));
  // No build strip in any frame, whichever spec seeds this (the contact sheet, or a live or review run of the drawer),
  // by the means browser-save-offer.spec.ts uses.
  await setDebugVersionOverlay(api, false);
  const threads: Record<string, string> = {};
  for (const [state, { title }] of Object.entries(scenarioStates)) threads[state] = await createThread(api, title);
  async function open(target: Page, state: string = states[0]) {
    const threadId = threads[state];
    const { title, approving } = scenarioStates[state];
    const lease = request(threadId, scenarioStates[state]);
    await target.route('**/api/host-access/leases**', async (route) => {
      if (route.request().method() !== 'GET') return route.fallback();
      const root = new URL(route.request().url()).searchParams.get('root_thread_id');
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ leases: root === threadId ? [lease] : [] }) });
    });
    // The decision never answers, so the drawer stays as it is while Approve is in flight.
    if (approving) await target.route('**/api/host-access/leases/scripts/**', () => new Promise<void>(() => {}));
    await loginByUrl(target, { waitForComposer: false });
    if ((target.viewportSize()?.width ?? 0) <= 768) await target.getByRole('button', { name: 'Toggle sidebar' }).click();
    await sidebarThread(target, title).click();
    await target.locator('.pending-request-trigger').click();
    const dialog = target.getByRole('dialog');
    const approve = dialog.getByRole('button', { name: 'Approve' });
    await expect(approve).toBeEnabled();
    if (approving) {
      await approve.click();
      await expect(approve).toHaveAttribute('aria-busy', 'true');
    }
  }
  await open(page);
  return open;
}
