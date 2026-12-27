<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { connectionInterrupted, drainStatus, refreshDrainStatus, securityAlert, dismissSecurityAlert } from '$lib/stores/connection';
	import { token } from '$lib/stores/auth';
	import { reconnectNow } from '$lib/ws';
	import { updateOperation } from '$lib/update/store';
	import { holdsNewWork } from '$lib/update/model';
	import { toasts } from '$lib/stores/toast';
	import { toastTopSurface } from '$lib/stores/toastTop';
	import { statusNoticeLayout } from '$lib/stores/statusNotices';
	import { openUnsaved, unsavedDocuments } from '$lib/stores/unsavedDocuments';
	import { extensionOf } from './ArtifactTabStrip.svelte';
	import MiddleName, { keptEnd } from './MiddleName.svelte';
	import { statusNoticeLines } from './statusNoticeLines';

	export let actionsCovered = false;
	let strip: HTMLDivElement;
	$: updateOwnsDrain = holdsNewWork($updateOperation);

	$: lines = statusNoticeLines({ connectionInterrupted: $connectionInterrupted, drain: $drainStatus, updateOwnsDrain, unsaved: $unsavedDocuments, security: $securityAlert });

	// A press repeated as an action goes must not land on the next one: Dismiss deletes the alert for every client, and Open
	// leaves what the person is reading. So both wait a second after another notice, or another unsaved document, has held
	// their place, twice the usual 500 ms limit between the presses of a double-click.
	const ACTION_WAIT_MS = 1000;
	let actionWaits = false;
	let actionTimer: ReturnType<typeof setTimeout> | undefined;
	let inPlace = '';
	$: holdAction(lines.map((line) => (line.kind === 'unsaved' ? `unsaved ${line.opens.key}` : line.kind)).join());
	function holdAction(next: string): void {
		if (next === inPlace) return; // `lines` is new on every poll
		if (inPlace) actionWaits = true;
		inPlace = next;
		clearTimeout(actionTimer);
		if (actionWaits) actionTimer = setTimeout(() => { actionWaits = false; }, ACTION_WAIT_MS);
	}
	onDestroy(() => clearTimeout(actionTimer));

	let drainRefreshTimer: ReturnType<typeof setInterval> | null = null;
	async function refreshDrain(): Promise<void> {
		if (!$token) return;
		try {
			await refreshDrainStatus();
		} catch (error) {
			console.warn('[drain] status refresh failed', error);
		}
	}
	function stopDrainRefresh(): void {
		if (drainRefreshTimer !== null) clearInterval(drainRefreshTimer);
		drainRefreshTimer = null;
	}
	$: if ($drainStatus?.active && $token) {
		if (drainRefreshTimer === null) {
			drainRefreshTimer = setInterval(() => void refreshDrain(), 1000);
		}
	} else {
		stopDrainRefresh();
	}
	onDestroy(stopDrainRefresh);

	let stripHeight = 0;
	let publishedHeight = 0;
	let dismissed = false;
	let opened = false;
	// The header band leaves with the capsule. The room under it closes once the capsule has gone (closeRoom), so the
	// text never rises through the fading words. While a notice shows, both use the strip's measured height.
	$: publishLayout(lines.length ? stripHeight : 0);
	onDestroy(() => statusNoticeLayout.set({ height: 0, readingHeight: 0, holdOnShrink: false, atOnce: false }));

	// Only Dismiss may move the text to close the space. Any other time a notice goes or gets shorter, the text stays put.
	// Open puts another text there, so the last line goes with its room before that text is drawn.
	function publishLayout(height: number) {
		if (lines.length) dismissed = false;
		const atOnce = opened && !lines.length;
		opened = false;
		if (height === publishedHeight) return;
		statusNoticeLayout.set({ height, readingHeight: atOnce ? 0 : height || $statusNoticeLayout.readingHeight, holdOnShrink: !dismissed && !atOnce, atOnce });
		publishedHeight = height;
	}

	// Capsules still fading. One notice can give way to another that is dismissed before the first has gone.
	const leaving = new Set<HTMLElement>();

	function closeRoom() {
		if (!lines.length && !leaving.size && $statusNoticeLayout.readingHeight) statusNoticeLayout.set({ height: 0, readingHeight: 0, holdOnShrink: !dismissed, atOnce: false });
	}

	const fileName = (path: string): string => path.slice(path.lastIndexOf('/') + 1);

	// Svelte fires outroend for a zero-length exit too, and not for one that a returning notice cancels.
	function finishLeaving({ currentTarget }: { currentTarget: HTMLElement }) {
		leaving.delete(currentTarget);
		closeRoom();
	}

	function restoreNotice(node: HTMLElement) {
		node.classList.remove('leaving');
		leaving.delete(node);
		return { duration: 0 };
	}

	// Svelte keeps the result for the next exit when a returning notice cancels this one. It calls a returned function on
	// every exit, before the next paint, so a notice that leaves again gives up its place again.
	function leaveNotice(node: HTMLElement) {
		return () => {
			node.classList.add('leaving');
			leaving.add(node);
			if ($statusNoticeLayout.atOnce || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return { duration: 0 };
			return { duration: parseFloat(getComputedStyle(node).animationDuration) * 1000 };
		};
	}

	let dismissErrorToastId: string | undefined;
	$: if (dismissErrorToastId && !lines.some((line) => line.kind === 'security')) {
		if (!document.activeElement?.closest('.toast:not(.toast--pinned)')) {
			toasts.dismiss(dismissErrorToastId);
		}
		dismissErrorToastId = undefined;
	}

	async function dismiss() {
		try {
			await dismissSecurityAlert(() => { dismissed = lines.some((line) => line.kind === 'security'); });
		} catch (error) {
			console.warn('[security] notice dismissal failed', error);
			if (lines.some((line) => line.kind === 'security')) {
				dismissErrorToastId = toasts.show('Couldn’t dismiss the security notice. Try again.', 'error');
			}
		}
	}

	// Read focus before Svelte makes the outgoing notice inert. It then rests on the strip, where no key acts: the next
	// Enter was meant for the action that went, and in the message box it would send the draft.
	$: if (strip) void restLeavingFocus(strip, lines);
	async function restLeavingFocus(root: HTMLElement, next: typeof lines) {
		const button = document.activeElement;
		const outgoing = button?.matches('.notice-action:focus-visible') && root.contains(button) ? button.closest('.notice') : null;
		// The same line can turn to another document. Its button then waits, and a waiting button can't hold focus.
		if (!outgoing || (!actionWaits && next.some(({ kind }) => outgoing.classList.contains(kind)))) return;
		await tick();
		if (document.activeElement !== document.body && document.activeElement !== button) return;
		if (!actionsCovered) root.focus({ preventScroll: true });
	}

	function fitReport(detail: HTMLElement, _report: readonly (string | null)[]) {
		const headline = detail.previousElementSibling;
		const capsule = detail.closest('.notice');
		if (!headline || !capsule || typeof ResizeObserver === 'undefined') return;
		const fit = () => {
			const name = detail.querySelector('[data-name-minimum]');
			const need = Array.from(detail.children, (part) =>
				(part.matches('.notice-path') ? name ?? part : part).getBoundingClientRect().width,
			).reduce((total, width) => total + width, 0);
			const gap = parseFloat(getComputedStyle(detail).columnGap);
			capsule.classList.toggle('wide-report', need + gap * (detail.childElementCount - 1) > headline.getBoundingClientRect().width);
		};
		const observer = new ResizeObserver(fit);
		observer.observe(headline);
		const watchParts = () => {
			for (const part of detail.querySelectorAll(':scope > span, [data-name-minimum]')) observer.observe(part);
			fit();
		};
		watchParts();
		return { update: watchParts, destroy: () => observer.disconnect() };
	}
</script>

<!-- The notice floats under the header. The wrapper registers as the toast-top surface so toasts land
     below the notice's settled position while it animates in. -->
<div class="status-notices" class:shown={lines.length > 0} tabindex="-1" bind:clientHeight={stripHeight} bind:this={strip}>
<div class="notice-stack" use:toastTopSurface>
{#each lines as line (line.kind)}
	{#if line.kind === 'restart'}
		<div class="notice restart" in:restoreNotice|global out:leaveNotice|global onoutroend={finishLeaving}>
			<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
			{#if line.countdown != null}
				<!-- Only the state word is a live region: the countdown changes every second and is read on demand. -->
				<span class="notice-text"><span class="notice-state" role="status" aria-live="polite">Restarting</span> {line.text}</span>
			{:else if line.title != null}
				<!-- The title keeps its distinguishing end inside the quotes. -->
				<span class="notice-text notice-waits" role="status" aria-live="polite"><span class="notice-lead">{line.text}</span> <span class="notice-quote">“<MiddleName name={line.title} tail={keptEnd(line.title)} />”</span></span>
			{:else}
				<span class="notice-text" role="status" aria-live="polite">{line.text}</span>
			{/if}
		</div>
	{:else if line.kind === 'connection'}
		<div class="notice connection" role="status" aria-live="polite" in:restoreNotice|global out:leaveNotice|global onoutroend={finishLeaving}>
			<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
			<span class="notice-text">{line.text}</span>
			<button class="notice-action press-tint" inert={actionsCovered} tabindex={actionsCovered ? -1 : 0} onclick={reconnectNow}>Retry</button>
		</div>
	{:else if line.kind === 'unsaved'}
		<div class="notice unsaved" role="alert" in:restoreNotice|global out:leaveNotice|global onoutroend={finishLeaving}>
			<svg class="notice-mark" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/></svg>
			<span class="notice-text" class:notice-file={line.name}>{line.text}{#if line.name}&nbsp;<span class="notice-quote"><MiddleName name={line.name} tail={extensionOf(line.name)} /></span>{/if}</span>
			<button class="notice-action press-tint" inert={actionsCovered} tabindex={actionsCovered ? -1 : 0} disabled={actionWaits} onclick={() => { opened = true; openUnsaved(line.opens); }}>Open</button>
		</div>
	{:else}
		<div class="notice security" role="alert" in:restoreNotice|global out:leaveNotice|global onoutroend={finishLeaving}>
			<svg class="notice-mark" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/></svg>
			<span class="notice-body">
				<span class="notice-text">{line.text}</span>
				{#if line.report}<span class="notice-detail" use:fitReport={[line.report, line.date]}>{#if line.date}<span>{line.date}</span><span aria-hidden="true">·</span>{/if}<span>Report:</span> <code class="notice-path"><MiddleName name={line.report} tail={fileName(line.report)} /></code></span>{/if}
			</span>
			<button class="notice-action press-tint" inert={actionsCovered} tabindex={actionsCovered ? -1 : 0} disabled={actionWaits} onclick={dismiss}>Dismiss</button>
		</div>
	{/if}
{/each}
</div>
</div>

<style>
	/* The strip floats above the column and feeds its live height to the header band. With a document or item open
	   beside the chat or list, it stays over the chat or list and that pane takes no room for it ([data-notice-clear]).
	   The capsule takes taps. Strip padding supplies the gaps above and below the active capsule. */
	.status-notices {
		position: absolute; z-index: 10;
		top: var(--header-bottom); left: 0; right: calc(var(--artifact-header-inset, 0px) + var(--pane-overlay-inset, 0px));
		pointer-events: none; outline: none;
	}
	.status-notices.shown { padding: var(--notice-gap) 0; }
	/* app.css gives everything a 0.01ms transition here, which would measure the strip once without its padding. */
	@media (prefers-reduced-motion: reduce) { .status-notices { transition: none; } }
	.notice-stack { display: flex; flex-direction: column; align-items: center; }
	/* One compact capsule per notice: a floating card on the elevated surface, never a tinted fill. Every capsule is
	   at least as tall as an action (--notice-action-height) plus its inset and border, with or without an action. */
	.notice {
		pointer-events: auto;
		box-sizing: border-box;
		width: min(var(--notice-max-width), 100% - 2 * var(--space-4));
		min-height: calc(var(--notice-action-height) + 2 * var(--space-1) + 2 * var(--hairline));
		display: flex; align-items: center; gap: var(--space-2);
		padding: var(--space-1) var(--space-1) var(--space-1) var(--space-4);
		background: var(--bg-elevated); color: var(--text-primary);
		border: var(--hairline) solid var(--border); border-radius: var(--radius-pill);
		box-shadow: var(--glass-elevation-1);
		font-size: var(--text-subhead); font-weight: var(--fw-medium); line-height: var(--lh-tight);
		animation: dropIn var(--dur-tight) var(--ease-entrance) both;
	}
	/* Keep the outgoing capsule visible over the band while the live stack gives up its layout height. */
	.notice:global(.leaving) {
		position: absolute; top: var(--notice-gap); inset-inline: 0; margin-inline: auto;
		pointer-events: none; animation: noticeExit var(--dur-tight) var(--ease-entrance) both;
	}
	@keyframes noticeExit { to { opacity: 0; transform: translateY(calc(-1 * var(--space-2))); } }
	/* Without an action, the text keeps the same inset on both sides. */
	.notice.restart { padding-right: var(--space-4); }
	.notice-mark { flex-shrink: 0; }
	.connection .notice-mark { color: var(--amber); }
	.restart .notice-mark { color: var(--accent); }
	.security .notice-mark, .unsaved .notice-mark { color: var(--red-text); }
	.notice-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: var(--space-px-2); }
	.notice-text { flex: 1; min-width: 0; }
	.notice-body .notice-text { flex: none; }
	.notice-waits { display: flex; flex-wrap: wrap; gap: 0 var(--space-1); }
	.notice-quote { display: flex; flex: 1 1 var(--touch-target); min-width: 0; max-width: 100%; }
	.notice-file { display: flex; white-space: nowrap; }
	/* The date and shortened report share a row; it can extend under Dismiss. */
	.notice-detail {
		display: flex; gap: var(--space-1); min-width: 0; white-space: nowrap;
		font-size: var(--text-caption); font-weight: var(--fw-regular); color: var(--text-secondary);
	}
	.notice-path { flex: 0 1 auto; min-width: 0; display: flex; font-family: var(--font-mono); }
	.notice-action {
		position: relative; flex-shrink: 0;
		min-height: var(--notice-action-height); padding: 0 var(--space-3);
		background: none; border: none; border-radius: var(--radius-pill);
		color: var(--accent-text); font: inherit; font-weight: var(--fw-semibold);
		cursor: pointer;
	}
	.notice-action:hover { background: var(--bg-hover); }
	/* Keeps its room while it waits, so nothing moves when it comes in. */
	.notice-action:disabled { opacity: 0; cursor: default; }
	/* Where touch is present, the pressable area is a full touch target. It stays inside the strip, so the notice takes no more room. */
	@media (any-pointer: coarse) { .notice-action::after { content: ''; position: absolute; inset: calc((var(--touch-target) - 100%) / -2) 0; } }
	.notice-action:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
	@media (max-width: 768px) {
		/* The notices belong to the header band, so they move with the header on an empty chat. */
		.status-notices { transform: translateY(var(--empty-parallax-offset, 0)); }
		.notice { width: calc(100% - 2 * var(--space-3)); }
	}
	.security:global(.wide-report) { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; row-gap: 0; }
	.security:global(.wide-report) .notice-body { display: contents; }
	.security:global(.wide-report) .notice-action { grid-column: 3; grid-row: 1; }
	.security:global(.wide-report) .notice-detail {
		grid-column: 2 / -1; grid-row: 2; padding-bottom: var(--space-1); padding-inline-end: var(--space-2);
	}
</style>
