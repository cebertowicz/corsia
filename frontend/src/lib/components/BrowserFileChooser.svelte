<script module lang="ts">
	import { pageRect, type PageRect } from '$lib/browserAgentPresence.svelte';

	/** A page's file field waiting for files: the server's `file_chooser` message. */
	export type FileChooser = { id: string; multiple: boolean; domain: string | null; accept: string; field: PageRect | null };

	export function fileChooser(message: Record<string, unknown>): FileChooser | null {
		if (message.type !== 'file_chooser' || typeof message.id !== 'string') return null;
		return { id: message.id, multiple: message.multiple === true, domain: typeof message.domain === 'string' ? message.domain : null,
			accept: typeof message.accept === 'string' ? message.accept : '', field: pageRect(message.field) };
	}

	const KINDS: Record<string, string> = { 'image/*': 'images', 'video/*': 'videos', 'audio/*': 'audio', 'application/pdf': 'PDF' };

	/** The field's accepted kinds in words ("PDF only", "Images and videos only"), or null when it takes any file. */
	export function acceptHint(accept: string): string | null {
		const kinds = [...new Set(accept.split(',').map(item => item.trim().toLowerCase()).filter(Boolean)
			.map(item => KINDS[item] ?? (item.startsWith('.') ? item.slice(1).toUpperCase() : item)))];
		if (!kinds.length) return null;
		const words = kinds.length > 1 ? `${kinds.slice(0, -1).join(', ')} and ${kinds.at(-1)}` : kinds[0];
		return `${words.charAt(0).toUpperCase()}${words.slice(1)} only`;
	}

	/** What the person reads when the files never reached CORSIA, instead of the browser's own wording. */
	export const OFFLINE = 'Couldn’t attach the file. Check your connection, then press Choose file again.';
</script>

<script lang="ts">
	import { onMount } from 'svelte';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import AdaptiveDrawer from '$lib/components/ui/AdaptiveDrawer.svelte';
	import Popover from '$lib/components/ui/Popover.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import { attachPaneFiles, BrowserPaneApiError } from '$lib/api/browser';
	import { splitEnd } from '$lib/stores/savedLogins';
	import { isMobile } from '$lib/stores/viewport';

	/**
	 * A page's "Choose file" answered from the person's own device (#2852); Chrome's own dialog would open on the
	 * host, out of the person's sight. The person's press on the pane is still a live gesture when the page asks, so
	 * on a computer the device's picker opens at once with nothing shown. Where it can't (a phone, where iOS Safari
	 * needs a press of its own, or a gesture that ran out), "Attach to <site>" offers Choose file: a popover at the
	 * field on a computer, a sheet on a phone. The picks go to the server, which sets them on the field, and the
	 * surface closes. Closing it, or cancelling the picker, sends nothing.
	 */
	let { threadId, chooser, anchor, onclose }: {
		threadId: string;
		chooser: FileChooser;
		/** Where the field is drawn on screen now. */
		anchor: () => DOMRect | null;
		onclose: () => void;
	} = $props();

	let input = $state<HTMLInputElement>();
	let surface = $state(false);
	let uploading = $state(false);
	let error = $state<string | null>(null);
	const site = $derived(chooser.domain ?? 'this page');
	const heading = $derived(`Attach to ${site}`);
	// A long site shortens in the middle and keeps its end, the part that names it.
	const siteParts = $derived(splitEnd(site));
	const titleStart = $derived(`Attach to ${siteParts.head}`);
	const label = $derived(chooser.multiple ? 'Choose files' : 'Choose file');
	const hint = $derived(acceptHint(chooser.accept));

	onMount(() => {
		if (!$isMobile && navigator.userActivation?.isActive && typeof input?.showPicker === 'function') {
			try {
				input.showPicker();
				return;
			} catch {
				// Refused (no gesture this browser counts): offer the surface's own press instead.
			}
		}
		surface = true;
	});

	function choose() {
		// Called inside the press, so the device's own picker opens (iOS Safari refuses a later call).
		input?.click();
	}

	function cancelled() {
		if (!surface) onclose();
	}

	async function picked() {
		const files = [...(input?.files ?? [])];
		if (input) input.value = '';
		if (!files.length) return cancelled();
		uploading = true;
		error = null;
		try {
			await attachPaneFiles(threadId, chooser.id, files);
			onclose();
		} catch (failure) {
			error = failure instanceof BrowserPaneApiError ? failure.message : OFFLINE;
			surface = true;
		} finally {
			uploading = false;
		}
	}
</script>

<input bind:this={input} class="picker" type="file" multiple={chooser.multiple} accept={chooser.accept || undefined} tabindex="-1" aria-hidden="true" onchange={() => void picked()} oncancel={cancelled} />

{#snippet title()}
	<span class="sr-only">{heading}</span><span class="title-line" title={heading} aria-hidden="true"><span class="start" use:fitMiddleEllipsis={titleStart}>{titleStart}</span>{#if siteParts.tail}<span class="end">{siteParts.tail}</span>{/if}</span>
{/snippet}

{#snippet body()}
	<div class="attach" aria-busy={uploading || undefined}>
		{#if hint}<p class="hint">{hint}</p>{/if}
		<div class="actions"><Button variant="primary" loading={uploading} onclick={choose}>{label}</Button></div>
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</div>
{/snippet}

{#if surface && $isMobile}
	<AdaptiveDrawer ariaLabel={heading} heading={title} doneLabel="Close" opaque modal={false} onClose={onclose}>
		{@render body()}
	</AdaptiveDrawer>
{:else if surface}
	<Popover {anchor} open={true} placement="bottom" width="20rem" ariaLabel={heading} onClose={onclose}>
		<div class="card">
			<h2 class="title">{@render title()}</h2>
			{@render body()}
		</div>
	</Popover>
{/if}

<style>
	.card { padding: var(--space-3) var(--space-4) var(--space-4); }
	.title { margin: 0 0 var(--space-3); font-size: var(--text-subhead); font-weight: var(--fw-semibold); color: var(--text-secondary); }
	/* One line; contained so a long name never widens the heading around it, and the start gives way before the end. */
	.title-line { display: flex; min-width: 0; contain: inline-size; white-space: nowrap; }
	.start { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: pre; }
	.end { flex: none; }
	.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0, 0, 0, 0); white-space: nowrap; }
	.attach { display: flex; flex-direction: column; gap: var(--space-2); padding-bottom: var(--space-2); }
	.picker { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
	.actions { display: flex; align-items: center; }
	.hint { margin: 0; font-size: var(--text-caption); color: var(--text-tertiary); }
	.error { margin: 0; font-size: var(--text-footnote); color: var(--red-text); }
	@media (max-width: 48em), (pointer: coarse) { .actions :global(.btn) { height: var(--touch-target); } }
</style>
