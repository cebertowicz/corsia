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

/** What a failed save records. A file that is still gone keeps when its refusal came into view, across each new try. */
export function saveFailure(key: string, error: unknown): DocSaveFailure {
	const code = saveErrorCode(error);
	const failure: DocSaveFailure = { code, generic: saveErrorIsGeneric(error) };
	if (code !== GONE_SAVE_CODE) return failure;
	const before = getDraft(key)?.failure;
	const same = before?.code === GONE_SAVE_CODE ? before : undefined;
	return { ...failure, seenAt: same?.seenAt ?? (docSaveBars.onScreen(key) ? performance.now() : undefined), heldAt: same?.heldAt };
}

/** Whether, at this press, the person has had the refusal in front of them long enough to have read it. */
export function goneWasRead(key: string, from: CloseFrom | undefined): boolean {
	const failure = getDraft(key)?.failure;
	if (!from || failure?.code !== GONE_SAVE_CODE) return false;
	const read = (since: number | undefined) => since !== undefined && performance.now() - since >= GONE_READ_MS;
	return read(failure.heldAt) || (from === 'tab' && read(failure.seenAt) && docSaveBars.onScreen(key));
}

/** The latest save was refused because the file is gone. A lost connection leaves an old code behind, but not this status. */
export function goneNow(key: string): boolean {
	const draft = getDraft(key);
	return draft?.status === 'error' && draft.failure?.code === GONE_SAVE_CODE;
}

/** A pressed close was held and has just brought the document, with its refusal, into view. */
export function goneHeld(key: string): void {
	const failure = getDraft(key)?.failure;
	if (failure && goneNow(key)) patchDraft(key, { failure: { ...failure, heldAt: failure.heldAt ?? performance.now() } });
}
