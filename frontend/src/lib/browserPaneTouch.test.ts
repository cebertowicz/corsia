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
  expect(input.getAttribute('aria-label')).toBe('Field on the page');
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
});
