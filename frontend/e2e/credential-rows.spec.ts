import { test, expect } from './support/test';
import { loginByUrl, openSettings } from './support/corsia';

const selection = { everyone: false, projects: ['old'], outside: false, agents: ['agent-1'] };
const projects = [{ id: 'old', name: 'Archived project', status: 'archived' }];
const agents = [{ id: 'agent-1', title: 'Bookkeeper', project_id: null, project_status: 'active', active: 1 }];

test('login scope and usage remain visible with actions below at phone width', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 852 });
  await page.route('**/api/saved-logins', route => route.fulfill({ json: { logins: [
    { id: 'login-a', site: 'https://github.com', username: 'jordan@example.com', status: 'ok', last_used_at: null },
  ] } }));
  await page.route('**/api/credential-scope/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/choices')) return route.fulfill({ json: { logins: { 'login-a': { selection, revision: 1 } }, items: {}, app_keys: {}, app_projects: projects, project_names: { old: 'Archived project' }, agent_names: { 'agent-1': 'Bookkeeper' } } });
    return route.fulfill({ json: { projects, agents } });
  });
  await loginByUrl(page, { waitForComposer: false });
  await openSettings(page);
  await page.getByRole('button', { name: 'Credentials', exact: true }).click();
  const row = page.locator('[data-login="login-a"]');
  const usage = row.getByText('Archived project, Bookkeeper · Not used yet', { exact: true });
  await expect(usage).toBeVisible();
  const metrics = await usage.evaluate((el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const rects = [...range.getClientRects()];
    const container = el.closest('.sub')!.getBoundingClientRect();
    const actions = el.closest('[data-settings-row]')!.querySelector('.actions')!.getBoundingClientRect();
    return { contained: rects.every(r => r.left >= container.left - 1 && r.right <= container.right + 1 && r.bottom <= container.bottom + 1), textBottom: container.bottom, actionsTop: actions.top };
  });
  expect(metrics.contained).toBe(true);
  expect(metrics.actionsTop).toBeGreaterThanOrEqual(metrics.textBottom - 1);
});
