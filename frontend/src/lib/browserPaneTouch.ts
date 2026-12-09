import { keyMessage, reducedMotion } from './browserPaneInput';
import { keyboardLift, watchKeyboard } from './browserPaneGeometry';
import { cssVar, ms } from './popoverMotion';
import type { PanePoint } from './browserPane';

export type TextFieldKind = 'text' | 'email' | 'number' | 'tel' | 'url' | 'search' | 'password' | 'one-time-code' | 'textarea' | 'editable';
/** `caret` is the line the caret is on, top and bottom in page pixels: the host sends it only for a focused multi-line field. */
export type TextField = PanePoint & { width: number; height: number; kind: TextFieldKind; focused?: boolean; caret?: { top: number; bottom: number } };

const kinds = new Set<TextFieldKind>(['text', 'email', 'number', 'tel', 'url', 'search', 'password', 'one-time-code', 'textarea', 'editable']);
const multiLine = (kind: TextFieldKind) => kind === 'textarea' || kind === 'editable';
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
// What a screen reader says for the input, by what the page asks for there.
const names: Record<TextFieldKind, string> = {
 password: 'Password field on the page', email: 'Email field on the page', 'one-time-code': 'Code field on the page', tel: 'Phone number field on the page',
 url: 'Web address field on the page', search: 'Search field on the page', number: 'Number field on the page', textarea: 'Text area on the page',
 editable: 'Text area on the page', text: 'Text field on the page'
};
type Placement = { left: number; top: number; scale: number };
// Longest a reduced-motion tap holds the stream's frames for the host's reveal, and waits for the frame after it.
const HOLD_MS = 1000;
const NEXT_FRAME_MS = 200;

/** Lays the input over where the canvas draws the field, at the page's unraised place. */
function place(input: HTMLElement, field: TextField, canvas: HTMLCanvasElement, placement: Placement): void {
 Object.assign(input.style, {
  left: `${canvas.offsetLeft + placement.left + field.x * placement.scale}px`, top: `${canvas.offsetTop + placement.top + field.y * placement.scale}px`,
  width: `${field.width * placement.scale}px`, height: `${field.height * placement.scale}px`
 });
}

/** A keyboard target for the streamed page. It keeps no text after forwarding an edit. */
export class BrowserPaneTouch {
 private fields: TextField[] = [];
 private input: HTMLInputElement | HTMLTextAreaElement | null = null;
 private page: HTMLElement | null = null;
 private placed: { field: TextField; canvas: HTMLCanvasElement; placement: Placement } | null = null;
 private lift = 0;
 private hold: { field: TextField; draw: (() => void) | null; moved: boolean; fading: boolean } | null = null;
 private timers: ReturnType<typeof setTimeout>[] = [];

 /** `onfocus` hears whether a page field's input holds the focus, each time that changes. */
 constructor(private readonly send: (message: object) => void, private readonly pointer: (event: PointerEvent) => void = () => {},
  private readonly onfocus: (focused: boolean) => void = () => {}) {}

 setFields(value: unknown): void {
  if (!Array.isArray(value)) return;
  this.fields = value.filter((field): field is TextField => field && typeof field === 'object' &&
   ['x', 'y', 'width', 'height'].every(key => finite(field[key])) &&
   field.width > 0 && field.height > 0 && kinds.has(field.kind) && (field.focused === undefined || typeof field.focused === 'boolean') &&
   (field.caret === undefined || (multiLine(field.kind) && finite(field.caret?.top) && finite(field.caret?.bottom) && field.caret.bottom > field.caret.top)));
  const hold = this.hold;
  if (!hold || hold.fading) { this.follow(); return; }
  if (hold.moved) return;
  const focused = this.fields.find(field => field.focused);
  // A report with no focused field came before the page took the focus: the reveal is still to come.
  if (!focused) { this.follow(); return; }
  if (Math.abs(focused.x - hold.field.x) + Math.abs(focused.y - hold.field.y) <= 0.5) { this.follow(); this.release(); return; }
  // The page moved: the frame after this report shows it there, or, if it came first, nothing more may come.
  hold.moved = true;
  this.later(() => this.crossfade(), NEXT_FRAME_MS);
 }

 /**
  * Draws a stream frame, or keeps the latest one while a reduced-motion tap's reveal comes in. The host moves that page at
  * once, so the pane shows the move inside a crossfade instead of in one drawn frame.
  */
 frame(draw: () => void): void {
  if (!this.hold) { draw(); return; }
  this.hold.draw = draw;
  if (this.hold.moved) this.crossfade();
 }

 /** Watches whether a phone keyboard covers the window and keeps the field clear of it; returns the stop. */
 watchKeyboard(onchange: (open: boolean) => void): () => void {
  return watchKeyboard(open => { onchange(open); this.fit(); });
 }

 /**
  * Fades the page out, draws the held frame once it is clear and fades it back in, over --dur-tight. The page stays clear
  * until that frame is drawn, however late this script runs: a timer racing the fade's own clock showed the move. Both
  * halves only ever lower the opacity the lift's crossfade (the stylesheet's) gives the page, so a lift change that lands
  * meanwhile stays hidden too.
  */
 private crossfade(): void {
  if (!this.hold || this.hold.fading || !this.page) return;
  this.hold.fading = true;
  // The input moves to the field now; a lift change that makes starts the stylesheet's crossfade for it.
  this.follow();
  const layers = [...this.page.querySelectorAll<HTMLElement>('canvas, .agent-field-marker')];
  const half = { duration: ms('--dur-tight') / 2, easing: cssVar('--ease-snap') || 'ease-out' };
  const out = layers.map(layer => layer.animate({ opacity: 0 }, { ...half, fill: 'forwards' }));
  const clear = () => {
   this.release();
   for (const layer of layers) layer.animate([{ opacity: 0, offset: 0 }], half);
   out.forEach(fade => fade.cancel());
  };
  if (out.length) out[0].finished.then(clear, clear); else clear();
 }

 private release(): void {
  const draw = this.hold?.draw;
  this.hold = null;
  this.timers.forEach(clearTimeout);
  this.timers = [];
  draw?.();
 }

 private later(run: () => void, wait: number): void { this.timers.push(setTimeout(run, Math.max(0, wait))); }

 /**
  * Takes the stream messages about the page's fields (their boxes, and the page moving its focus away); true when one was
  * that. A new page target or a failed stream also ends the field input, but the pane has more to do for those, so they
  * return false.
  */
 handle(message: Record<string, unknown>): boolean {
  if (message.type === 'text_fields') this.setFields(message.fields);
  else if (message.type === 'text_field_blurred') this.close();
  else if (message.type === 'browser_target_changed') this.clear();
  else if (message.type === 'browser_state' && message.state === 'error') this.close();
  return message.type === 'text_fields' || message.type === 'text_field_blurred';
 }

 /**
  * Keeps an open input on its field when the page moves it (a banner drawn above it, say): the field the host says holds
  * the page's focus is the same field, and the page is raised again for where it now sits. A report that flags none
  * (the focus is between two reads) falls back to the same kind of field nearest its last place.
  */
 private follow(): void {
  if (!this.input || !this.placed) return;
  const { field: last, canvas, placement } = this.placed;
  const distance = (field: TextField) => Math.abs(field.x - last.x) + Math.abs(field.y - last.y);
  const next = this.fields.find(field => field.focused) ?? this.fields.filter(field => field.kind === last.kind).sort((a, b) => distance(a) - distance(b))[0];
  if (!next) return;
  this.placed.field = next;
  place(this.input, next, canvas, placement);
  this.fit();
 }

 clear(): void { this.fields = []; this.close(); }
 close(): void { this.release(); this.input?.blur(); this.input?.remove(); this.input = null; this.placed = null; this.fit(); }

 /**
  * Whether a tapped page field's input holds the focus, and with it the phone keyboard. A press elsewhere on the pane
  * leaves the focus there until the finger lifts: taking it at the press closes the keyboard mid-tap, and the page moves
  * under the finger before the release.
  */
 get focused(): boolean { return !!this.input && document.activeElement === this.input; }

 /** Raises the pane's page (its `--pane-lift`) so the focused field clears an open phone keyboard, and lowers it again once none covers it. */
 fit(): void {
  if (!this.page) return;
  // Measured from the input's own placement, not its drawn box: the lift animates, so the box can be mid-move.
  const pageTop = this.page.getBoundingClientRect().top;
  const top = this.focused ? pageTop + (Number.parseFloat(this.input!.style.top) || 0) : null;
  // Never so far that the canvas's bottom edge rises above the keyboard's top: no empty band under the page. The canvas's
  // layout box is read, not its drawn one, because the drawn one moves with the lift.
  const bottom = this.placed ? pageTop + this.placed.canvas.offsetTop + this.placed.canvas.offsetHeight : Infinity;
  // A multi-line field's caret line, placed as the field is, so typing in a field taller than the room stays in sight.
  const placed = this.placed;
  const caret = placed?.field.caret;
  const pageY = (y: number) => pageTop + placed!.canvas.offsetTop + placed!.placement.top + y * placed!.placement.scale;
  const line = caret ? { top: pageY(caret.top), bottom: pageY(caret.bottom) } : undefined;
  const next = top === null ? 0 : Math.round(keyboardLift({ top, bottom: top + (Number.parseFloat(this.input!.style.height) || 0) }, pageTop, window.visualViewport, bottom, line));
  this.page.style.setProperty('--pane-lift', `${next}px`);
  // The stylesheet times a rise and a fall apart, and under reduced motion crossfades each change instead of sliding it.
  if (next > 0) this.page.dataset.lifted = ''; else delete this.page.dataset.lifted;
  if (next !== this.lift && reducedMotion()) this.page.dataset.liftSwap = this.page.dataset.liftSwap === 'a' ? 'b' : 'a';
  this.lift = next;
 }

 tap(point: PanePoint, canvas: HTMLCanvasElement, placement: Placement): void {
  const field = this.fields.find(item => point.x >= item.x && point.x < item.x + item.width && point.y >= item.y && point.y < item.y + item.height);
  this.close();
  if (!field || !canvas.parentElement) return;
  const input = document.createElement(field.kind === 'textarea' || field.kind === 'editable' ? 'textarea' : 'input');
  // The invisible input sits on CORSIA's own page, so a password type or an autofill hint would offer
  // the phone's saved logins for whatever site the canvas draws. The field kind only picks the
  // keyboard layout, so every kind gets a plain text input and no autofill.
  if (input instanceof HTMLInputElement) input.type = 'text';
  input.dataset.paneField = '';
  input.setAttribute('aria-label', names[field.kind]);
  input.inputMode = field.kind === 'one-time-code' ? 'numeric' : ['email', 'number', 'tel', 'url', 'search'].includes(field.kind) ? (field.kind === 'number' ? 'decimal' : field.kind) as HTMLInputElement['inputMode'] : 'text';
  input.autocomplete = 'off';
  input.autocapitalize = 'off';
  input.setAttribute('autocorrect', 'off');
  input.spellcheck = false;
  // Hidden by transparent paint, never opacity 0: iOS treats a fully transparent field as hidden and
  // offers no Paste menu on it, so a phone could type into the page but never paste (#3578).
  place(input, field, canvas, placement);
  Object.assign(input.style, {
   position: 'absolute', boxSizing: 'border-box', margin: '0', padding: '0',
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
  input.addEventListener('focus', () => this.onfocus(true));
  input.addEventListener('blur', () => { input.value = ''; this.onfocus(false); });
  input.addEventListener('pointerdown', event => this.relayTouch(event as PointerEvent));
  canvas.parentElement.appendChild(input);
  this.page = canvas.parentElement;
  this.input = input;
  this.placed = { field, canvas, placement };
  // The tap told the host the viewer's reduced motion (BrowserPaneInput), so the host will move the page at once if the
  // field is cut off: frames wait for its report.
  if (reducedMotion()) {
   this.hold = { field, draw: null, moved: false, fading: false };
   this.later(() => { if (!this.hold?.fading) this.release(); }, HOLD_MS);
  }
  input.focus({ preventScroll: true });
  this.fit();
 }

 /** Passes a finger that lands on the input on to the pane's own touch handling (`pointer`), until it lifts. */
 private relayTouch(pointer: PointerEvent): void {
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
 }

 private key(key: string, type: 'keydown' | 'keyup'): void {
  const keyCode = key === 'Backspace' ? 8 : key === 'Enter' ? 13 : 0;
  this.send(keyMessage(new KeyboardEvent(type, { key, code: keyCode ? key : '', keyCode })));
 }
}
