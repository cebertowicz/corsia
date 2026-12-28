<script lang="ts" module>
	/**
	 * How long one connection wording stays before a calmer one replaces it or it clears, so a state that keeps coming and
	 * going reads as one line (UX32's short, fixed minimum). Derived from reading time: the longest wording, "Disconnected ·
	 * changes aren't saved; keep this tab open", is 8 words, and at the average adult silent reading rate for non-fiction
	 * (238 words a minute; Brysbaert 2019, a meta-analysis of 190 studies) one read takes 8 / 238 × 60 ≈ 2.0 s.
	 */
	export const CONNECTION_LINE_MIN_MS = 2000;
</script>

<script lang="ts">
	import { Button } from './ui';
	import Popover from './ui/Popover.svelte';
	import AdaptiveDrawer from './ui/AdaptiveDrawer.svelte';
	import ConfirmDialog from './ConfirmDialog.svelte';
	import { isPaneDrawer } from '$lib/stores/paneOpen';
	import type { LiveDocumentSession } from '$lib/stores/liveDocumentSession';
	import { WRITE_STUCK_AFTER_MS } from '$lib/stores/deviceSaveWatch';
	import { reopenLiveSession } from '$lib/stores/liveDocuments';
	import { readsGoneRefusal } from '$lib/stores/docSaveGone';
	import { LIVE_UNAVAILABLE_NOTICE, mayClear, type DocOpenRefusal, type LiveUnavailable } from '$lib/docOpenRefusal';
	import type { HeldDocument } from '$lib/stores/documentWire';
	import type { DeviceRecovery } from '$lib/stores/deviceRecovery';

	let { session = null, openRefusal = null, liveUnavailable = null, tabText = '', tabKey = null, onReopen, onRead, connectionStatusId }: {
		session?: LiveDocumentSession | null;
		openRefusal?: DocOpenRefusal | null;
		liveUnavailable?: LiveUnavailable | null;
		tabText?: string;
		/** The tab's key, under which its save drafts are kept. */
		tabKey?: string | null;
		onReopen?: () => void;
		onRead?: () => void;
		connectionStatusId?: string;
	} = $props();
	type Snapshot = { connection: string; deviceUnsaved: boolean; deviceError: string; failureLines: string[]; goneLines: string[]; goneLine: string | undefined; retryable: boolean;
		pending: boolean; held: HeldDocument | null; recovery: DeviceRecovery[]; text: string; writable: boolean; refusal: DocOpenRefusal | null };
	/** The connection line's wording, as a value a held copy can be compared with rather than an object rebuilt on every read. */
	type ConnectionLine = 'disconnected-saved' | 'disconnected-unsaved' | 'reconnecting' | 'refused-unsaved' | null;
	let view = $state.raw<Snapshot | null>(null);
	// Every save is unsettled for a moment, and the notice sits above the text, so showing it on each save moved the document down and back. Only a write that stays unsettled is worth saying so.
	const pending = $derived(view?.pending ?? false);
	let settling = $state(false);
	$effect(() => {
		if (!pending) { settling = false; return; }
		const timer = setTimeout(() => { settling = true; }, WRITE_STUCK_AFTER_MS);
		return () => clearTimeout(timer);
	});
	let detailsOpen = $state(false);
	let opener = $state<HTMLElement | null>(null);
	let busy = $state(false);
	let actionError = $state('');
	let copied = $state<string[]>([]);
	type Confirmation = { title: string; description: string; started: LiveDocumentSession; run: () => Promise<unknown> };
	let confirmation = $state<Confirmation | null>(null);
	$effect(() => {
		const current = session;
		detailsOpen = false; confirmation = null; actionError = ''; copied = []; busy = false;
		shownLine = null;
		if (!current) { view = null; return; }
		return current.subscribe(value => {
			view = { connection: value.connection, deviceUnsaved: value.deviceWatch.unsaved, deviceError: value.deviceError,
				...failures(value), pending: value.pending, held: value.held,
				recovery: value.recovery, text: value.text.toString(), writable: value.writable, refusal: value.refusal };
		});
	});
	/** A file removed outside CORSIA leads the lines, so "+N more" never hides it. A retried save can't bring it back, so Retry shows only beside another line. */
	function failures(value: LiveDocumentSession): Pick<Snapshot, 'failureLines' | 'goneLines' | 'goneLine' | 'retryable'> {
		const goneLines = value.blockingFailures.filter(row => row.kind === 'file_gone').map(row => row.message);
		const others = value.failureLines.filter(line => !goneLines.includes(line));
		// The line whose reading lets the person close the document (`docSaveGone`).
		const goneLine = goneLines[0] ?? others.find(line => line === value.goneSaveLine);
		return { failureLines: [...goneLines, ...others], goneLines, goneLine, retryable: others.length > 0 };
	}
	// A line appears as soon as the connection says so, and so does the unsaved wording: the person is told at once that
	// their changes aren't saved. Once a line shows it stays the minimum from when it appeared before a calmer wording
	// replaces it or it clears, so a short outage, or the Reconnecting step just before connected, reads as a line and not a flash.
	const connectionLine = $derived<ConnectionLine>(!view ? null
		: view.connection === 'disconnected' ? (view.deviceUnsaved ? 'disconnected-unsaved' : 'disconnected-saved')
		: view.connection === 'reconnecting' ? 'reconnecting'
		: view.connection === 'refused' && view.writable && view.deviceUnsaved ? 'refused-unsaved' : null);
	// A refusal is the server's own answer with its own explanation beside it; a held Disconnected or Reconnecting above it would contradict it.
	// The refusal's own unsaved wording doesn't, so it keeps the minimum too.
	const refused = $derived(view?.connection === 'refused');
	let shownLine = $state<ConnectionLine>(null);
	let shownLineAt = 0;
	$effect(() => {
		const truth = connectionLine;
		const current = shownLine;
		if (current === truth) return;
		const atOnce = current === null || truth === 'disconnected-unsaved' || truth === 'refused-unsaved' || (refused && current !== 'refused-unsaved');
		const waited = atOnce ? CONNECTION_LINE_MIN_MS : Date.now() - shownLineAt;
		if (waited >= CONNECTION_LINE_MIN_MS) { shownLine = truth; shownLineAt = Date.now(); return; }
		const timer = setTimeout(() => { shownLine = truth; shownLineAt = Date.now(); }, CONNECTION_LINE_MIN_MS - waited);
		return () => clearTimeout(timer);
	});
	async function copy(text: string, storeId?: string): Promise<void> {
		try {
			await navigator.clipboard.writeText(text);
			if (storeId) copied = [...copied, storeId];
		} catch { actionError = 'Couldn’t copy the text. Keep this tab open and select it to copy.'; }
	}
	async function run(started: LiveDocumentSession, action: () => Promise<unknown>): Promise<void> {
		if (busy || session !== started) return;
		busy = true; actionError = '';
		try { await action(); }
		catch (error) { if (session === started) actionError = error instanceof Error ? error.message : String(error); }
		finally { if (session === started) busy = false; }
	}
	function confirmChoice(choice: 'corsia' | 'file'): void {
		const started = session, held = view?.held;
		if (!started || !held) return;
		confirmation = {
			started,
			title: choice === 'corsia' ? 'Keep CORSIA text, overwrite the file' : "Use the file's text, replace CORSIA text",
			description: choice === 'corsia' ? 'This replaces the outside file with the current CORSIA text.' : 'This replaces the current CORSIA text with the outside file’s text.',
			run: async () => {
				if (started.held !== held) throw new Error('The outside-change choice changed. Read the document before choosing again.');
				return started.choose(choice);
			},
		};
	}
	function confirmReplace(recovery: DeviceRecovery): void {
		const started = session;
		if (!started) return;
		confirmation = { started, title: 'Replace with my text',
			description: 'This replaces the current server document and its file with the text kept on this device.',
			run: async () => { await started.replace(recovery.text); started.dismissRecovery(recovery.storeId); } };
	}
	function accept(): void {
		const selected = confirmation;
		confirmation = null;
		if (selected) void run(selected.started, selected.run);
	}
	function closeDetails(): void { detailsOpen = false; opener?.focus(); }
	// A load refusal, or a live session refused on reopen, keeps its text; damaged-store and reasonless non-live refusals have no Retry.
	const refusal = $derived(openRefusal ?? view?.refusal ?? null);
	const hasDetails = $derived(Boolean(settling || view?.held || view?.recovery.length || view?.deviceError));
</script>

{#if refusal}
	<div class="live-block" role="alert">
		<strong>{refusal.title}</strong><p>{refusal.message}</p>
		<Button size="sm" variant="ghost" onclick={() => copy(openRefusal ? tabText : view!.text)}>Copy</Button>
		{#if mayClear(refusal)}<Button size="sm" variant="ghost" onclick={() => openRefusal ? onReopen?.() : session && reopenLiveSession(session)}>Retry</Button>{/if}
	</div>
{/if}
{#if liveUnavailable}
	<div class="live-block" role="status"><strong>{LIVE_UNAVAILABLE_NOTICE[liveUnavailable].title}</strong><p>{LIVE_UNAVAILABLE_NOTICE[liveUnavailable].message}</p></div>
{/if}
{#if view}
	{#if shownLine === 'disconnected-saved' || shownLine === 'disconnected-unsaved'}
		<div class="live-line" id={connectionStatusId} role="status">
			<span>{shownLine === 'disconnected-unsaved' ? "Disconnected · changes aren't saved; keep this tab open" : 'Disconnected · changes stay on this device'}</span>
			{#if shownLine === 'disconnected-unsaved'}<Button size="sm" variant="ghost" onclick={() => copy(view!.text)}>Copy text</Button>{/if}
		</div>
	{:else if shownLine === 'reconnecting'}<div class="live-line" id={connectionStatusId} role="status">Reconnecting…</div>{/if}
	{#if (view.connection === 'connected' && view.deviceError) || shownLine === 'refused-unsaved'}
		<div class="live-block" role="status">Changes aren't saved on this device; keep this tab open. <Button size="sm" variant="ghost" onclick={() => copy(view!.text)}>Copy text</Button></div>
	{/if}
	{#if settling}<div class="live-block" role="status">Still saving. If it doesn’t finish, open Details to reload the latest version.</div>{/if}
	{#if view.held}<div class="live-block" role="status">Couldn’t save because this document changed during the save. Open Details to choose which text to keep.</div>{/if}
	{#if view.recovery.length}<div class="live-block" role="status">This document was reset on the server. Your unsaved text is on this device.</div>{/if}
	{#if view.failureLines.length}
		<div class="live-block" role="status" use:readsGoneRefusal={{ key: view.goneLine ? tabKey ?? '' : '', message: view.goneLine ?? '' }}>
			{#each view.failureLines.slice(0, 2) as line}<span class:gone={view.goneLines.includes(line)}>{line}</span>{' '}{/each}
			{#if view.failureLines.length > 2}<span>+{view.failureLines.length - 2} more</span>{/if}
			{#if view.retryable}<Button size="sm" variant="ghost" disabled={!view.writable || view.pending || Boolean(view.held)} loading={busy} onclick={() => session && run(session, () => session!.retry())}>Retry</Button>{/if}
			<Button size="sm" variant="ghost" onclick={() => copy(view!.text)}>Copy text</Button>
		</div>
	{/if}
	{#if hasDetails}<button type="button" class="live-details" aria-expanded={detailsOpen} onclick={(event) => { opener = event.currentTarget; detailsOpen = true; }}>Details</button>{/if}
{/if}
{#if actionError}<div class="live-block" role="alert">{actionError}</div>{/if}

{#snippet details()}
	{#if settling}
		<p>Show the latest version before you save again.</p>
		<Button size="sm" variant="ghost" onclick={() => copy(view!.text)}>Copy text</Button>
		<Button size="sm" variant="ghost" onclick={onRead}>Reload</Button>
	{/if}
	{#if view?.deviceError}<p>{view.deviceError}</p>{/if}
	{#if view?.held}
		{#each [{ label: 'CORSIA text', text: view.held.corsia_text }, { label: 'file text', text: view.held.file_text }, { label: 'interrupted text', text: view.held.candidate_text }] as item (item.label)}
			<section><h3>{item.label}</h3><pre>{item.text}</pre><Button size="sm" variant="ghost" onclick={() => copy(item.text)}>Copy {item.label}</Button></section>
		{/each}
		<Button size="sm" variant="ghost" disabled={busy || !view.writable || view.held.choice_pending} onclick={() => confirmChoice('corsia')}>Keep CORSIA text, overwrite the file</Button>
		<Button size="sm" variant="ghost" disabled={busy || !view.writable || view.held.choice_pending} onclick={() => confirmChoice('file')}>Use the file's text, replace CORSIA text</Button>
	{/if}
	{#each view?.recovery ?? [] as recovery (recovery.storeId)}
		<section><h3>Text kept on this device</h3><pre>{recovery.text}</pre>
			<Button size="sm" variant="ghost" onclick={() => copy(recovery.text, recovery.storeId)}>Copy text</Button>
			<Button size="sm" variant="ghost" disabled={busy || !view?.writable} onclick={() => confirmReplace(recovery)}>Replace with my text</Button>
			{#if copied.includes(recovery.storeId)}<Button size="sm" variant="ghost" onclick={() => session?.dismissRecovery(recovery.storeId)}>Dismiss</Button>{/if}
		</section>
	{/each}
	<Button size="sm" variant="ghost" onclick={closeDetails}>Close</Button>
{/snippet}
{#if detailsOpen}
	{#if isPaneDrawer()}
		<AdaptiveDrawer ariaLabel="Document recovery" heading="Document recovery" onClose={closeDetails} initialFocusSelector="button">{@render details()}</AdaptiveDrawer>
	{:else}
		<Popover anchor={opener} open={detailsOpen} onClose={closeDetails} restoreFocus={() => opener?.focus()} placement="bottom">{@render details()}</Popover>
	{/if}
{/if}
<ConfirmDialog open={Boolean(confirmation)} title={confirmation?.title ?? ''} description={confirmation?.description ?? ''} confirmLabel={confirmation?.title} onConfirm={accept} onCancel={() => confirmation = null} />

<style>
	.live-line { display: flex; align-items: center; gap: 8px; color: var(--text-secondary); font-size: var(--text-caption); white-space: nowrap; }
	.live-block { padding: 8px 0; color: var(--text-primary); font-size: var(--text-subhead); line-height: 1.5; }
	.live-block p { margin: 4px 0; }
	.gone { color: var(--red-text); }
	section { margin-block: 12px; }
	h3 { font-size: var(--text-subhead); margin: 0 0 6px; }
	.live-details { border: 0; background: none; padding: 0; color: var(--text-secondary); font: inherit; font-size: var(--text-caption); text-decoration: underline; cursor: pointer; }
	pre { white-space: pre-wrap; overflow-wrap: anywhere; font-family: inherit; font-size: var(--text-caption); }
</style>
