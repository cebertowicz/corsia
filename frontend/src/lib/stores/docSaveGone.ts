import { getDraft, patchDraft, type DocSaveFailure } from './docSaveDrafts';
import { saveErrorCode, saveErrorIsGeneric } from './docSaveError';
import { toasts } from './toast';

/** The save's own kind when the document's file is gone: the page then promises the text stays until the person closes it. */
export const GONE_SAVE_CODE = 'no_such_file';

/** How long that refusal must be in front of the person, without a break, to count as read, so a double click never drops text. */
export const GONE_READ_MS = 1000;
const LOOK_EVERY_MS = 200;

/** What a failed save records. The same text refused again for the same reason stays read: typing drops the draft's failure first (`docSaveQueue`). */
export function saveFailure(key: string, error: unknown): DocSaveFailure {
	const code = saveErrorCode(error);
	const failure: DocSaveFailure = { code, generic: saveErrorIsGeneric(error) };
	const before = getDraft(key)?.failure;
	return code === GONE_SAVE_CODE && before?.code === code && before.read ? { ...failure, read: true } : failure;
}

/** The refusal now up because the file is gone, if that is how the draft's latest save ended. */
function goneRefusal(key: string): DocSaveFailure | undefined {
	const draft = getDraft(key);
	return draft?.status === 'error' && draft.failure?.code === GONE_SAVE_CODE ? draft.failure : undefined;
}

/** Whether the person has read that this text can't be saved because the file is gone. */
export function goneWasRead(key: string): boolean {
	return goneRefusal(key)?.read === true;
}

/** A pressed close was held: its refusal is brought where the person sees it (`readsGoneRefusal`; an open history version closes, `docViewerHistory`). */
export function bringGoneIntoView(key: string): void {
	const failure = goneRefusal(key);
	if (failure) patchDraft(key, { failure: { ...failure, bringIntoView: true } });
}

/** Whether the person can see `node` now: whatever hides or covers it (an image, a sheet, a keyboard) is what the page itself answers with at its middle. */
function inFront(node: Element): boolean {
	const rect = node.getBoundingClientRect(), view = window.visualViewport;
	const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
	if (view && (x < view.offsetLeft || x > view.offsetLeft + view.width || y < view.offsetTop || y > view.offsetTop + view.height)) return false;
	return node.contains(document.elementFromPoint(x, y));
}

/**
 * `use:readsGoneRefusal` on the line that says the file is gone, with that line's words: under an ordinary document's text, in
 * a live document's status above it. It is the one place that says the person has read it. `key` is empty while the line says
 * something else.
 */
export function readsGoneRefusal(node: Element, line: { key: string; message: string }) {
	// Looks in a row that found it in front, looks since a held close asked for it, and whether a toast has said it instead.
	let seen = 0, sought = 0, toasted = false;
	const timer = setInterval(() => {
		const failure = goneRefusal(line.key);
		if (!failure || failure.read || document.visibilityState !== 'visible') { seen = sought = 0; toasted = false; return; }
		if (failure.bringIntoView && !sought) node.scrollIntoView({ block: 'nearest' });
		const front = toasted || inFront(node);
		seen = front ? seen + 1 : 0;
		if ((seen - 1) * LOOK_EVERY_MS >= GONE_READ_MS) { patchDraft(line.key, { failure: { ...failure, bringIntoView: false, read: true } }); return; }
		if (!failure.bringIntoView) return;
		sought += 1;
		// Something the person has open still covers it, such as a sheet of comments: a toast, over everything, says it.
		const covered = !front && sought * LOOK_EVERY_MS >= GONE_READ_MS;
		if (covered) { toasts.show(line.message, 'error'); toasted = true; }
		if (front || covered) { sought = 0; patchDraft(line.key, { failure: { ...failure, bringIntoView: false } }); }
	}, LOOK_EVERY_MS);
	return {
		update(next: { key: string; message: string }) {
			if (next.key !== line.key) { seen = sought = 0; toasted = false; }
			line = next;
		},
		destroy() { clearInterval(timer); },
	};
}
