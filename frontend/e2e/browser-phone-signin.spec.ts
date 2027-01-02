import { test } from './support/test';
import { expect, type Locator, type Page } from '@playwright/test';
import { colorAt } from './support/browserCanvas';
import { GREEN, RED, TEAL, dragDown, openPane, phoneKeyboard, tapPage, watchFields } from './support/phonePane';
import { startProbeServer } from './support/probeServer';

async function typeInLowField(page: Page, canvas: Locator) {
 await tapPage(page, canvas, 0.5, 0.7);
 const input = page.locator('[data-pane-field]');
 await expect(input).toBeFocused();
 // Two characters at once arrive as a paste, the way a phone's Paste does.
 await page.keyboard.insertText('hi');
 await expect.poll(() => colorAt(canvas, 0.5, 0.7, [180, 225, 255]), { timeout: 20_000 }).toEqual([180, 225, 255]);
 return input;
}

/** Has the pane told of an open password step, as the host tells it; everything else stays the real stream. */
async function openPasswordStep(page: Page) {
 await page.routeWebSocket(url => /\/api\/browser\/[^/]+\/stream/.test(url.pathname), socket => {
  socket.connectToServer().onMessage(message => {
   socket.send(message);
   if (typeof message === 'string' && JSON.parse(message).type === 'browser_metadata') socket.send(JSON.stringify({ type: 'browser_password_page', visible: true }));
  });
 });
}

test.describe('phone sign-in in the shared browser', () => {
 test.use({ viewport: { width: 393, height: 852 } });
 test.describe.configure({ timeout: 120_000 });
 let probe: Awaited<ReturnType<typeof startProbeServer>>;
 test.beforeAll(async () => { probe = await startProbeServer(); });
 test.afterAll(async () => { await probe.close(); });

 test('a tapped field under the keyboard rises above it and takes a paste; the page settles back once it closes', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
  await phoneKeyboard(page, false);
  const canvas = await openPane(page, request, probe.origin);
  const resting = (await canvas.boundingBox())!;
  const input = await typeInLowField(page, canvas);
  const visible = await page.evaluate(() => visualViewport!.offsetTop + visualViewport!.height);
  // The page slides up over --dur-standard, so the field is measured once it has settled.
  await expect.poll(async () => { const field = (await input.boundingBox())!; return field.y + field.height; }).toBeLessThanOrEqual(visible);
  // The person's Done closes the keyboard; the page is back where it rests, and its buttons answer taps.
  await input.evaluate(node => (node as HTMLElement).blur());
  await expect.poll(async () => (await canvas.boundingBox())!.y).toBe(resting.y);
  await tapPage(page, canvas, 0.7, 0.84);
  // Colors are read beside each label, whose glyphs would skew a JPEG pixel.
  await expect.poll(() => colorAt(canvas, 0.55, 0.82, GREEN), { timeout: 20_000 }).toEqual(GREEN);
  await tapPage(page, canvas, 0.5, 1 - 38 / resting.height);
  await expect.poll(() => colorAt(canvas, 0.5 - 14 / resting.width, 1 - 38 / resting.height, [120, 0, 160]), { timeout: 20_000 }).toEqual([120, 0, 160]);
 });

 test('while a password step is open, a tap on a page button under the password notice presses it', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
  await phoneKeyboard(page, false);
  await openPasswordStep(page);
  const canvas = await openPane(page, request, probe.origin);
  const resting = (await canvas.boundingBox())!;
  const notice = page.locator('.password-notice');
  await expect(notice).toBeVisible({ timeout: 20_000 });
  const input = await typeInLowField(page, canvas);
  await expect(notice).toHaveCount(0);
  // Done closes the keyboard, and the notice comes back at the bottom edge, over the page's button there.
  await input.evaluate(node => (node as HTMLElement).blur());
  await expect(notice).toBeVisible();
  await expect.poll(async () => (await canvas.boundingBox())!.y).toBe(resting.y);
  const tap = { x: resting.x + resting.width / 2, y: resting.y + resting.height - 38 };
  const cover = (await notice.boundingBox())!;
  expect(tap.x > cover.x && tap.x < cover.x + cover.width && tap.y > cover.y && tap.y < cover.y + cover.height, 'the notice covers the button').toBe(true);
  await tapPage(page, canvas, 0.5, 1 - 38 / resting.height);
  await expect.poll(() => colorAt(canvas, 0.5 - 14 / resting.width, 1 - 38 / resting.height, [120, 0, 160]), { timeout: 20_000 }).toEqual([120, 0, 160]);
 });

 for (const field of ['field', 'note']) {
  test(`each tap on a ${field} the screen cuts shows it whole above an 8 px gap, again after the person pulls it back`, async ({ page, request }, info) => {
   test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
   await phoneKeyboard(page, false);
   const reports = watchFields(page);
   const canvas = await openPane(page, request, probe.origin, field === 'note' ? 'cut-field&note' : 'cut-field', [0.5, 0.99, RED]);
   const resting = (await canvas.boundingBox())!;
   const height = resting.height;
   const at = (fromBottom: number) => colorAt(canvas, 0.5, 1 - fromBottom / height, RED);
   for (const tap of ['first', 'second']) {
    await expect.poll(() => at(50), { timeout: 20_000, message: `cut before the ${tap} tap` }).not.toEqual(RED);
    await tapPage(page, canvas, 0.5, 1 - 15 / height);
    await expect(page.locator('[data-pane-field]')).toBeFocused();
    // The 60 px field ends 8 px above the page's bottom edge once the page's eased scroll is over: red at 50 and 12 px up,
    // the page at 4. Mid-scroll the field still reaches the edge.
    const isRed = async (fromBottom: number) => JSON.stringify(await at(fromBottom)) === JSON.stringify(RED);
    await expect.poll(async () => [await isRed(50), await isRed(12), await isRed(4)], { timeout: 20_000, message: `whole after the ${tap} tap` })
     .toEqual([true, true, false]);
    // Done closes the keyboard, the page's field keeps its focus, and the person pulls the page back down.
    await page.locator('[data-pane-field]').evaluate(node => (node as HTMLElement).blur());
    // The drag starts once the page has settled back where it rests, as the person sees it: a touch sent in the same
    // instant as the blur reaches no element at all in emulation.
    await expect.poll(async () => (await canvas.boundingBox())!.y).toBe(resting.y);
    const before = reports.length;
    await dragDown(page, canvas, 100);
    // A drag clears the pane's fields until the page settles and the host reports them again; the tap waits for that.
    await expect.poll(() => { const since = reports.slice(before); const cleared = since.findIndex(fields => !fields.length);
     return cleared >= 0 && since.slice(cleared + 1).some(fields => fields.length > 0); }, { timeout: 20_000 }).toBe(true);
   }
  });
 }

 test('a field the page focuses by itself is not scrolled', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
  await phoneKeyboard(page, false);
  const reports = watchFields(page);
  const canvas = await openPane(page, request, probe.origin, 'cut-field&autofocus', [0.5, 0.99, RED]);
  const height = (await canvas.boundingBox())!.height;
  await expect.poll(() => reports.at(-1)?.some(field => field.focused), { timeout: 20_000 }).toBe(true);
  await page.waitForTimeout(1500);
  expect(await colorAt(canvas, 0.5, 1 - 10 / height, RED)).toEqual(RED);
  expect(await colorAt(canvas, 0.5, 1 - 50 / height, RED)).not.toEqual(RED);
 });

 test('typing at the foot of a note taller than the room above the keyboard keeps its line in sight', async ({ page, request }, info) => {
  test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
  await phoneKeyboard(page, false);
  const reports = watchFields(page);
  const canvas = await openPane(page, request, probe.origin, 'tall-note', [0.5, 20 / 732, TEAL]);
  const height = (await canvas.boundingBox())!.height;
  // The note runs from 280 to 700 in the page; the tap lands on a line near its foot.
  await tapPage(page, canvas, 0.5, 680 / height);
  await expect(page.locator('[data-pane-field]')).toBeFocused();
  const lineClears = async () => {
   const caret = reports.at(-1)?.find(field => field.focused)?.caret;
   const keyboardTop = await page.evaluate(() => visualViewport!.offsetTop + visualViewport!.height);
   return caret ? keyboardTop - ((await canvas.boundingBox())!.y + caret.bottom) : null;
  };
  await page.keyboard.type('Q');
  await expect.poll(lineClears, { timeout: 20_000 }).toBeGreaterThanOrEqual(8);
  for (let line = 0; line < 8; line++) await page.keyboard.press('Enter');
  await expect.poll(lineClears, { timeout: 20_000 }).toBeGreaterThanOrEqual(8);
 });

 for (const reveal of [false, true]) {
  test(`after typing, a tap on a page button above the open keyboard reaches the page${reveal ? ' when iOS scrolled the app to the field' : ''}`, async ({ page, request }, info) => {
   test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
   await phoneKeyboard(page, reveal);
   const canvas = await openPane(page, request, probe.origin);
   await typeInLowField(page, canvas);
   await tapPage(page, canvas, 0.3, 0.605);
   await expect.poll(() => colorAt(canvas, 0.14, 0.59, GREEN), { timeout: 20_000 }).toEqual(GREEN);
  });
 }
});
