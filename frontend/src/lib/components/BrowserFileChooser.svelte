<script module lang="ts">
	import { pageRect, type PageRect } from '$lib/browserAgentPresence.svelte';

	/** A page's file field waiting for files: the server's `file_chooser` message. */
	export type FileChooser = { id: string; multiple: boolean; domain: string | null; accept: string; field: PageRect | null };

	export function fileChooser(message: Record<string, unknown>): FileChooser | null {
		if (message.type !== 'file_chooser' || typeof message.id !== 'string') return null;
		return { id: message.id, multiple: message.multiple === true, domain: typeof message.domain === 'string' ? message.domain : null,
			accept: typeof message.accept === 'string' ? message.accept : '', field: pageRect(message.field) };
	}

	const KINDS: Record<string, string> = { 'image/*': 'Images', 'video/*': 'Videos', 'audio/*': 'Audio', 'application/pdf': 'PDF' };

	/** The field's accepted kinds in words ("PDF only", "Images, PDF only"), or null when it takes any file. */
	export function acceptHint(accept: string): string | null {
		const kinds = [...new Set(accept.split(',').map(item => item.trim().toLowerCase()).filter(Boolean)
			.map(item => KINDS[item] ?? (item.startsWith('.') ? item.slice(1).toUpperCase() : item)))];
		return kinds.length ? `${kinds.join(', ')} only` : null;
	}
</script>

<script lang="ts">
	import AdaptiveDrawer from '$lib/components/ui/AdaptiveDrawer.svelte';
	import Popover from '$lib/components/ui/Popover.svelte';
	import Button from '$lib/components/ui/Button.svelte';
	import { attachPaneFiles } from '$lib/api/browser';
	import { isMobile } from '$lib/stores/viewport';

	/**
	 * "Attach to <site>": a page's "Choose file" answered from the person's own device (#2852). Chrome's own dialog
	 * would open on the host, out of the person's sight. A popover at the field on a computer, a sheet on a phone.
	 * Choose file opens the device's picker inside the same press, which iOS Safari requires; the picks go to the
	 * server, which sets them on the field. Cancel or Close sends nothing, so the page stays as it was.
	 */
	let { threadId, chooser, anchor, onclose }: {
		threadId: string;
		chooser: FileChooser;
		/** Where the field is drawn on screen now. */
		anchor: () => DOMRect | null;
		onclose: () => void;
	} = $props();

	let input = $state<HTMLInputElement>();
	let uploading = $state(false);
	let attached = $state<string[]>([]);
	let error = $state<string | null>(null);
	const site = $derived(chooser.domain ?? 'this page');
	const heading = $derived(`Attach to ${site}`);
	const label = $derived(chooser.multiple ? 'Choose files' : 'Choose file');
	const hint = $derived(acceptHint(chooser.accept));

	function choose() {
		// Called inside the press, so the device's own picker opens (iOS Safari refuses a later call).
		input?.click();
	}

	async function picked() {
		const files = [...(input?.files ?? [])];
		if (input) input.value = '';
		if (!files.length) return;
		uploading = true;
		error = null;
		try {
			attached = await attachPaneFiles(threadId, chooser.id, files);
		} catch (failure) {
			error = failure instanceof Error ? failure.message : 'The file couldn’t be attached. Try again.';
		} finally {
			uploading = false;
		}
	}
</script>

{#snippet body()}
	<div class="attach" aria-busy={uploading || undefined}>
		<input bind:this={input} class="picker" type="file" multiple={chooser.multiple} accept={chooser.accept || undefined} tabindex="-1" aria-hidden="true" onchange={() => void picked()} />
		{#if hint}<p class="hint">{hint}</p>{/if}
		{#if attached.length}
			<ul class="attached" aria-label="Attached files">
				{#each attached as name, index (index)}
					<li>
						<svg class="check" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" /></svg>
						<span class="name"><span class="file" title={name}>{name}</span><span class="state">Attached</span></span>
					</li>
				{/each}
			</ul>
		{:else}
			<div class="actions">
				<Button variant="primary" loading={uploading} onclick={choose}>{label}</Button>
				{#if !$isMobile}<Button variant="ghost" onclick={onclose}>Cancel</Button>{/if}
			</div>
		{/if}
		{#if error}<p class="error" role="alert">{error}</p>{/if}
	</div>
{/snippet}

{#if $isMobile}
	<AdaptiveDrawer ariaLabel={heading} {heading} doneLabel={attached.length ? 'Done' : 'Close'} opaque modal={false} onClose={onclose}>
		{@render body()}
	</AdaptiveDrawer>
{:else}
	<Popover {anchor} open={true} placement="bottom" width="20rem" ariaLabel={heading} onClose={onclose}>
		<div class="card">
			<h2 class="title">{heading}</h2>
			{@render body()}
		</div>
	</Popover>
{/if}

<style>
	.card { padding: var(--space-3) var(--space-4) var(--space-4); }
	.title { margin: 0 0 var(--space-3); font-size: var(--text-subhead); font-weight: var(--fw-semibold); color: var(--text-secondary); overflow-wrap: anywhere; }
	.attach { display: flex; flex-direction: column; gap: var(--space-2); padding-bottom: var(--space-2); }
	.picker { position: absolute; width: 1px; height: 1px; opacity: 0; pointer-events: none; }
	.actions { display: flex; align-items: center; gap: var(--space-2); }
	.attached { margin: 0; padding: 0; list-style: none; display: flex; flex-direction: column; gap: var(--space-2); }
	.attached li { display: flex; align-items: flex-start; gap: var(--space-2); }
	.check { flex: none; width: var(--space-4); height: var(--space-4); margin-top: var(--space-px-2); fill: none; stroke: var(--accent-text); stroke-width: 1.6; stroke-linecap: round; stroke-linejoin: round; }
	.name { display: flex; flex-direction: column; min-width: 0; }
	.file { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--text-subhead); color: var(--text-primary); }
	.state { font-size: var(--text-caption); color: var(--text-tertiary); }
	.hint { margin: 0; font-size: var(--text-caption); color: var(--text-tertiary); }
	.error { margin: 0; font-size: var(--text-footnote); color: var(--red-text); }
	@media (max-width: 48em), (pointer: coarse) { .actions :global(.btn) { height: var(--touch-target); } }
</style>
