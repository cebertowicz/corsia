// The keys `keptCommentDrafts` keeps a comment or reply draft under: one per place a draft is written, so a draft comes
// back wherever that place is shown again.
import type { DocViewerTarget } from '$lib/docViewerTarget';

/** One document, whichever tab or viewer shows it. */
export function documentDraftKey(target: Pick<DocViewerTarget, 'path' | 'projectId'> | null): string {
	return target ? `document:${JSON.stringify([target.projectId ?? '', target.path])}` : '';
}
/** Distinct drafts on one document retain the document key as their prefix. */
export const documentDraftPrefix = (key: string): string => `${key}:draft:`;
export const isDocumentDraft = (key: string, documentKey: string): boolean => !!documentKey && (key === documentKey || key.startsWith(documentDraftPrefix(documentKey)));
/** The document key a draft's key is under (`nextDocumentDraftKey`), or the key itself when it names no distinct draft. */
export function documentKeyOf(key: string): string {
	return /^(document:.*):draft:\d{16}:[0-9a-f-]{36}$/.exec(key)?.[1] ?? key;
}
let lastDraftTime = 0;
export function nextDocumentDraftKey(documentKey: string): string {
	lastDraftTime = Math.max(Date.now(), lastDraftTime + 1);
	return `${documentDraftPrefix(documentKey)}${String(lastDraftTime).padStart(16, '0')}:${crypto.randomUUID()}`;
}
/** One image: an image artifact, or one image inside a document. */
export function imageDraftKey(artifactId: string | null, image = ''): string {
	return artifactId ? `image:${JSON.stringify([artifactId, image])}` : '';
}
/** Whether a commented row's id is a task's or a decision's Activity key, not a chat message's id. */
export const isItemKey = (id: string): boolean => id.startsWith('task:') || id.startsWith('decision:');
type DraftPassage = { from_off: number; to_off: number; quote?: string; anchor_prefix?: string; anchor_suffix?: string };
/**
 * A new comment on one passage of a chat: the chat, the message and the passage's offsets, so two passages never share a
 * draft. A task or a decision can be reworded, so other words can come to stand at the same offsets: its key names the
 * passage's words and sides too.
 */
export function chatDraftKey(threadId: string, messageId: string, anchor: DraftPassage): string {
	const words = isItemKey(messageId) ? [anchor.quote, anchor.anchor_prefix, anchor.anchor_suffix] : [];
	return `chat:${JSON.stringify([threadId, messageId, anchor.from_off, anchor.to_off, ...words])}`;
}
/** The chat, message and passage offsets a `chatDraftKey` names, or null for a key that is no chat comment's. */
export function chatDraftOf(key: string): { threadId: string; messageId: string; from_off: number; to_off: number } | null {
	if (!key.startsWith('chat:')) return null;
	try {
		const [threadId, messageId, from_off, to_off] = JSON.parse(key.slice('chat:'.length)) as unknown[];
		if (typeof threadId !== 'string' || typeof messageId !== 'string' || !Number.isInteger(from_off) || !Number.isInteger(to_off)) return null;
		return { threadId, messageId, from_off: from_off as number, to_off: to_off as number };
	} catch {
		return null;
	}
}
/** The scope of a reply to a chat's comment thread (`replyDraftKey`): the thread's id is a comment's own UUID, so it keys the reply wherever the card is shown. */
export const CHAT_REPLY_SCOPE = 'chat';
/** A reply to one thread, under the document or image it is written on (`documentDraftKey`, `imageDraftKey`); a thread's id alone keys it where there is neither. */
export function replyDraftKey(scope: string, commentId: string): string {
	return `reply:${JSON.stringify([scope, commentId])}`;
}
