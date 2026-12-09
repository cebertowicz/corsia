import { test } from './support/test';
import { expect, type Locator, type Page } from '@playwright/test';
import { createSession, loginByUrl, sidebarThread } from './support/corsia';
import { colorAt } from './support/browserCanvas';
import { startProbeServer } from './support/probeServer';

const GREEN = [0, 200, 0];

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

async function openPane(page: Page, request: Parameters<typeof createSession>[0], origin: string) {
 const title = `phone-signin-${Date.now()}-${Math.random()}`;
 await createSession(request, title);
 await loginByUrl(page);
 await page.getByRole('button', { name: 'Toggle sidebar' }).click();
 await sidebarThread(page, title).click();
 await page.getByRole('button', { name: 'Toggle panel' }).click();
 await page.getByRole('button', { name: 'Open browser', exact: true }).click();
 const address = page.getByRole('textbox', { name: 'Browser address' });
 await address.fill(`${origin}/browser-pane-probe.html?signin-low`);
 const opened = page.waitForResponse(response => response.url().includes('/open') && response.url().includes('/api/browser/'));
 const fields = new Promise<void>(resolve => page.on('websocket', socket => socket.on('framereceived', frame => {
  if (typeof frame.payload !== 'string') return;
  try { const message = JSON.parse(frame.payload); if (message.type === 'text_fields' && message.fields.length) resolve(); } catch { /* frame is not JSON */ }
 })));
 await address.press('Enter');
 expect((await opened).status()).toBe(200);
 const canvas = page.locator('canvas[aria-label="Shared browser"]');
 await expect.poll(() => colorAt(canvas, 0.5, 0.7, [240, 240, 240]), { timeout: 30_000 }).toEqual([240, 240, 240]);
 await fields;
 return canvas;
}

/** Taps the page where the canvas draws it now, at fractions of the page's size. */
async function tapPage(page: Page, canvas: Locator, fx: number, fy: number) {
 const box = (await canvas.boundingBox())!;
 await page.touchscreen.tap(box.x + box.width * fx, box.y + box.height * fy);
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
