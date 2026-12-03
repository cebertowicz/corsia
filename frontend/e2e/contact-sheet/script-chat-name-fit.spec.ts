import path from 'node:path';
import { test, expect } from '../support/test';
import { seed } from './script-approval-drawer';

test.use({ seedPerTest: true });
test('fits chat names to the matching caption or their own line', async ({ page, request }) => {
  test.setTimeout(240000);
  const full = 'Northwind regional supply cooperative: accounts payable quarter-end reconciliation and vendor invoice matching';
  const open = await seed(page, request, { none: { title: full }, pending: { script_chat: '' } });
  for (const width of [380, 393, 1440]) {
    const shown = await page.context().newPage();
    await shown.setViewportSize({ width, height: 900 });
    await open(shown, 'scheduled');
    await expect(shown.locator('.explainer-chat')).toHaveText('Daily weather summary');
    await shown.close();
    const matched = await page.context().newPage();
    await matched.setViewportSize({ width, height: 900 });
    await open(matched, 'long');
    await expect.poll(async () => {
      const first = await matched.locator('.explainer-chat').textContent();
      const caption = await matched.locator('.named-chat .chat-name').textContent();
      return caption === `Set up in the chat “${first}”`;
    }).toBe(true);
    console.log('R19 matched', width, await matched.locator('.explainer-chat').textContent());
    await matched.close();
    const alone = await page.context().newPage();
    await alone.setViewportSize({ width, height: 900 });
    await open(alone, 'none');
    await expect(alone.locator('.named-chat')).toHaveCount(0);
    if (width < 1440) await expect(alone.locator('.explainer-chat')).toContainText('…');
    await expect.poll(() => alone.locator('.quoted-chat').evaluate(el => el.getBoundingClientRect().width <= el.closest('.decision-body')!.getBoundingClientRect().width)).toBe(true);
    expect(await alone.locator('.quoted-chat').evaluate(el => el.getClientRects().length)).toBe(1);
    console.log('R19 alone', width, await alone.locator('.explainer-chat').textContent());
    if (process.env.R19_EVIDENCE_OUT && width < 1440) {
      for (const theme of ['light', 'dark'] as const) {
        await alone.emulateMedia({ colorScheme: theme });
        await alone.screenshot({ path: path.join(process.env.R19_EVIDENCE_OUT, `${width}-${theme}-long-no-caption.png`), animations: 'disabled' });
      }
    }
    await alone.close();
    if (process.env.R19_EVIDENCE_OUT && width < 1440) {
      const unnamed = await page.context().newPage();
      await unnamed.setViewportSize({ width, height: 900 });
      await unnamed.emulateMedia({ colorScheme: 'light' });
      await open(unnamed, 'pending');
      await expect(unnamed.locator('.explainer')).toContainText('the unnamed chat');
      await unnamed.screenshot({ path: path.join(process.env.R19_EVIDENCE_OUT, `${width}-light-unnamed-chat.png`), animations: 'disabled' });
      await unnamed.close();
    }
  }
});
