import { test, expect } from './support/test';
import type { Locator, Page } from '@playwright/test';
import { createThread, openAppPastLanding } from './support/corsia';

const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const detail = {
 id: 'footer-decision', plan_id: 'plan-1', node_id: 'node-decision', source_node_id: 'node-source', thread_id: 'child',
 title: 'Choose the next step', context: 'Choose what happens next.', tradeoff: '', pick: 'one', recommendation: 'A',
 rationale: 'Ready to proceed.', other_enabled: true,
 options: [{ id: 'A', label: 'Proceed', detail: '' }, { id: 'B', label: 'Wait', detail: '' }],
 order_key: 0, revision: 3, raised_at: '2026-11-24T10:00:00Z', source,
};
const item = { key: 'decision:footer', external_id: detail.id, renderer: 'decision', kind: 'decision', title: detail.title, raised_at: detail.raised_at, source, open: null, rank: null, detail };
async function openItem(page: Page, width: number, shown: object) {
 await page.route('**/api/attention/queue**', async route => {
  if (!route.request().url().includes('view=activity')) return route.fallback();
  await route.fulfill({ json: { count: 1, items: [shown], ranker: null, notifications: { count: 0, items: [] } } });
 });
 await openAppPastLanding(page);
 if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
 await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
 if (width === 393) await page.locator('[data-activity-row]').filter({ hasText: detail.title }).click();
}
async function openDecision(page: Page, width: number, shown: object = item) {
 await openItem(page, width, shown);
 await expect(page.getByRole('heading', { name: detail.title })).toBeVisible();
}
for (const [name, width, height, colorScheme] of [
 ['393-light', 393, 852, 'light'], ['393-dark', 393, 852, 'dark'], ['1440-light', 1440, 900, 'light'],
] as const) {
 test(`@surface:attention decision options stay reachable above actions (${name})`, async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-desktop');
  await page.setViewportSize({ width, height });
  await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
  await openDecision(page, width);
  const options = page.getByRole('radio');
  for (let i = 0; i < await options.count(); i++) {
   await options.nth(i).scrollIntoViewIfNeeded();
   const option = (await options.nth(i).boundingBox())!;
   const action = (await page.getByRole('button', { name: 'Answer', exact: true }).boundingBox())!;
   expect(option.y + option.height).toBeLessThanOrEqual(action.y);
   await expect(options.nth(i)).toBeVisible();
  }
  await page.screenshot({ path: info.outputPath(`decision-footer-${name}.png`), animations: 'disabled' });
 });
}
for (const [name, keyboard] of [['keyboard-closed', 0], ['keyboard-open', 336]] as const) {
 test(`@surface:attention typing in Other keeps the whole box above the actions row (${name})`, async ({ page }, info) => {
  test.skip(info.project.name !== 'chromium-desktop');
  await page.setViewportSize({ width: 393, height: 852 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await openDecision(page, 393);
  await page.getByRole('radio', { name: 'Something else' }).check();
  const other = page.getByRole('textbox', { name: 'Your answer' });
  await other.focus();
  if (keyboard) {
   await page.setViewportSize({ width: 393, height: 852 - keyboard });
   await page.evaluate(() => document.documentElement.style.setProperty('--kb-toolbar-inset', '60px'));
  }
  await page.keyboard.type('Move it to the bottom, and make sure the owner can read this answer.');
  await expect.poll(async () => {
   const box = (await other.boundingBox())!;
   const footer = (await page.getByRole('button', { name: 'Answer', exact: true }).boundingBox())!;
   return box.y >= 0 && box.y + box.height <= footer.y;
  }).toBe(true);
  await page.screenshot({ path: info.outputPath(`decision-other-${name}.png`), animations: 'disabled' });
 });
}
// One unbroken string in every text an agent writes on the card, as a folder path is (#5087).
const long = (name: string) => `/Volumes/Work/Documents/${name}${'ClientProjectsSpringLaunch'.repeat(4)}/Budget`;
/** The pane an item's text is drawn in. */
const pane = (page: Page) => page.locator('[data-notice-scroll]').filter({ has: page.getByRole('heading', { name: detail.title }) });
/** Every text that runs past the card's edge, and every part of the card that scrolls sideways. */
const cutOff = (shown: Locator) => shown.evaluate(card => {
 const edge = card.getBoundingClientRect().right;
 const found: string[] = [];
 const texts = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
 while (texts.nextNode()) {
  const range = document.createRange();
  range.selectNodeContents(texts.currentNode);
  if ([...range.getClientRects()].some(box => box.right > edge + 1)) found.push(`text: ${texts.currentNode.textContent!.slice(0, 40)}`);
 }
 for (const part of [card, ...card.querySelectorAll('*')]) {
  if (part.scrollWidth > part.clientWidth + 1 && ['auto', 'scroll'].includes(getComputedStyle(part).overflowX)) found.push(`scrolls: ${part.className}`);
 }
 return found;
});
for (const [width, height] of [[1440, 900], [393, 852]] as const) {
 for (const [where, recommendation] of [['under its option', 'A'], ['on its own', '']] as const) {
  test(`@surface:attention a long path wraps inside the decision card, reason ${where} (${width})`, async ({ page }, info) => {
   test.skip(info.project.name !== 'chromium-desktop');
   await page.setViewportSize({ width, height });
   await page.emulateMedia({ reducedMotion: 'reduce' });
   await openDecision(page, width, { ...item, detail: {
    ...detail, recommendation, context: long('context'), tradeoff: long('tradeoff'), rationale: long('reason'),
    options: [{ id: 'A', label: 'Proceed', detail: long('detail') }, { id: 'B', label: long('label'), detail: '' }],
   } });
   await page.screenshot({ path: info.outputPath(`decision-long-${width}.png`), animations: 'disabled' });
   expect.soft(await cutOff(pane(page))).toEqual([]);
   await page.getByRole('radio', { name: 'Something else' }).check();
   await page.getByRole('textbox', { name: 'Your answer' }).fill(long('answer'));
   await page.screenshot({ path: info.outputPath(`decision-long-${width}-typed.png`), animations: 'disabled' });
   expect(await cutOff(pane(page))).toEqual([]);
  });
 }
 for (const [kind, renderer, own] of [
  ['task', 'task', { plan_id: 'plan-1', node_id: 'node-task', revision: 3, description: `1. Open ${long('steps')}\n2. Save the receipt.` }],
  ['message', 'held-reply', { id: 'held-1', thread_id: 'child', title: detail.title, text: long('text'), recipient: long('recipient'), provider: 'Email', error: null, raised_at: detail.raised_at, source }],
 ] as const) {
  test(`@surface:attention a long path wraps inside a waiting ${kind} (${width})`, async ({ page }, info) => {
   test.skip(info.project.name !== 'chromium-desktop');
   await page.setViewportSize({ width, height });
   await page.emulateMedia({ reducedMotion: 'reduce' });
   await openDecision(page, width, { ...item, key: `${kind}:long`, kind, renderer, detail: own });
   await page.screenshot({ path: info.outputPath(`decision-long-${width}-${kind}.png`), animations: 'disabled' });
   expect(await cutOff(pane(page))).toEqual([]);
  });
 }
 test(`@surface:attention a long path wraps in a task's steps beside its browser (${width})`, async ({ page, request }, info) => {
  test.skip(info.project.name !== 'chromium-desktop');
  await page.setViewportSize({ width, height });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  const browser_thread_id = await createThread(request, 'Shared browser');
  await openItem(page, width, { ...item, key: 'task:browser', kind: 'task', renderer: 'task',
   detail: { plan_id: 'plan-1', node_id: 'node-task', revision: 3, browser_thread_id, description: `1. Open ${long('steps')}\n2. Save the receipt.` } });
  // The steps are folded into the bar under the browser until its line is pressed.
  await page.locator('button.rb-dock-ask.collapsible').click();
  const steps = page.getByRole('region', { name: 'Task for you: steps' });
  await expect(steps).toBeVisible();
  await page.screenshot({ path: info.outputPath(`decision-long-${width}-browser-task.png`), animations: 'disabled' });
  expect(await cutOff(steps)).toEqual([]);
 });
}
