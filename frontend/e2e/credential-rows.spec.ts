import { test, expect } from './support/test';
import { loginByUrl, openSettings } from './support/corsia';

const selection = { everyone: false, projects: ['old'], outside: false, agents: ['agent-1'] };
const projects = [{ id: 'old', name: 'Archived project', status: 'archived' }];
const agents = [{ id: 'agent-1', title: 'Bookkeeper', project_id: null, project_status: 'active', active: 1 }];

test('login scope and usage remain visible with actions below at phone width', async ({ page }) => {
  await page.setViewportSize({ width: 393, height: 852 });
  await page.route('**/api/saved-logins', route => route.fulfill({ json: { logins: [
    { id: 'login-a', site: 'https://github.com', username: 'jordan@example.com', status: 'ok', last_used_at: null },
    { id: 'login-stale', site: 'https://accounts.example.com', username: 'finance@example.com', status: 'out_of_date', last_used_at: null },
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
  const stale = page.locator('[data-login="login-stale"]');
  const note = stale.locator('[data-row-note]');
  await expect(note).toHaveText('Out of date. It updates the next time you sign in there.');
  for (const width of [393, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 });
    const positions = await stale.evaluate((el) => {
      const meta = el.querySelector('.sub')!.getBoundingClientRect();
      const note = el.querySelector('[data-row-note]')!.getBoundingClientRect();
      const actions = el.querySelector('.actions')!.getBoundingClientRect();
      return { metaBottom: meta.bottom, noteTop: note.top, noteBottom: note.bottom, actionsTop: actions.top, actionsLeft: actions.left, noteRight: note.right };
    });
    expect(positions.noteTop).toBeGreaterThanOrEqual(positions.metaBottom - 1);
    if (width === 393) expect(positions.actionsTop).toBeGreaterThanOrEqual(positions.noteBottom - 1);
    else expect(positions.actionsLeft).toBeGreaterThanOrEqual(positions.noteRight - 1);
  }
});
