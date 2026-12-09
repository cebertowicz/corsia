import { keyMessage } from './browserPaneInput';
import { keyboardLift } from './browserPaneGeometry';
import type { PanePoint } from './browserPane';

export type TextFieldKind = 'text' | 'email' | 'number' | 'tel' | 'url' | 'search' | 'password' | 'one-time-code' | 'textarea' | 'editable';
export type TextField = PanePoint & { width: number; height: number; kind: TextFieldKind };

const kinds = new Set<TextFieldKind>(['text', 'email', 'number', 'tel', 'url', 'search', 'password', 'one-time-code', 'textarea', 'editable']);

/** A keyboard target for the streamed page. It keeps no text after forwarding an edit. */
export class BrowserPaneTouch {
 private fields: TextField[] = [];
 private input: HTMLInputElement | HTMLTextAreaElement | null = null;
 private page: HTMLElement | null = null;

 constructor(private readonly send: (message: object) => void, private readonly pointer: (event: PointerEvent) => void = () => {}) {}

 setFields(value: unknown): void {
  if (!Array.isArray(value)) return;
  this.fields = value.filter((field): field is TextField => field && typeof field === 'object' &&
   ['x', 'y', 'width', 'height'].every(key => typeof field[key] === 'number' && Number.isFinite(field[key])) &&
   field.width > 0 && field.height > 0 && kinds.has(field.kind));
 }

 clear(): void { this.fields = []; this.close(); }
 close(): void { this.input?.blur(); this.input?.remove(); this.input = null; this.fit(); }

 /**
  * Whether a tapped page field's input holds the focus, and with it the phone keyboard. A press elsewhere on the pane
  * leaves the focus there until the finger lifts: taking it at the press closes the keyboard mid-tap, and the page moves
  * under the finger before the release.
  */
 get focused(): boolean { return !!this.input && document.activeElement === this.input; }

 /** Raises the pane's page (its `--pane-lift`) so the focused field clears an open phone keyboard, and lowers it again once none covers it. */
 fit(): void {
  if (!this.page) return;
  const lift = Number.parseFloat(this.page.style.getPropertyValue('--pane-lift')) || 0;
  const box = this.focused ? this.input!.getBoundingClientRect() : null;
  const next = box ? keyboardLift({ top: box.top + lift, bottom: box.bottom + lift }, this.page.getBoundingClientRect().top) : 0;
  this.page.style.setProperty('--pane-lift', `${Math.round(next)}px`);
 }

 tap(point: PanePoint, canvas: HTMLCanvasElement, placement: {left: number; top: number; scale: number}): void {
  const field = this.fields.find(item => point.x >= item.x && point.x < item.x + item.width && point.y >= item.y && point.y < item.y + item.height);
  this.close();
  if (!field || !canvas.parentElement) return;
  const input = document.createElement(field.kind === 'textarea' || field.kind === 'editable' ? 'textarea' : 'input');
  // The invisible input sits on CORSIA's own page, so a password type or an autofill hint would offer
  // the phone's saved logins for whatever site the canvas draws. The field kind only picks the
  // keyboard layout, so every kind gets a plain text input and no autofill.
  if (input instanceof HTMLInputElement) input.type = 'text';
  input.dataset.paneField = '';
  input.inputMode = field.kind === 'one-time-code' ? 'numeric' : ['email', 'number', 'tel', 'url', 'search'].includes(field.kind) ? (field.kind === 'number' ? 'decimal' : field.kind) as HTMLInputElement['inputMode'] : 'text';
  input.autocomplete = 'off';
  input.autocapitalize = 'off';
  input.setAttribute('autocorrect', 'off');
  input.spellcheck = false;
  // Hidden by transparent paint, never opacity 0: iOS treats a fully transparent field as hidden and
  // offers no Paste menu on it, so a phone could type into the page but never paste (#3578).
  Object.assign(input.style, {
   position: 'absolute', left: `${canvas.offsetLeft + placement.left + field.x * placement.scale}px`, top: `${canvas.offsetTop + placement.top + field.y * placement.scale}px`,
   width: `${field.width * placement.scale}px`, height: `${field.height * placement.scale}px`, boxSizing: 'border-box', margin: '0', padding: '0',
   border: '0', outline: 'none', boxShadow: 'none', background: 'transparent', appearance: 'none', webkitAppearance: 'none',
   color: 'transparent', webkitTextFillColor: 'transparent', caretColor: 'transparent', webkitTapHighlightColor: 'transparent', fontSize: 'var(--text-input, 16px)',
   translate: '0 calc(-1 * var(--pane-lift, 0px))'
  });
  const forward = () => {
   const text = input.value;
   input.value = '';
   if (!text) return;
   if (text.length === 1) {
    this.key(text, 'keydown');
    this.key(text, 'keyup');
   } else this.send({ type: 'clipboard_paste', text });
  };
  let committedComposition = false;
  input.addEventListener('compositionstart', () => { committedComposition = false; });
  input.addEventListener('input', event => {
   const edit = event as InputEvent;
   if (edit.isComposing) return;
   if (committedComposition && ['insertFromComposition', 'insertCompositionText'].includes(edit.inputType)) input.value = '';
   else forward();
   committedComposition = false;
  });
  input.addEventListener('compositionend', () => { forward(); committedComposition = true; });
  input.addEventListener('keydown', event => {
   const keyboard = event as KeyboardEvent;
   if (keyboard.key !== 'Backspace' && keyboard.key !== 'Enter') return;
   event.preventDefault();
   this.key(keyboard.key, 'keydown');
  });
  input.addEventListener('keyup', event => {
   const keyboard = event as KeyboardEvent;
   if (keyboard.key === 'Backspace' || keyboard.key === 'Enter') { event.preventDefault(); this.key(keyboard.key, 'keyup'); }
  });
  input.addEventListener('beforeinput', event => {
   const kind = (event as InputEvent).inputType;
   if (kind === 'deleteContentBackward' || kind === 'insertLineBreak' || kind === 'insertParagraph') {
    event.preventDefault();
    const key = kind === 'deleteContentBackward' ? 'Backspace' : 'Enter';
    this.key(key, 'keydown'); this.key(key, 'keyup');
   }
  });
  input.addEventListener('blur', () => { input.value = ''; });
  input.addEventListener('pointerdown', event => {
   const pointer = event as PointerEvent;
   if (pointer.pointerType !== 'touch' || !pointer.isPrimary) return;
   this.pointer(pointer);
   const move = (next: PointerEvent) => { if (next.pointerId === pointer.pointerId) this.pointer(next); };
   const end = (next: PointerEvent) => {
    if (next.pointerId !== pointer.pointerId) return;
    window.removeEventListener('pointermove', move, true);
    window.removeEventListener('pointerup', end, true);
    window.removeEventListener('pointercancel', end, true);
    this.pointer(next);
   };
   window.addEventListener('pointermove', move, true);
   window.addEventListener('pointerup', end, true);
   window.addEventListener('pointercancel', end, true);
  });
  canvas.parentElement.appendChild(input);
  this.page = canvas.parentElement;
  this.input = input;
  input.focus({ preventScroll: true });
  this.fit();
 }

 private key(key: string, type: 'keydown' | 'keyup'): void {
  const keyCode = key === 'Backspace' ? 8 : key === 'Enter' ? 13 : 0;
  this.send(keyMessage(new KeyboardEvent(type, { key, code: keyCode ? key : '', keyCode })));
 }
}
