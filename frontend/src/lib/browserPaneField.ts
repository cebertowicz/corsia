import { FIELD_GAP } from './browserPaneGeometry';
import type { TextField, TextFieldKind } from './browserPaneTouch';

/** Where the canvas draws the page: its offset inside the canvas and its scale, in CSS pixels per page pixel. */
export type Placement = { left: number; top: number; scale: number };

export const multiLine = (kind: TextFieldKind) => kind === 'textarea' || kind === 'editable';

/** Lays the input over where the canvas draws the field, at the page's unraised place. */
export function place(input: HTMLElement, field: TextField, canvas: HTMLCanvasElement, placement: Placement): void {
 Object.assign(input.style, {
  left: `${canvas.offsetLeft + placement.left + field.x * placement.scale}px`, top: `${canvas.offsetTop + placement.top + field.y * placement.scale}px`,
  width: `${field.width * placement.scale}px`, height: `${field.height * placement.scale}px`
 });
}

/**
 * Whether the host will scroll a tapped field into view (browser_text_fields' cut rule, read from the pane's side): the
 * view cuts it, or it ends closer to the page's foot than the keyboard gap. Its box is then only the part in view, so a
 * lift worked out from it is not the lift it ends with.
 */
export function revealed(field: TextField, canvas: HTMLCanvasElement, placement: Placement): boolean {
 const pageHeight = (canvas.offsetHeight - 2 * placement.top) / placement.scale;
 return pageHeight > 0 && (field.y <= 0.5 || field.y + field.height + FIELD_GAP > pageHeight - 0.5);
}

/** The invisible input a tapped field of `kind` types through, keyed for that kind and read out as `label`. */
export function fieldInput(kind: TextFieldKind, label: string): HTMLInputElement | HTMLTextAreaElement {
 const input = document.createElement(multiLine(kind) ? 'textarea' : 'input');
 // The invisible input sits on CORSIA's own page, so a password type or an autofill hint would offer
 // the phone's saved logins for whatever site the canvas draws. The field kind only picks the
 // keyboard layout, so every kind gets a plain text input and no autofill.
 if (input instanceof HTMLInputElement) input.type = 'text';
 input.dataset.paneField = '';
 input.setAttribute('aria-label', label);
 input.inputMode = kind === 'one-time-code' ? 'numeric' : ['email', 'number', 'tel', 'url', 'search'].includes(kind) ? (kind === 'number' ? 'decimal' : kind) as HTMLInputElement['inputMode'] : 'text';
 input.autocomplete = 'off';
 input.autocapitalize = 'off';
 input.setAttribute('autocorrect', 'off');
 input.spellcheck = false;
 // Hidden by transparent paint, never opacity 0: iOS treats a fully transparent field as hidden and
 // offers no Paste menu on it, so a phone could type into the page but never paste (#3578).
 Object.assign(input.style, {
  position: 'absolute', boxSizing: 'border-box', margin: '0', padding: '0',
  border: '0', outline: 'none', boxShadow: 'none', background: 'transparent', appearance: 'none', webkitAppearance: 'none',
  color: 'transparent', webkitTextFillColor: 'transparent', caretColor: 'transparent', webkitTapHighlightColor: 'transparent', fontSize: 'var(--text-input, 16px)',
  translate: '0 calc(-1 * var(--pane-lift, 0px))'
 });
 return input;
}
