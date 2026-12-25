<script lang="ts">
	import { peerFade } from '$lib/popoverMotion';

	/** `space` keeps the line's room whether or not there is a reference, so a block that only sometimes carries one keeps its height. */
	let { reference, space = false }: { reference?: string; space?: boolean } = $props();
</script>

{#if space}
	<!-- The hidden line is the widest reference there is, so it wraps wherever any reference would and the room is that tall for every reference and for none. The reference is drawn over it and fades when a retry brings another, or none. -->
	<p class="reference room"><span class="widest" aria-hidden="true"></span>{#key reference ?? ''}<span class="shown" in:peerFade out:peerFade>{reference ? `Reference: ${reference}` : ''}</span>{/key}</p>
{:else if reference}<p class="reference">Reference: {reference}</p>{/if}

<style>
	.reference { margin: var(--space-1) 0 0; font-size: var(--text-subhead); color: var(--text-secondary); }
	.room { display: grid; } .room > span { grid-area: 1 / 1; min-width: 0; }
	/* Six of the widest letter a reference can hold (`failure_reference._SPOKEN_ALPHABET`; the capture spec measures every letter of it in the band's font). */
	.widest { visibility: hidden; } .widest::before { content: 'Reference: WWWWWW'; }
</style>
