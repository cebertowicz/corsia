<script module lang="ts">
	import { pageRect, type PageRect } from '$lib/browserAgentPresence.svelte';

	/** A page's file field waiting for files: the server's `file_chooser` message. */
	export type FileChooser = { id: string; multiple: boolean; domain: string | null; accept: string; field: PageRect | null };

	export function fileChooser(message: Record<string, unknown>): FileChooser | null {
		if (message.type !== 'file_chooser' || typeof message.id !== 'string') return null;
		return { id: message.id, multiple: message.multiple === true, domain: typeof message.domain === 'string' ? message.domain : null,
			accept: typeof message.accept === 'string' ? message.accept : '', field: pageRect(message.field) };
	}

	/**
	 * Whose press opened a page's file dialog. Chrome reports every dialog, also one an agent's click opened while the
	 * pane is connected; only one that follows the person's own press in this pane, with no agent action since, is
	 * offered to them. Any other is left alone, as it would be with no pane: the agent attaches files itself.
	 */
	export class ChooserAsker {
		#person = -Infinity;
		#agent = -Infinity;
		pressed() { this.#person = performance.now(); }
		agentActed() { this.#agent = performance.now(); }
		admit(message: Record<string, unknown>): FileChooser | null { return this.#person > this.#agent ? fileChooser(message) : null; }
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

	/** What the person reads when the files never reached CORSIA, in the words of the button they press again. */
	export function offline(label: string, count: number): string {
		return `Couldn’t attach the ${count === 1 ? 'file' : 'files'}. Check your connection, then press ${label} again.`;
	}
</script>

<script lang="ts">
	import { onMount, tick } from 'svelte';
	import { fitMiddleEllipsis } from '$lib/actions/middleEllipsis';
	import AdaptiveDrawer from '$lib/components/ui/AdaptiveDrawer.svelte';
	import Popover from '$lib/components/ui/Popover.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import { attachPaneFiles, BrowserPaneApiError } from '$lib/api/browser';
	import { splitEnd } from '$lib/stores/savedLogins';
	import { isMobile } from '$lib/stores/viewport';

	/**
	 * A page's "Choose file" answered from the person's own device (#2852); Chrome's own dialog would open on the
	 * host, out of the person's sight. While the person's press on the pane is still live, the device's own picker
	 * opens at once with nothing shown, on any phone or computer whose browser allows it. Only when the press ran out,
	 * or the browser has no picker call or refuses it, does "Attach to <site>" offer Choose file: a popover at the
	 * field on a wide screen, a sheet on a narrow one. The picks go to the server, which sets them on the field, and
	 * the surface closes. Closing it, or cancelling the picker, sends nothing.
	 */
	let { threadId, chooser, anchor, onclose, onrestorefocus }: {
		threadId: string;
		chooser: FileChooser;
		/** Where the field is drawn on screen now. */
		anchor: () => DOMRect | null;
		/** Called once the surface has finished leaving, or at once when none showed. */
		onclose: () => void;
		/** Puts focus back on the pane, where the person's keys go. */
		onrestorefocus: () => void;
	} = $props();

	let input = $state<HTMLInputElement>();
	let chooseButton = $state<HTMLButtonElement>();
	let errorLine = $state<HTMLElement>();
	let surface = $state(false);
	// The surface leaves through its own open flag, so it plays its closing motion before the leaf drops it.
	let closing = $state(false);
	let uploading = $state(false);
	let error = $state<string | null>(null);
	// What finds a failure of CORSIA's own in its log, when the error is one.
	let reference = $state<string>();
	// The server says the field stopped waiting: pressing Choose file again would only fail, so it goes.
	let gone = $state(false);
	const site = $derived(chooser.domain ?? 'this page');
	const heading = $derived(`Attach to ${site}`);
	// A long site shortens in the middle and keeps its end, the part that names it.
	const siteParts = $derived(splitEnd(site));
	const titleStart = $derived(`Attach to ${siteParts.head}`);
	const label = $derived(chooser.multiple ? 'Choose files' : 'Choose file');
	const hint = $derived(acceptHint(chooser.accept));
	// What takes focus when the surface opens on an error: Choose file, or the line itself once Choose file is gone.
	const errorFocus = $derived(error ? (gone ? '.error' : '.actions button') : undefined);

	onMount(() => {
		// Only a live press opens the picker; a bare click() outside one can do nothing at all, so it is never tried.
		if (navigator.userActivation?.isActive && typeof input?.showPicker === 'function') {
			try {
				input.showPicker();
				return;
			} catch {
				// Refused: offer the surface's own press instead.
			}
		}
		surface = true;
	});

	function choose() {
		// The surface's own press is live here, so the input's click opens the picker in every browser.
		input?.click();
	}

	function close() {
		onrestorefocus();
		if (surface) closing = true;
		else onclose();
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
		reference = undefined;
		try {
			await attachPaneFiles(threadId, chooser.id, files);
		} catch (failure) {
			gone = failure instanceof BrowserPaneApiError && failure.status === 409;
			error = failure instanceof BrowserPaneApiError ? failure.message : offline(label, files.length);
			reference = failure instanceof BrowserPaneApiError ? failure.reference : undefined;
			surface = true;
		} finally {
			uploading = false;
		}
		// Settle the button first, so a closing surface fades out showing its label, not its loading state.
		await tick();
		if (!error) return close();
		// Choose file gave up focus while it loaded; hand it back now it is pressable again.
		(gone ? errorLine : chooseButton)?.focus();
	}
</script>

<input bind:this={input} class="picker" type="file" multiple={chooser.multiple} accept={chooser.accept || undefined} tabindex="-1" aria-hidden="true" onchange={() => void picked()} oncancel={cancelled} />

{#snippet title()}
	<span class="sr-only">{heading}</span><span class="title-line" title={heading} aria-hidden="true"><span class="start" use:fitMiddleEllipsis={titleStart}>{titleStart}</span>{#if siteParts.tail}<span class="end">{siteParts.tail}</span>{/if}</span>
{/snippet}

{#snippet body()}
	<div class="attach" aria-busy={uploading || undefined}>
		{#if !gone}
			{#if hint}<p class="hint">{hint}</p>{/if}
			<div class="actions"><Button variant="primary" loading={uploading} bind:el={chooseButton} onclick={choose}>{label}</Button></div>
		{/if}
		{#if error}<div><p class="error" role="alert" tabindex="-1" bind:this={errorLine}>{error}</p><ErrorReference {reference} /></div>{/if}
	</div>
{/snippet}

{#if surface && $isMobile}
	<AdaptiveDrawer ariaLabel={heading} heading={title} doneLabel="Close" opaque modal={false} open={!closing} initialFocusSelector={errorFocus} onClose={close} onClosed={onclose}>
		{@render body()}
	</AdaptiveDrawer>
{:else if surface}
	<Popover {anchor} open={!closing} placement="bottom" width="20rem" ariaLabel={heading} initialFocus={errorFocus} restoreFocus={onrestorefocus} onClose={close} onClosed={onclose}>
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
	/* Focus lands here only to keep the reader on the line once Choose file is gone; it is not a control. */
	.error:focus { outline: none; }
	@media (max-width: 48em), (pointer: coarse) { .actions :global(.btn) { height: var(--touch-target); } }
</style>
