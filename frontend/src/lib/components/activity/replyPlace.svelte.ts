import { untrack } from 'svelte';
import { replyLines, replyPosition } from './activityItems';

/**
 * Where the person is in this document's replies to their own comments: the set the row counted, never an unrelated
 * unread comment. The total is fixed when the document opens and rises only as replies arrive. `live` is the open
 * document's own count, or null until its comments have loaded.
 */
export function createReplyPlace({ server, live, allRead }: { server: () => number; live: () => number | null; allRead: () => boolean }) {
	let total = $state(server());
	let last = total;
	$effect(() => {
		const now = server();
		untrack(() => {
			if (now > last) total += now - last;
			last = now;
		});
	});
	const read = $derived(allRead() || live() === 0);
	const position = $derived(replyPosition(total, live() ?? total));
	const lines = $derived(replyLines(position.at, position.of, read));
	return {
		get read() { return read; },
		get lines() { return lines; },
		/** The count to show beside an ask, or nothing once they are read. */
		get count() { return total > 0 && !read ? lines.count : ''; },
	};
}
