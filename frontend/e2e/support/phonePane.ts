// The phone viewer's shared-browser pane, as the phone sign-in specs drive it: a scripted keyboard, the host's field
// reports, and opening, tapping and dragging the probe page.
import { expect, type Locator, type Page } from '@playwright/test';
import { createSession, loginByUrl, sidebarThread } from './corsia';
import { colorAt } from './browserCanvas';

export const GREEN = [0, 200, 0];
export const RED = [200, 60, 60];
export const TEAL = [0, 120, 120];

/**
 * A scripted iPhone keyboard. Emulation has none, so focusing an editable element here does what iOS does: the visual
 * viewport loses the keyboard's height (its keys plus the form bar with up, down and done) while the window keeps its
 * size, and losing the focus gives the height back. With `reveal`, it also plays iOS scrolling the whole app up until
 * the focused field clears the keyboard, and back down once the keyboard closes.
 */
export async function phoneKeyboard(page: Page, reveal: boolean) {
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

export type ReportedField = { focused?: boolean; caret?: { top: number; bottom: number } };

/** Every field report the host sends the pane, in order: the last is what the pane holds now. */
export function watchFields(page: Page) {
 const reports: ReportedField[][] = [];
 page.on('websocket', socket => socket.on('framereceived', frame => {
  if (typeof frame.payload !== 'string') return;
  try { const message = JSON.parse(frame.payload); if (message.type === 'text_fields') reports.push(message.fields); } catch { /* frame is not JSON */ }
 }));
 return reports;
}

/** Opens the probe page with `query` in the pane, and waits until the canvas shows `ready`'s color at its point. */
export async function openPane(page: Page, request: Parameters<typeof createSession>[0], origin: string, query = 'signin-low',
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
export async function tapPage(page: Page, canvas: Locator, fx: number, fy: number) {
 const box = (await canvas.boundingBox())!;
 await page.touchscreen.tap(box.x + box.width * fx, box.y + box.height * fy);
}

/** Drags the page down by `distance` pixels with one finger, as a person pulls a page back. */
export async function dragDown(page: Page, canvas: Locator, distance: number) {
 const box = (await canvas.boundingBox())!;
 const cdp = await page.context().newCDPSession(page);
 const x = box.x + box.width / 2, y = box.y + 120;
 // One long move is a real drag; Chromium collapses synthetic intermediate moves (as in browser-pane-stress.spec.ts).
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y, id: 1 }] });
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y: y + distance, id: 1 }] });
 await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
}
