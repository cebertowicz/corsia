import { test } from './support/test';
import { expect, type Locator, type Page } from '@playwright/test';
import { createSession, loginByUrl, sidebarThread } from './support/corsia';
import { colorAt } from './support/browserCanvas';
import { startProbeServer } from './support/probeServer';

const GREEN = [0, 200, 0];
const RED = [200, 60, 60];
const TEAL = [0, 120, 120];

/**
 * A scripted iPhone keyboard. Emulation has none, so focusing an editable element here does what iOS does: the visual
 * viewport loses the keyboard's height (its keys plus the form bar with up, down and done) while the window keeps its
 * size, and losing the focus gives the height back. With `reveal`, it also plays iOS scrolling the whole app up until
 * the focused field clears the keyboard, and back down once the keyboard closes.
 */
async function phoneKeyboard(page: Page, reveal: boolean) {
 await page.addInitScript(revealField => {
  const KEYBOARD = 380;
  let covered = 0;
  const viewport = new EventTarget();
  Object.defineProperties(viewport, {
   width: { get: () => innerWidth }, height: { get: () => innerHeight - covered }, scale: { value: 1 },
   offsetLeft: { value: 0 }, offsetTop: { value: 0 }, pageLeft: { value: 0 }, pageTop: { get: () => scrollY },
  });
  Object.defineProperty(window, 'visualViewport', { configurable: true, value: viewport });
  const editable = (target: EventTarget | null) => target instanceof HTMLElement && target.matches('input, textarea, [contenteditable]');
  const keyboard = (height: number, field?: HTMLElement) => {
   covered = height;
   if (revealField) {
    const root = document.documentElement;
    root.style.translate = '';
    const shift = field ? field.getBoundingClientRect().bottom + 8 - (innerHeight - height) : 0;
    if (shift > 0) root.style.translate = `0 ${-shift}px`;
   }
   viewport.dispatchEvent(new Event('resize'));
  };
  document.addEventListener('focusin', event => { if (editable(event.target)) keyboard(KEYBOARD, event.target as HTMLElement); });
  document.addEventListener('focusout', event => { if (editable(event.target) && !editable(event.relatedTarget)) keyboard(0); });
 }, reveal);
}

type ReportedField = { focused?: boolean; caret?: { top: number; bottom: number } };

/** Every field report the host sends the pane, in order: the last is what the pane holds now. */
function watchFields(page: Page) {
 const reports: ReportedField[][] = [];
 page.on('websocket', socket => socket.on('framereceived', frame => {
  if (typeof frame.payload !== 'string') return;
  try { const message = JSON.parse(frame.payload); if (message.type === 'text_fields') reports.push(message.fields); } catch { /* frame is not JSON */ }
 }));
 return reports;
}

/** Opens the probe page with `query` in the pane, and waits until the canvas shows `ready`'s color at its point. */
async function openPane(page: Page, request: Parameters<typeof createSession>[0], origin: string, query = 'signin-low',
 ready: [number, number, number[]] = [0.5, 0.7, [240, 240, 240]]) {
 const title = `phone-signin-${Date.now()}-${Math.random()}`;
 await createSession(request, title);
 await loginByUrl(page);
 await page.getByRole('button', { name: 'Toggle sidebar' }).click();
 await sidebarThread(page, title).click();
 await page.getByRole('button', { name: 'Toggle panel' }).click();
 await page.getByRole('button', { name: 'Open browser', exact: true }).click();
 const address = page.getByRole('textbox', { name: 'Browser address' });
 await address.fill(`${origin}/browser-pane-probe.html?${query}`);
 const opened = page.waitForResponse(response => response.url().includes('/open') && response.url().includes('/api/browser/'));
 const fields = new Promise<void>(resolve => page.on('websocket', socket => socket.on('framereceived', frame => {
  if (typeof frame.payload !== 'string') return;
  try { const message = JSON.parse(frame.payload); if (message.type === 'text_fields' && message.fields.length) resolve(); } catch { /* frame is not JSON */ }
 })));
 await address.press('Enter');
 expect((await opened).status()).toBe(200);
 const canvas = page.locator('canvas[aria-label="Shared browser"]');
 await expect.poll(() => colorAt(canvas, ...ready), { timeout: 30_000 }).toEqual(ready[2]);
 await fields;
 return canvas;
}

/** Taps the page where the canvas draws it now, at fractions of the page's size. */
async function tapPage(page: Page, canvas: Locator, fx: number, fy: number) {
 const box = (await canvas.boundingBox())!;
 await page.touchscreen.tap(box.x + box.width * fx, box.y + box.height * fy);
}

/** Drags the page down by `distance` pixels with one finger, as a person pulls a page back. */
async function dragDown(page: Page, canvas: Locator, distance: number) {
 const box = (await canvas.boundingBox())!;
 const cdp = await page.context().newCDPSession(page);
 const x = box.x + box.width / 2, y = box.y + 120;
 // One long move is a real drag; Chromium collapses synthetic intermediate moves (as in browser-pane-stress.spec.ts).
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 1 }] });
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + distance, id: 1 }] });
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}

async function typeInLowField(page: Page, canvas: Locator) {
 await tapPage(page, canvas, 0.5, 0.7);
 const input = page.locator('[data-pane-field]');
 await expect(input).toBeFocused();
 // Two characters at once arrive as a paste, the way a phone's Paste does.
 await page.keyboard.insertText('hi');
 await expect.poll(() => colorAt(canvas, 0.5, 0.7, [180, 225, 255]), { timeout: 20_000 }).toEqual([180, 225, 255]);
 return input;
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
    // The 60 px field now ends 8 px above the page's bottom edge: red at 50 and 12 px up, the page at 4.
    await expect.poll(() => at(50), { timeout: 20_000, message: `whole after the ${tap} tap` }).toEqual(RED);
    expect(await at(12)).toEqual(RED);
    expect(await at(4)).not.toEqual(RED);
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
