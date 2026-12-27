<script lang="ts">
	import { quoteLabel } from './chatUnreadTargets';

	/** Tells screen readers of each new reply to a comment, in the chat and on a task or a decision alike. */
	let said = $state<{ id: number; text: string }[]>([]);
	// The live region announces what is added to it: keep the three newest, keyed so each reply adds a node.
	export function announce(quote: string): void {
		said = [...said.slice(-2), { id: (said.at(-1)?.id ?? 0) + 1, text: `New reply on ${quoteLabel(quote)}` }];
	}
	export function clear(): void { said = []; }
</script>

<div class="reply-announcements" aria-live="polite" aria-relevant="additions">{#each said as announcement (announcement.id)}<div>{announcement.text}</div>{/each}</div>

<style>
	.reply-announcements { position: absolute; inline-size: 0; block-size: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
</style>
