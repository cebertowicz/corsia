import { afterEach, describe, expect, it, vi } from 'vitest';
import { BrowserPaneTouch, type TextFieldKind } from './browserPaneTouch';
import phoneTyping from '../../../backend/tests/fixtures/browser_phone_typing.json';

afterEach(() => { document.body.innerHTML = ''; });

describe('touch keyboard target', () => {
 it.each([
  ['email', 'email', 'text', 'off'], ['tel', 'tel', 'text', 'off'],
  ['number', 'decimal', 'text', 'off'], ['one-time-code', 'numeric', 'text', 'off'],
  ['password', 'text', 'text', 'off'],
 ] satisfies [TextFieldKind, string, string, string][])('sets the %s field attributes', (kind, mode, type, autocomplete) => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector<HTMLInputElement>('input')!;
  expect(document.activeElement).toBe(input);
  expect([input.inputMode, input.type, input.autocomplete]).toEqual([mode, type, autocomplete]);
  expect(input.spellcheck).toBe(false);
  touch.close();
 });

 it.each([
  ['password', 'Password field on the page'], ['email', 'Email field on the page'], ['one-time-code', 'Code field on the page'], ['tel', 'Phone number field on the page'],
  ['url', 'Web address field on the page'], ['search', 'Search field on the page'], ['number', 'Number field on the page'], ['textarea', 'Text area on the page'],
  ['editable', 'Text area on the page'], ['text', 'Text field on the page'],
 ] satisfies [TextFieldKind, string][])('names the %s field by its kind', (kind, name) => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  expect(wrapper.querySelector('input, textarea')!.getAttribute('aria-label')).toBe(name);
  touch.close();
 });

 it('never invites autofill on a page field, even a password one', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind: 'password' }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector<HTMLInputElement>('input')!;
  // The input is CORSIA's own, so a password type or a saved-login hint would offer another site's secret.
  expect([input.type, input.autocomplete, input.getAttribute('name')]).toEqual(['text', 'off', null]);
  expect([input.autocapitalize, input.getAttribute('autocorrect'), input.spellcheck]).toEqual(['off', 'off', false]);
  touch.close();
 });

 it('emits the password input sequence replayed by the backend privacy test', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const send = vi.fn();
  const touch = new BrowserPaneTouch(send);
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind: 'password' }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector('input')!;
  input.value = 'x'; input.dispatchEvent(new InputEvent('input'));
  input.value = 'yz'; input.dispatchEvent(new InputEvent('input'));
  expect(send.mock.calls.map(([message]) => message)).toEqual(phoneTyping);
  expect(input.value).toBe('');
 });

 it.each(['password', 'text', 'textarea'] satisfies TextFieldKind[])('keeps the %s target paintless but not opacity 0, so iOS offers Paste, and forwards the paste', kind => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const send = vi.fn();
  const touch = new BrowserPaneTouch(send);
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector<HTMLInputElement | HTMLTextAreaElement>('[data-pane-field]')!;
  // iOS gives a field with opacity 0 no Paste menu (#3578); transparent paint hides it instead.
  expect(input.style.opacity).toBe('');
  expect([input.style.color, input.style.caretColor, input.style.backgroundColor, input.style.outline]).toEqual(['transparent', 'transparent', 'transparent', 'none']);
  expect(input.style.borderTopWidth || input.style.border).toMatch(/^0/);
  input.value = 'pasted value'; input.dispatchEvent(new InputEvent('input', { inputType: 'insertFromPaste' }));
  expect(send.mock.calls.map(([message]) => message)).toEqual([{ type: 'clipboard_paste', text: 'pasted value' }]);
  expect(input.value).toBe('');
 });

 it('forwards a completed composition once and clears the target', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const send = vi.fn();
  const touch = new BrowserPaneTouch(send);
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind: 'text' }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector('input')!;
  input.dispatchEvent(new CompositionEvent('compositionstart'));
  input.value = '世界';
  input.dispatchEvent(new InputEvent('input', { isComposing: true, inputType: 'insertCompositionText' }));
  input.dispatchEvent(new CompositionEvent('compositionend'));
  input.value = '世界';
  input.dispatchEvent(new InputEvent('input', { inputType: 'insertFromComposition' }));
  expect(send.mock.calls.map(([message]) => message)).toEqual([{ type: 'clipboard_paste', text: '世界' }]);
  expect(input.value).toBe('');
 });

 it('forwards delete and return, including input-only mobile events', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const send = vi.fn();
  const touch = new BrowserPaneTouch(send);
  touch.setFields([{ x: 0, y: 0, width: 100, height: 50, kind: 'textarea' }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector('textarea')!;
  input.dispatchEvent(new InputEvent('beforeinput', { inputType: 'deleteContentBackward', bubbles: true, cancelable: true }));
  input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
  input.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', bubbles: true, cancelable: true }));
  expect(send.mock.calls.map(([message]) => [message.eventType, message.key, message.keyCode, message.text])).toEqual([
   ['keyDown', 'Backspace', 8, ''], ['keyUp', 'Backspace', 8, ''],
   ['keyDown', 'Enter', 13, '\r'], ['keyUp', 'Enter', 13, ''],
  ]);
 });

 it('raises the page so the tapped field clears an open keyboard, and lowers it once the field closes', () => {
  vi.stubGlobal('innerHeight', 852);
  vi.stubGlobal('visualViewport', { height: 472, offsetTop: 0 });
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  // The page starts 120 px down the window. The input's drawn box is mid-move (the lift animates), so the fit must not read it.
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
   return this === wrapper ? new DOMRect(0, 120, 393, 732) : new DOMRect(40, 555, 300, 40);
  });
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([{ x: 0, y: 500, width: 300, height: 40, kind: 'password' }]);
  touch.tap({ x: 5, y: 505 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector('input')!;
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('196px');
  expect(input.style.translate).toBe('0 calc(-1 * var(--pane-lift, 0px))');
  expect(input.getAttribute('aria-label')).toBe('Password field on the page');
  touch.fit();
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('196px');
  // A banner drawn above the field pushes it 60 px down mid-typing: the input follows it and the page rises with it.
  touch.setFields([{ x: 0, y: 30, width: 300, height: 40, kind: 'email' }, { x: 0, y: 560, width: 300, height: 40, kind: 'password' }]);
  expect(input.style.top).toBe('560px');
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('256px');
  touch.close();
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('0px');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
 });
 it('follows the field the host flags as focused, not the nearest of its kind', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const touch = new BrowserPaneTouch(vi.fn());
  const field = (y: number, focused?: boolean) => ({ x: 0, y, width: 100, height: 40, kind: 'text' as const, ...(focused === undefined ? {} : { focused }) });
  touch.setFields([field(100), field(200), field(300)]);
  touch.tap({ x: 5, y: 205 }, canvas, { left: 0, top: 0, scale: 1 });
  const input = wrapper.querySelector('input')!;
  // A 60 px banner moves the tapped field to 260, so the field that was at 200 is the nearest one now.
  touch.setFields([field(160), field(260, true), field(360)]);
  expect(input.style.top).toBe('260px');
  // A report that flags none (the focus is between two reads) keeps the nearest field of its kind.
  touch.setFields([field(165), field(270), field(370)]);
  expect(input.style.top).toBe('270px');
  // A flag that is not a boolean drops its field.
  touch.setFields([field(100), { ...field(250), focused: 'yes' }]);
  expect(input.style.top).toBe('100px');
  touch.close();
 });

 it('never raises the canvas bottom above the keyboard top', () => {
  vi.stubGlobal('innerHeight', 852);
  vi.stubGlobal('visualViewport', { height: 472, offsetTop: 0 });
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  Object.defineProperties(canvas, { offsetTop: { value: 0 }, offsetHeight: { value: 732 } });
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 120, 393, 732));
  const touch = new BrowserPaneTouch(vi.fn());
  // The page's lowest field ends on its bottom edge (852): it would want 388 px, but 852 - 472 = 380 leaves no band. The
  // host would scroll a field that low; this page can't, so its report leaves it where it is.
  touch.setFields([{ x: 0, y: 688, width: 300, height: 44, kind: 'text' }]);
  touch.tap({ x: 5, y: 700 }, canvas, { left: 0, top: 0, scale: 1 });
  touch.setFields([{ x: 0, y: 688, width: 300, height: 44, kind: 'text', focused: true }]);
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('380px');
  touch.close();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
 });

 it('marks a raised page for the stylesheet, and under reduced motion flips a marker on each change that restarts the crossfade', () => {
  vi.stubGlobal('innerHeight', 852);
  vi.stubGlobal('visualViewport', { height: 472, offsetTop: 0 });
  let reduced = false;
  vi.stubGlobal('matchMedia', (query: string) => ({ matches: reduced && query.includes('reduce') }));
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 120, 393, 732));
  const touch = new BrowserPaneTouch(vi.fn());
  touch.setFields([{ x: 0, y: 500, width: 300, height: 40, kind: 'text' }]);
  touch.tap({ x: 5, y: 505 }, canvas, { left: 0, top: 0, scale: 1 });
  expect(wrapper.dataset.lifted).toBe('');
  expect(wrapper.dataset.liftSwap).toBeUndefined();
  touch.close();
  expect('lifted' in wrapper.dataset).toBe(false);
  reduced = true;
  touch.tap({ x: 5, y: 505 }, canvas, { left: 0, top: 0, scale: 1 });
  expect(wrapper.dataset.liftSwap).toBe('a');
  touch.fit();
  expect(wrapper.dataset.liftSwap).toBe('a');
  touch.close();
  expect(wrapper.dataset.liftSwap).toBe('b');
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
 });

 it('keeps the caret line of a note taller than the room above the keyboard in sight as the person types', () => {
  vi.stubGlobal('innerHeight', 852);
  vi.stubGlobal('visualViewport', { height: 472, offsetTop: 0 });
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  Object.defineProperties(canvas, { offsetTop: { value: 0 }, offsetHeight: { value: 732 } });
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => new DOMRect(0, 120, 393, 732));
  const touch = new BrowserPaneTouch(vi.fn());
  // A 420 px note at 180 in the page (300 to 720 in the window): the room between the pane top (120) and the keyboard (472) is 352.
  const note = (caret?: { top: number; bottom: number }) => ({ x: 0, y: 180, width: 300, height: 420, kind: 'textarea' as const, focused: true, ...(caret ? { caret } : {}) });
  touch.setFields([note({ top: 210, bottom: 230 })]);
  touch.tap({ x: 5, y: 215 }, canvas, { left: 0, top: 0, scale: 1 });
  // Without a caret low in it, the note rises only until its top meets the pane's top: 180.
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('180px');
  // A line that the 180 px lift already leaves above the keyboard (640 - 180 = 460) moves nothing.
  touch.setFields([note({ top: 500, bottom: 520 })]);
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('180px');
  // One line lower (660 in the window), the line rises to 8 px above the keyboard: 660 + 8 - 472 = 196, the note's top
  // now past the pane's top, which only a caret line may do.
  touch.setFields([note({ top: 520, bottom: 540 })]);
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('196px');
  touch.setFields([note({ top: 560, bottom: 580 })]);
  expect(wrapper.style.getPropertyValue('--pane-lift')).toBe('236px');
  touch.close();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
 });

 it('takes a caret line only from a multi-line field, and drops a field whose caret line is malformed', () => {
  const touch = new BrowserPaneTouch(vi.fn());
  const fields = (value: unknown) => { touch.setFields(value); return (touch as unknown as { fields: unknown[] }).fields.length; };
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'textarea', caret: { top: 5, bottom: 25 } }])).toBe(1);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'editable', caret: { top: 5, bottom: 25 } }])).toBe(1);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'password', caret: { top: 5, bottom: 25 } }])).toBe(0);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'text', caret: { top: 5, bottom: 25 } }])).toBe(0);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'textarea', caret: { top: 25, bottom: 5 } }])).toBe(0);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'textarea', caret: { top: '5', bottom: 25 } }])).toBe(0);
  expect(fields([{ x: 0, y: 0, width: 100, height: 40, kind: 'textarea', caret: null }])).toBe(0);
 });

 it('tells the pane each time a page field input takes or loses the focus', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const heard: boolean[] = [];
  const touch = new BrowserPaneTouch(vi.fn(), () => {}, focused => heard.push(focused));
  touch.setFields([{ x: 0, y: 0, width: 100, height: 40, kind: 'email' }, { x: 0, y: 50, width: 100, height: 40, kind: 'password' }]);
  touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 });
  touch.tap({ x: 5, y: 55 }, canvas, { left: 0, top: 0, scale: 1 });
  touch.close();
  expect(heard).toEqual([true, false, true, false]);
 });

 it('takes field reports and focus losses from the stream, and ends the input on a new page target or a failed stream', () => {
  const wrapper = document.createElement('div');
  const canvas = document.createElement('canvas'); wrapper.append(canvas); document.body.append(wrapper);
  const touch = new BrowserPaneTouch(vi.fn());
  const open = () => { touch.tap({ x: 5, y: 5 }, canvas, { left: 0, top: 0, scale: 1 }); return wrapper.querySelector('[data-pane-field]'); };
  expect(touch.handle({ type: 'text_fields', fields: [{ x: 0, y: 0, width: 100, height: 40, kind: 'text' }] })).toBe(true);
  expect(open()).not.toBeNull();
  expect(touch.handle({ type: 'text_field_blurred' })).toBe(true);
  expect(wrapper.querySelector('[data-pane-field]')).toBeNull();
  open();
  expect(touch.handle({ type: 'browser_state', state: 'no_browser_yet' })).toBe(false);
  expect(wrapper.querySelector('[data-pane-field]')).not.toBeNull();
  expect(touch.handle({ type: 'browser_state', state: 'error', reason: 'gone' })).toBe(false);
  expect(wrapper.querySelector('[data-pane-field]')).toBeNull();
  open();
  expect(touch.handle({ type: 'browser_target_changed' })).toBe(false);
  expect(wrapper.querySelector('[data-pane-field]')).toBeNull();
  // The new target's fields are not known yet, so a tap opens nothing.
  expect(open()).toBeNull();
  expect(touch.handle({ type: 'frame' })).toBe(false);
 });
});
