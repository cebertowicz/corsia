/**
 * A chat's first message page goes before its file list.
 *
 * Opening a chat used to send both reads at once, and a long file list's read slowed the
 * messages' on the server. The chat records its first-page read here; the file list waits for
 * it to settle (shown, failed or replaced) before asking for its own rows. With no first page in
 * flight for that chat, the list reads at once.
 */
const pending = new Map<string, Promise<void>>();

/** The chat on screen started reading its first page. */
export function trackFirstPage(threadId: string, read: Promise<unknown>): void {
	const settled = read.then(() => undefined, () => undefined);
	pending.set(threadId, settled);
	void settled.then(() => {
		if (pending.get(threadId) === settled) pending.delete(threadId);
	});
}

/** Settles once no first-page read for this chat is still in flight. Never rejects. */
export function afterFirstPage(threadId: string): Promise<void> {
	return pending.get(threadId) ?? Promise.resolve();
}
