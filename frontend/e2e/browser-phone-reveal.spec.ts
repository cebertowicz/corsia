import { test } from './support/test';
import { expect, type Page } from '@playwright/test';
import { colorAt } from './support/browserCanvas';
import { RED, openPane, phoneKeyboard, tapPage } from './support/phonePane';
import { startProbeServer } from './support/probeServer';

/** One painted frame of the pane: when, the drawn page's red field top, the canvas's place on screen, and its opacity. */
type Sample = { time: number; top: number; y: number; opacity: number };
type Sampling = { __samples: Sample[]; __sampling: boolean };

/**
 * Samples every frame the pane paints until `stop`. The field's top is read down the middle column of the canvas, in the
 * canvas's CSS pixels: where the drawn page has scrolled it. The canvas's own place is the keyboard lift.
 */
async function sampleFrames(page: Page) {
 await page.evaluate(() => {
  const canvas = document.querySelector<HTMLCanvasElement>('canvas[aria-label="Shared browser"]')!;
  const context = canvas.getContext('2d')!;
  const state = window as unknown as Sampling;
  state.__samples = [];
  state.__sampling = true;
  const tick = (time: number) => {
   const column = context.getImageData(Math.floor(canvas.width / 2), 0, 1, canvas.height).data;
   let row = 0;
   while (row < canvas.height && !(Math.abs(column[row * 4] - 200) < 30 && Math.abs(column[row * 4 + 1] - 60) < 30 && Math.abs(column[row * 4 + 2] - 60) < 30)) row++;
   const box = canvas.getBoundingClientRect();
   state.__samples.push({ time, top: row * box.height / canvas.height, y: box.y, opacity: Number(getComputedStyle(canvas).opacity) });
   if (state.__sampling) requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
 });
 return async () => page.evaluate(() => { const state = window as unknown as Sampling; state.__sampling = false; return state.__samples; });
}

/** The frames where the drawn page moved, each with how far: a JPEG edge wavers by a pixel or so, which is not a move. */
function moves(samples: Sample[]) {
 return samples.flatMap((sample, index) => index && Math.abs(sample.top - samples[index - 1].top) > 1.5 ? [{ index, step: Math.abs(sample.top - samples[index - 1].top) }] : []);
}

for (const motion of ['no-preference', 'reduce'] as const) test.describe(`a cut-off field's reveal, ${motion === 'reduce' ? 'reduced motion' : 'normal motion'}`, () => {
 test.use({ viewport: { width: 393, height: 852 } });
 test.describe.configure({ timeout: 120_000 });
 let probe: Awaited<ReturnType<typeof startProbeServer>>;
 test.beforeAll(async () => { probe = await startProbeServer(); });
 test.afterAll(async () => { await probe.close(); });

 for (const size of ['short', 'tall'] as const) {
  test(`a tap on a ${size} field the screen cuts ${motion === 'reduce' ? 'shows it inside a crossfade, never sliding' : 'scrolls the page in over many frames, in time'}`, async ({ page, request }, info) => {
   test.skip(info.project.name !== 'chromium-mobile', 'touch-viewer journey');
   await phoneKeyboard(page, false);
   await page.emulateMedia({ reducedMotion: motion });
   const canvas = await openPane(page, request, probe.origin, size === 'tall' ? 'cut-field&tall' : 'cut-field', [0.5, 0.99, RED]);
   const height = (await canvas.boundingBox())!.height;
   await expect.poll(() => colorAt(canvas, 0.5, 1 - 50 / height, RED), { timeout: 20_000 }).not.toEqual(RED);
   const stop = await sampleFrames(page);
   await page.waitForTimeout(300);
   await tapPage(page, canvas, 0.5, 1 - 15 / height);
   await expect(page.locator('[data-pane-field]')).toBeFocused();
   await page.waitForTimeout(1500);
   const samples = await stop();
   const moved = moves(samples);
   expect(moved.length, 'the drawn page moved').toBeGreaterThan(0);
   const first = moved[0].index - 1;
   const last = moved.at(-1)!.index;
   const distance = Math.abs(samples.at(-1)!.top - samples[first].top);
   const log = { distance, steps: moved.map(({ index, step }) => [Math.round(samples[index].time - samples[first].time), Math.round(step), samples[index].opacity]) };
   // Each drawn move as [ms after the last still frame, px, canvas opacity].
   info.annotations.push({ type: 'reveal steps', description: JSON.stringify(log) });
   // The field ends whole, 8 px above the page's foot: about 40 px for the short one, 320 for the tall one.
   expect(distance).toBeGreaterThan(size === 'tall' ? 280 : 30);
   if (motion === 'reduce') {
    // Every move of the drawn page and of the lift lands while the crossfade has the canvas clear: the frame painted just
    // before it or just after it shows the page faded out (the one before may still be fading out, the one after already
    // fading in). A jump shows the page visible on both.
    const clear = (index: number) => Math.min(samples[index - 1].opacity, samples[index].opacity);
    for (const { index } of moved) expect(clear(index), JSON.stringify(log)).toBeLessThanOrEqual(0.1);
    samples.forEach((sample, index) => { if (index && sample.y !== samples[index - 1].y) expect(clear(index)).toBeLessThanOrEqual(0.1); });
    return;
   }
   // No drawn frame carries more than two thirds of the move, it is drawn over at least 150 ms, and it ends within 400 ms
   // plus the longest wait between the stream's frames, since the last step can only show on the frame that carries it.
   // The stream can drop the page's frames (a loaded host sends about 7 a second), so the pane can see two of the
   // page's steps as one: the page itself never moves more than a third in one frame (browser_text_fields).
   const longestGap = Math.max(...moved.slice(1).map(({ index }, at) => samples[index].time - samples[moved[at].index].time), 0);
   expect(Math.max(...moved.map(({ step }) => step)), JSON.stringify(log)).toBeLessThanOrEqual(distance * 2 / 3);
   expect(samples[last].time - samples[first].time, JSON.stringify(log)).toBeGreaterThanOrEqual(150);
   expect(samples[last].time - samples[first].time, JSON.stringify(log)).toBeLessThanOrEqual(400 + longestGap);
  });
 }
});
