import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { loginByUrl, openSettings, TEST_TOKEN } from '../support/corsia';
import { createAgent, createProject, selectProjectScope } from '../support/measurement-fixture';

function seed(...threads: string[]) {
 const python = process.env.CORSIA_E2E_BACKEND_PYTHON;
 const workspace = process.env.CORSIA_E2E_WORKSPACE;
 const state = process.env.CORSIA_E2E_STATE_DIR;
 if (!python || !workspace || !state || process.env.CORSIA_E2E_MOCK !== '1') throw new Error('Disposable e2e-local state is required');
 return JSON.parse(execFileSync(python, ['frontend/e2e/support/workflow-live-seed.py', ...threads], {
  cwd: path.resolve('..'), encoding: 'utf8',
  env: { ...process.env, PYTHONPATH: 'backend', CORSIA_WORKSPACE: workspace, CORSIA_STATE_DIR: state, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1' },
 }).trim().split('\n').at(-1)!) as { runs: string[]; detail: { phase: string; ref: string }[] };
}

test('an empty project shows the empty workflow state', async ({ page, request }) => {
 const project = await createProject(request, `Empty workflow proof ${Date.now()}`);
 await page.setViewportSize({ width: 1440, height: 1000 });
 await loginByUrl(page, { waitForComposer: false });
 await openSettings(page);
 await page.getByRole('link', { name: 'Measurement', exact: true }).click();
 await selectProjectScope(page, project.name);
 await expect(page.getByTestId('measurement-workflows')).toContainText('No work has run under a workflow yet');
});

test('workflow records reach the Measurement section and its plan', async ({ page, request }) => {
 test.setTimeout(360000);
 const project = await createProject(request, `Workflow proof ${Date.now()}`);
 const thread = await createAgent(request, 'Workflow proof agent', project.id);
 const second = await createAgent(request, 'Workflow second agent', project.id);
 const created = seed(thread, second);
 const query = `project=${project.id}&agent=none&grain=days&timezone=UTC&token=${encodeURIComponent(TEST_TOKEN)}`;
 const table = await request.get(`/api/measurement/workflows?${query}`);
 expect(table.ok()).toBeTruthy();
 const row = (await table.json()).workflows.find((item: { ref: string }) => item.ref === 'e2e-close');
 // One page holds the seed's whole history; the window's runs are the rows that say so.
 const response = await request.get(`/api/measurement/workflows?${query}&workflow=e2e-close&limit=500`);
 expect(response.ok()).toBeTruthy();
 const body = await response.json();
 expect(body.next_offset).toBeNull();
 const entry = body.workflows.find((item: { ref: string }) => item.ref === 'e2e-close');
 expect(entry).toBeTruthy();
 entry.runs = entry.history.filter((run: { in_window: boolean }) => run.in_window);
 const closeRuns = created.detail.filter((run) => run.ref === 'e2e-close').map((run) => run.phase);
 expect(row.history_runs).toBe(closeRuns.length);
 expect(row.runs).toBe(entry.runs.length);
 expect(entry.history.map((run: { run_id: string }) => run.run_id).sort()).toEqual(closeRuns.sort());
 expect(new Set(entry.history.map((run: { version_id: string }) => run.version_id)).size).toBe(2);
 expect(entry.history.some((run: { caught: string }) => run.caught === 'agent_closed')).toBeTruthy();
 expect(entry.history.some((run: { caught: string }) => run.caught === 'sent_back')).toBeTruthy();
 expect(entry.weekly.length).toBeGreaterThan(0);
 // The screen reads an opened workflow whole, in one request sized from its table row, because every page
 // re-reads the whole history. The row here claims more runs than a table page so the request's size shows it.
 const claimed = 5000;
 await page.route('**/api/measurement/workflows?**', async (route) => {
  if (new URL(route.request().url()).searchParams.has('workflow')) return route.continue();
  const fetched = await route.fetch();
  const json = await fetched.json();
  for (const item of json.workflows ?? []) if (item.ref === 'e2e-close') item.history_runs = claimed;
  await route.fulfill({ response: fetched, json });
 });
 const detailReads: URL[] = [];
 page.on('request', (sent) => {
  const url = new URL(sent.url());
  if (url.pathname === '/api/measurement/workflows' && url.searchParams.get('workflow') === 'e2e-close') detailReads.push(url);
 });
 await page.setViewportSize({ width: 1440, height: 1000 });
 await loginByUrl(page, { waitForComposer: false });
 await openSettings(page);
 await page.getByRole('link', { name: 'Measurement', exact: true }).click();
 await selectProjectScope(page, project.name);
 const section = page.getByTestId('measurement-workflows');
 await expect(section).toContainText('e2e-close');
 await section.getByRole('button', { name: 'e2e-close', exact: true }).click();
 const detail = page.getByTestId('workflow-detail');
 await expect(detail).toBeVisible();
 expect(detailReads.map((url) => [url.searchParams.get('offset'), url.searchParams.get('limit')])).toEqual([['0', String(claimed)]]);
 await page.unroute('**/api/measurement/workflows?**');
 await expect(detail).toContainText('Which step fails');
 await expect(page.getByRole('img', { name: /First-try success by week/ }).first()).toBeVisible();
 for (const version of entry.versions.slice(-2)) {
  const share = version.measures.first_try.value;
  if (share !== null) await expect(detail).toContainText(`${Math.round(share * 100)}%`);
 }
 const failedCount = detail.locator('tr').filter({ hasText: 'Gather statements' }).getByRole('button').first();
 await failedCount.scrollIntoViewIfNeeded();
 await failedCount.click();
 await expect(page.getByTestId('workflow-runs')).toContainText('Gather statements failed');
 await page.getByTestId('workflow-runs').getByRole('button').first().click();
 await expect(page.locator('.thread-plan-pane')).toBeVisible();
 await expect(page.locator('.thread-plan-pane')).toContainText('Gather statements');
});
