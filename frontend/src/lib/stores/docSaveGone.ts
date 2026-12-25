import { docSaveBars } from './docSaveBars';
import { getDraft, patchDraft, type DocSaveFailure } from './docSaveDrafts';
import { saveErrorCode, saveErrorIsGeneric } from './docSaveError';

/** The save's own kind when the document's file is gone: the page then promises the text stays until the person closes it. */
export const GONE_SAVE_CODE = 'no_such_file';

/** How long that refusal must have been in front of the person before a close may drop the text, so a double click never does. */
export const GONE_READ_MS = 1000;

/**
 * Where the person pressed close: the tab's own button, or a list of tabs. A phone's list covers the document, so a
 * press there says nothing about what was in view. A close nobody pressed passes neither, and never drops text.
 */
export type CloseFrom = 'tab' | 'list';

/**
 * What a failed save records. A new try of the same text keeps the time its refusal has been up, less the try itself,
 * which hid it from `startedAt`. New text and a lost connection drop the draft's failure first (`docSaveQueue`), so their
 * refusal starts its own time.
 */
export function saveFailure(key: string, error: unknown, startedAt: number): DocSaveFailure {
	const code = saveErrorCode(error);
	const failure: DocSaveFailure = { code, generic: saveErrorIsGeneric(error) };
	if (code !== GONE_SAVE_CODE) return failure;
	const before = getDraft(key)?.failure;
	const same = before?.code === GONE_SAVE_CODE ? before : undefined;
	const now = performance.now();
	const lessThisTry = (since: number | undefined) => since === undefined ? undefined : since + now - startedAt;
	return { ...failure, seenAt: lessThisTry(same?.seenAt) ?? (docSaveBars.onScreen(key) ? now : undefined), heldAt: lessThisTry(same?.heldAt) };
}

/** Whether the refusal is up now and the person has had it in front of them long enough to have read it. */
export function goneWasRead(key: string, from: CloseFrom | undefined): boolean {
	const failure = getDraft(key)?.failure;
	if (!from || !failure || !goneNow(key)) return false;
	const read = (since: number | undefined) => since !== undefined && performance.now() - since >= GONE_READ_MS;
	if (read(failure.heldAt)) return true;
	// Behind another tab the refusal was out of sight, so its time starts when the document came back.
	return from === 'tab' && read(failure.seenAt) && read(docSaveBars.onScreenSince(key));
}

/** The latest save was refused because the file is gone, and its message is up. */
function goneNow(key: string): boolean {
	const draft = getDraft(key);
	return draft?.status === 'error' && draft.failure?.code === GONE_SAVE_CODE;
}

/** A pressed close was held and has just brought the document, with its refusal, into view. */
export function goneHeld(key: string): void {
	const failure = getDraft(key)?.failure;
	if (failure && goneNow(key)) patchDraft(key, { failure: { ...failure, heldAt: failure.heldAt ?? performance.now() } });
}
