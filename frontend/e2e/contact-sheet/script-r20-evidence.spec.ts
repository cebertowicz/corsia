import path from 'node:path';
import { test, expect } from '../support/test';
import { createSession, loginByUrl, sidebarThread } from '../support/corsia';
import { seed } from './script-approval-drawer';

test.use({ seedPerTest: true });
test.skip(!process.env.R20_EVIDENCE_OUT, 'Run with R20_EVIDENCE_OUT');
test('captures standard script head and unchanged fill head', async ({ page, request }) => {
  test.setTimeout(240000);
  const out = process.env.R20_EVIDENCE_OUT!;
  const open = await seed(page, request);
  const fillTitle = 'Saved login review';
  const fillThread = await createSession(request, fillTitle);
  for (const width of [320, 393, 1440]) {
    if (!process.env.R20_FILL_ONLY) for (const state of ['one', 'long']) {
      const shown = await page.context().newPage();
      await shown.setViewportSize({ width, height: 900 });
      await shown.emulateMedia({ colorScheme: 'light' });
      await open(shown, state);
      const dialog = shown.getByRole('dialog');
      await expect(dialog.locator('.drawer-head h2')).toHaveText('Script approval');
      await expect(dialog.locator('.decision-head')).toHaveCount(0);
      await expect(dialog.getByRole('button', { name: 'Done' })).toBeFocused();
      await shown.keyboard.press('Shift+Tab');
      await expect(dialog.getByRole('button', { name: 'Approve' })).toBeFocused();
      await shown.keyboard.press('Tab');
      await expect(dialog.getByRole('button', { name: 'Done' })).toBeFocused();
      await expect(dialog.locator('[data-drawer-handle]').first()).toBeVisible();
      await expect(dialog.locator('.decision-actions')).toBeVisible();
      const name = dialog.locator('.script-name');
      if (state === 'long') await expect(name).toHaveText('northwind_accounts_payable_quarter_end_reconciliation_and_vendor_statement_matching_report.py');
      await shown.screenshot({ path: path.join(out, `${state}-${width}-light-top.png`), animations: 'disabled' });
      if (width === 393 && state === 'long') {
        const body = dialog.locator('.drawer-body');
        await body.evaluate(el => { el.scrollTop = el.scrollHeight; });
        await expect(dialog.locator('.decision-actions')).toBeInViewport();
        const handle = dialog.locator('[data-drawer-handle]').first();
        const box = (await handle.boundingBox())!;
        await shown.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
        await shown.mouse.down();
        await shown.mouse.move(box.x + box.width / 2, box.y + box.height / 2 + 350, { steps: 8 });
        await shown.mouse.up();
        await expect(dialog).toHaveCount(0);
      }
      if (width === 393 && state === 'one') {
        await shown.route('**/api/host-access/leases**', async route => {
          if (route.request().method() === 'GET') await route.fulfill({ status: 503, body: 'offline' });
          else await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ state: 'awaiting_user' }) });
        });
        await dialog.getByRole('button', { name: 'Reject' }).click();
        await expect(dialog.locator('.script-stale')).toHaveText('Couldn’t check');
        await shown.screenshot({ path: path.join(out, 'stale-393-light-top.png'), animations: 'disabled' });
      }
      await shown.close();
    }
    const fill = await page.context().newPage();
    await fill.setViewportSize({ width, height: 900 });
    await fill.emulateMedia({ colorScheme: 'light' });
    await fill.route('**/api/host-access/leases**', async route => {
      if (route.request().method() !== 'GET') return route.fallback();
      const root = new URL(route.request().url()).searchParams.get('root_thread_id');
      const lease = { id: 'fill-r20', kind: 'fill', state: 'awaiting_user', thread_id: fillThread, root_thread_id: fillThread,
        agent: 'Bookkeeper', site: 'https://example.com', domain: 'example.com', fill_kind: 'login', username: 'me@example.com', item_label: null,
        revision: 1, application_hash: 'fill-hash', decision_capability: 'fill-decision', max_duration_seconds: 1800,
        requested_duration_seconds: null, duration_seconds: null, standing: false, expires_at: null,
        created_at: '2026-07-18T16:00:00.000Z', updated_at: '2026-07-18T16:00:00.000Z' };
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ leases: root === fillThread ? [lease] : [] }) });
    });
    await loginByUrl(fill, { waitForComposer: false });
    if (width <= 768) await fill.getByRole('button', { name: 'Toggle sidebar' }).click();
    await sidebarThread(fill, fillTitle).click();
    await fill.locator('.pending-request-trigger').click();
    const dialog = fill.getByRole('dialog');
    await expect(dialog.locator('.decision-head')).toBeVisible();
    await expect(dialog.locator('.drawer-head')).toHaveCount(0);
    await fill.screenshot({ path: path.join(out, `fill-${width}-light-top.png`), animations: 'disabled' });
    await fill.close();
  }
});
