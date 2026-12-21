import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { BrowserPaneTouch } from './browserPaneTouch';

vi.mock('./popoverMotion', () => ({ ms: (name: string) => (name === '--dur-tight' ? 120 : 0), cssVar: () => '' }));

/** One Web Animation the pane ran on the canvas; `end` finishes it, whenever the test says its clock got there. */
type Fade = { keyframes: unknown; options: KeyframeAnimationOptions; cancelled: boolean; end: () => void; finished: Promise<void>; cancel: () => void };

let reduced = true;
let wrapper: HTMLDivElement;
let canvas: HTMLCanvasElement;
let fades: Fade[];
// A finished fade's handler runs as a promise job.
const settle = async () => { await Promise.resolve(); await Promise.resolve(); };
const field = { x: 0, y: 500, width: 300, height: 40, kind: 'text' as const };
const at = (y: number) => [{ ...field, y, focused: true }];

beforeEach(() => {
 vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'performance'] });
 vi.stubGlobal('matchMedia', (query: string) => ({ matches: reduced && query.includes('reduce') }));
 wrapper = document.createElement('div');
 canvas = document.createElement('canvas');
 fades = [];
 canvas.animate = ((keyframes: unknown, options: KeyframeAnimationOptions) => {
  let end = () => {};
  const finished = new Promise<void>(resolve => { end = resolve; });
  const fade: Fade = { keyframes, options, cancelled: false, end: () => end(), finished, cancel: () => { fade.cancelled = true; } };
  fades.push(fade);
  return fade;
 }) as unknown as typeof canvas.animate;
 wrapper.append(canvas);
 document.body.append(wrapper);
});

afterEach(() => {
 reduced = true;
 vi.useRealTimers();
 vi.restoreAllMocks();
 vi.unstubAllGlobals();
 document.body.innerHTML = '';
});

/** A tapped field's pane, and the frames it has drawn, by name. */
function tapped() {
 const drawn: string[] = [];
 const touch = new BrowserPaneTouch(vi.fn());
 touch.setFields([field]);
 touch.tap({ x: 5, y: 505 }, canvas, { left: 0, top: 0, scale: 1 });
 return { touch, drawn, frame: (name: string) => touch.frame(() => drawn.push(name)) };
}

describe("a tapped field's reveal", () => {
 it('draws every frame as it comes for a viewer who did not ask for reduced motion: the host eases the page itself', () => {
  reduced = false;
  const { touch, drawn, frame } = tapped();
  frame('a');
  touch.setFields(at(300));
  frame('b');
  expect(drawn).toEqual(['a', 'b']);
 });

 it('holds frames until the report, then draws the latest at once when the field did not move', () => {
  const { touch, drawn, frame } = tapped();
  frame('a'); frame('b');
  expect(drawn).toEqual([]);
  touch.setFields(at(500));
  expect(drawn).toEqual(['b']);
  frame('c');
  expect(drawn).toEqual(['b', 'c']);
 });

 it('keeps holding through a report made before the page took the focus', () => {
  const { touch, drawn, frame } = tapped();
  frame('a');
  touch.setFields([field]);
  expect(drawn).toEqual([]);
  touch.setFields(at(500));
  expect(drawn).toEqual(['a']);
 });

 it('draws a moved page only once its fade-out has the page clear, however late that is, then fades it back in', async () => {
  const { touch, drawn, frame } = tapped();
  frame('before');
  touch.setFields(at(300));
  expect(drawn).toEqual([]);
  frame('scrolled');
  expect(fades).toHaveLength(1);
  expect(fades[0].keyframes).toEqual({ opacity: 0 });
  expect(fades[0].options).toEqual({ duration: 60, easing: 'ease-out', fill: 'forwards' });
  // No timer draws it: a script running late must not show the move after the fade's own clock has passed clear.
  vi.advanceTimersByTime(2000);
  frame('later');
  await settle();
  expect(drawn).toEqual([]);
  fades[0].end();
  await settle();
  expect(drawn).toEqual(['later']);
  expect(fades[1].keyframes).toEqual([{ opacity: 0, offset: 0 }]);
  expect(fades[1].options).toEqual({ duration: 60, easing: 'ease-out' });
  expect(fades[0].cancelled).toBe(true);
  // No keyboard here, so the lift does not change and runs no fade of its own.
  expect(fades).toHaveLength(2);
  expect(touch.focused).toBe(true);
  expect((wrapper.querySelector('[data-pane-field]') as HTMLElement).style.top).toBe('300px');
  frame('next');
  expect(drawn).toEqual(['later', 'next']);
 });

 it('starts the crossfade without a next frame when none comes, since the page may already have drawn its move', async () => {
  const { touch, drawn, frame } = tapped();
  frame('scrolled');
  touch.setFields(at(300));
  vi.advanceTimersByTime(199);
  expect(fades).toHaveLength(0);
  vi.advanceTimersByTime(1);
  expect(fades).toHaveLength(1);
  fades[0].end();
  await settle();
  expect(drawn).toEqual(['scrolled']);
 });

 it('draws what it holds when no report comes within a second, or when the input closes', () => {
  const first = tapped();
  first.frame('a');
  vi.advanceTimersByTime(999);
  expect(first.drawn).toEqual([]);
  vi.advanceTimersByTime(1);
  expect(first.drawn).toEqual(['a']);

  const second = tapped();
  second.frame('b');
  second.touch.close();
  expect(second.drawn).toEqual(['b']);
  second.frame('c');
  expect(second.drawn).toEqual(['b', 'c']);
 });
});

describe('the lift for a field the host scrolls into view', () => {
 // A 393 x 852 window whose pane starts 120 px down, a 732 px page in it, and a keyboard leaving 472 px above it.
 // The host marks the box its view cuts; the pane takes the mark rather than judging the box itself.
 const cut = { x: 0, y: 700, width: 300, height: 32, kind: 'textarea' as const, cut: true };
 // Where the host's ease leaves it: whole, a 420 px note, taller than the 352 px between the pane's top and the keyboard.
 // The reveal's own report carries no mark.
 const end = { x: 0, y: 300, width: 300, height: 420, kind: 'textarea' as const, focused: true };
 let lifts: string[];
 beforeEach(() => {
  vi.stubGlobal('innerHeight', 852);
  vi.stubGlobal('visualViewport', { height: 472, offsetTop: 0, addEventListener: () => {}, removeEventListener: () => {} });
  Object.defineProperties(canvas, { offsetTop: { value: 0 }, offsetHeight: { value: 732 } });
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 120, 393, 732));
  lifts = [];
  const set = wrapper.style.setProperty.bind(wrapper.style);
  vi.spyOn(wrapper.style, 'setProperty').mockImplementation((name, value, priority) => { if (name === '--pane-lift') lifts.push(String(value)); set(name, value, priority); });
 });
 const tapCut = (touch: BrowserPaneTouch) => { touch.setFields([cut, { ...end, y: 40, height: 44, focused: undefined }]); touch.tap({ x: 5, y: 710 }, canvas, { left: 0, top: 0, scale: 1 }); };

 it('moves once, to where the field ends, when the host reports it: never to the cut box first', () => {
  reduced = false;
  const touch = new BrowserPaneTouch(vi.fn());
  tapCut(touch);
  touch.fit();
  expect(lifts).toEqual([]);
  // A report from before the page took the focus says nothing about where the field ends.
  touch.setFields([cut]);
  expect(lifts).toEqual([]);
  touch.setFields([end]);
  // Its top meets the pane's top: 420 - 120. From the cut box it would have been the whole 380 the keyboard allows.
  expect(lifts).toEqual(['300px']);
 });

 it('keeps an open keyboard\'s lift as it is until then, and lifts from the cut box if no report comes within a second', () => {
  reduced = false;
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([cut, { ...cut, y: 400, height: 44, cut: undefined }]);
  touch.tap({ x: 5, y: 410 }, canvas, { left: 0, top: 0, scale: 1 });
  // A whole field lifts at once: 520 + 44 + 8 - 472.
  expect(lifts).toEqual(['100px']);
  touch.tap({ x: 5, y: 710 }, canvas, { left: 0, top: 0, scale: 1 });
  expect(lifts).toEqual(['100px']);
  vi.advanceTimersByTime(999);
  expect(lifts).toEqual(['100px']);
  vi.advanceTimersByTime(1);
  expect(lifts).toEqual(['100px', '380px']);
 });

 it('changes the lift under reduced motion only inside the reveal\'s crossfade: one fade for the tap', async () => {
  const touch = new BrowserPaneTouch(vi.fn());
  tapCut(touch);
  touch.frame(() => {});
  expect(wrapper.dataset.liftSwap).toBeUndefined();
  touch.setFields([end]);
  touch.frame(() => {});
  // The crossfade starts with the frame after the report, and the lift's own fade with it.
  expect(fades).toHaveLength(1);
  expect(lifts).toEqual(['300px']);
  expect(wrapper.dataset.liftSwap).toBe('a');
  fades[0].end();
  await settle();
  touch.setFields([end]);
  expect(lifts).toEqual(['300px', '300px']);
  expect(wrapper.dataset.liftSwap).toBe('a');
 });
});
