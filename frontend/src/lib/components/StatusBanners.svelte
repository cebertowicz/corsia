<script lang="ts">
	import { onDestroy, tick } from 'svelte';
	import { connectionInterrupted, drainStatus, refreshDrainStatus, securityAlert, dismissSecurityAlert } from '$lib/stores/connection';
	import { token } from '$lib/stores/auth';
	import { reconnectNow } from '$lib/ws';
	import { updateOperation } from '$lib/update/store';
	import { holdsNewWork } from '$lib/update/model';
	import { toastTopSurface } from '$lib/stores/toastTop';
	import { statusNoticesHeight } from '$lib/stores/statusNotices';
	import { focusableElements } from '$lib/actions/focusTrap';
	import MiddleName from './MiddleName.svelte';
	import { statusNoticeLines } from './statusNoticeLines';

	$: updateOwnsDrain = holdsNewWork($updateOperation);
	$: lines = statusNoticeLines({ connectionInterrupted: $connectionInterrupted, drain: $drainStatus, updateOwnsDrain, security: $securityAlert });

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

	// The strip's laid-out height: its gap under the header, the capsules and the same gap under the lowest one (0 with
	// no notice). The header's band reaches down by it, and views add it to their top padding, so nothing sits under a
	// notice at the top of a view; layout height ignores the entrance transform.
	let stripHeight = 0;
	// Start a clear in the same update as the outro, before the observer measures the emptied strip.
	$: statusNoticesHeight.set(lines.length ? stripHeight : 0);
	onDestroy(() => statusNoticesHeight.set(0));

	const fileName = (path: string): string => path.slice(path.lastIndexOf('/') + 1);

	function restoreNotice(node: HTMLElement) {
		node.classList.remove('leaving');
		return { duration: 0 };
	}

	function leaveNotice(node: HTMLElement) {
		node.classList.add('leaving');
		if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return { duration: 0 };
		const duration = parseFloat(getComputedStyle(node).animationDuration) * 1000;
		return { duration };
	}

	async function dismiss(event: MouseEvent) {
		const button = event.currentTarget as HTMLButtonElement;
		const main = button.closest('main');
		const keyboard = event.detail === 0 && document.activeElement === button;
		if (!$token || !(await dismissSecurityAlert()) || !keyboard || !main) return;
		await tick();
		if (document.activeElement !== document.body && document.activeElement !== button) return;
		const composer = main.querySelector<HTMLElement>('[data-message-composer]:not([aria-disabled="true"])');
		const nextAction = main.querySelector<HTMLElement>('.notice:not(.leaving) .notice-action');
		const firstControl = focusableElements(main).find((control) => control.tabIndex >= 0
			&& !control.closest('header, .status-notices, .main-close-tap, [inert], [hidden]')
			&& control.checkVisibility?.({ visibilityProperty: true }) !== false);
		(nextAction ?? composer ?? firstControl)?.focus({ preventScroll: true });
	}
</script>

<!-- Notices float over the top of the column, just under the header, whose band reaches down behind them. The stack
     registers as one toast-top surface: its box is laid out without the capsules' entrance transform and ends at the
     lowest capsule, so toasts land under the final position. -->
<div class="status-notices" class:shown={lines.length > 0} bind:clientHeight={stripHeight}>
<div class="notice-stack" use:toastTopSurface>
{#each lines as line (line.kind)}
	{#if line.kind === 'restart'}
		<div class="notice restart" in:restoreNotice|global out:leaveNotice|global>
			<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
			{#if line.countdown != null}
				<!-- Only the state word is a live region: the countdown changes every second and is read on demand. -->
				<span class="notice-text"><span class="notice-state" role="status" aria-live="polite">Restarting</span> {line.text}</span>
			{:else if line.title != null}
				<!-- The title keeps its distinguishing end inside the quotes. -->
				<span class="notice-text notice-waits" role="status" aria-live="polite"><span class="notice-lead">{line.text}</span> <span class="notice-quote">“<MiddleName name={line.title} tail={line.title.length > 20 ? line.title.slice(-4) : undefined} />”</span></span>
			{:else}
				<span class="notice-text" role="status" aria-live="polite">{line.text}</span>
			{/if}
		</div>
	{:else if line.kind === 'connection'}
		<div class="notice connection" role="status" aria-live="polite" in:restoreNotice|global out:leaveNotice|global>
			<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
			<span class="notice-text">{line.text}</span>
			<button class="notice-action press-tint" onclick={reconnectNow}>Retry</button>
		</div>
	{:else}
		<div class="notice security" role="alert" in:restoreNotice|global out:leaveNotice|global>
			<svg class="notice-mark" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/></svg>
			<span class="notice-body">
				<span class="notice-text">{line.text}</span>
				{#if line.report}<span class="notice-detail">{#if line.date}<span>{line.date}</span><span aria-hidden="true">·</span>{/if}<span>Report:</span> <code class="notice-path"><MiddleName name={line.report} tail={fileName(line.report)} /></code></span>{/if}
			</span>
			<button class="notice-action press-tint" onclick={dismiss}>Dismiss</button>
		</div>
	{/if}
{/each}
</div>
</div>

<style>
	/* Laid over the column like the header, and above it, so the header's band (Header.svelte) reaches down behind the
	   capsules. Views reserve the strip's height in their top padding. The strip itself lets taps through; only the
	   capsules take them. Its gaps above and below the capsules are padding, so an empty strip is 0 tall. */
	.status-notices {
		position: absolute; z-index: 10;
		top: var(--header-bottom); left: 0; right: 0;
		pointer-events: none;
	}
	.status-notices.shown { padding: var(--space-2) 0; }
	.notice-stack { display: flex; flex-direction: column; align-items: center; gap: var(--space-2); }
	/* One compact capsule per notice: a floating card on the elevated surface, never a tinted fill. Every capsule is
	   as tall as an action's tap area plus its inset and border, with or without an action. */
	.notice {
		pointer-events: auto;
		box-sizing: border-box;
		width: min(var(--notice-max-width), 100% - 2 * var(--space-4));
		min-height: calc(var(--touch-target) + 2 * var(--space-1) + 2 * var(--hairline));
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
		position: absolute; top: var(--space-2); inset-inline: 0; margin-inline: auto;
		pointer-events: none; animation: noticeExit var(--dur-tight) var(--ease-entrance) both;
	}
	@keyframes noticeExit { to { opacity: 0; transform: translateY(calc(-1 * var(--space-2))); } }
	/* Without an action, the text keeps the same inset on both sides. */
	.notice.restart { padding-right: var(--space-4); }
	.notice-mark { flex-shrink: 0; }
	.connection .notice-mark { color: var(--amber); }
	.restart .notice-mark { color: var(--accent); }
	.security .notice-mark { color: var(--red-text); }
	.notice-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: var(--space-px-2); }
	/* The standard capsule fits on one line at 393px. Narrower columns can wrap the headline. */
	.notice-text { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
	.notice-body .notice-text { flex: none; }
	.notice-waits { display: flex; gap: var(--space-1); }
	.notice-lead { flex: none; }
	.notice-quote { display: flex; min-width: 0; }
	/* One line at every width: the audit's day, then the report path shortened in the middle so its file name stays
	   (MiddleName). */
	.notice-detail {
		display: flex; gap: var(--space-1); min-width: 0; white-space: nowrap;
		font-size: var(--text-caption); font-weight: var(--fw-regular); color: var(--text-secondary);
	}
	.notice-path { flex: 0 1 auto; min-width: 0; display: flex; font-family: var(--font-mono); }
	.notice-action {
		flex-shrink: 0;
		min-height: var(--touch-target); padding: 0 var(--space-3);
		background: none; border: none; border-radius: var(--radius-pill);
		color: var(--accent-text); font: inherit; font-weight: var(--fw-semibold);
		cursor: pointer;
	}
	.notice-action:hover { background: var(--bg-hover); }
	.notice-action:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
	@media (max-width: 768px) {
		/* The notices belong to the header band, so they move with the header on an empty chat. */
		.status-notices { transform: translateY(var(--empty-parallax-offset, 0)); }
		.notice { width: calc(100% - 2 * var(--space-3)); }
	}
	@media (max-width: 360px) {
		.notice-text { white-space: normal; overflow: visible; }
		.notice-waits { flex-wrap: wrap; row-gap: 0; }
		.notice.security { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; row-gap: 0; }
		.security .notice-body { display: contents; }
		.security .notice-action { grid-column: 3; grid-row: 1; }
		.notice-detail { grid-column: 2 / -1; grid-row: 2; padding-bottom: var(--space-1); padding-inline-end: var(--space-2); }
	}
</style>
