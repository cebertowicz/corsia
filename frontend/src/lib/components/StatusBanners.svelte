<script lang="ts">
	import { onDestroy } from 'svelte';
	import { connectionState, drainStatus, refreshDrainStatus, securityAlert, dismissSecurityAlert } from '$lib/stores/connection';
	import type { DrainStatus } from '$lib/stores/connection';
	import { token } from '$lib/stores/auth';
	import { reconnectNow } from '$lib/ws';
	import { updateOperation } from '$lib/update/store';
	import { holdsNewWork } from '$lib/update/model';
	import { toastTopSurface } from '$lib/stores/toastTop';

	function blockingWork(status: Exclude<DrainStatus, null>): string {
		const parts: string[] = [];
		const add = (count: number, singular: string, plural = `${singular}s`) => {
			if (count > 0) parts.push(`${count} ${count === 1 ? singular : plural}`);
		};
		add(status.turnAdmissions, 'turn admission');
		add(status.activeTurns, 'active turn');
		add(status.hostAccessSupervisors, 'host-access supervisor');
		add(status.ownedProcessGroups, 'owned process group');
		add(status.browserCommands, 'browser command');
		return parts.join(', ') || `${status.activeProcesses} blocking work item${status.activeProcesses === 1 ? '' : 's'}`;
	}

	function additionalBlockingWork(status: Exclude<DrainStatus, null>): string {
		const parts: string[] = [];
		const add = (count: number, singular: string, plural = `${singular}s`) => {
			if (count > 0) parts.push(`${count} ${count === 1 ? singular : plural}`);
		};
		add(
			Math.max(status.activeTurns, status.blockingTurns.length) - 1,
			'more active turn',
			'more active turns',
		);
		add(status.turnAdmissions, 'turn admission');
		add(status.hostAccessSupervisors, 'host-access supervisor');
		add(status.ownedProcessGroups, 'owned process group');
		add(status.browserCommands, 'browser command');
		return parts.join(', ');
	}

	$: updateOwnsDrain = holdsNewWork($updateOperation);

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
</script>

<!-- Notices float over the top of the column, just under the header. They take no room in its flow, so the
     content under them does not move when one appears or goes. -->
<div class="status-notices">
{#if $securityAlert}
	<div class="notice security" role="alert" use:toastTopSurface>
		<svg class="notice-mark" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 9v4"/><path d="M12 17h.01"/><path d="M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/></svg>
		<span class="notice-body">
			<span class="notice-text">
				Security audit ({$securityAlert.date}): {$securityAlert.vulns} vulnerabilit{$securityAlert.vulns === 1 ? 'y' : 'ies'}
				{#if $securityAlert.errors > 0}+ {$securityAlert.errors} error{$securityAlert.errors === 1 ? '' : 's'}{/if}
				found
			</span>
			<code class="notice-detail" title={$securityAlert.report}>{$securityAlert.report}</code>
		</span>
		<button class="notice-action" onclick={() => $token && dismissSecurityAlert()}>Dismiss</button>
	</div>
{/if}

{#if $drainStatus?.active && !updateOwnsDrain}
	<div class="notice restart" role="status" aria-live="polite" use:toastTopSurface>
		<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
		<span class="notice-text">
			{#if $drainStatus.countdown != null}
				Restarting in {$drainStatus.countdown}s...
			{:else if $drainStatus.blockingTurns.length > 0}
				Restart pending — waiting on “{$drainStatus.blockingTurns[0].title}” ({$drainStatus.blockingTurns[0].threadId}){#if additionalBlockingWork($drainStatus)} and {additionalBlockingWork($drainStatus)}{/if}
			{:else if $drainStatus.activeProcesses > 0}
				Restart pending — waiting on {blockingWork($drainStatus)}
			{:else}
				Restart pending — draining...
			{/if}
		</span>
	</div>
{:else if $connectionState === 'disconnected' || $connectionState === 'error'}
	<div class="notice connection" role="status" aria-live="polite" use:toastTopSurface>
		<svg class="notice-mark spin" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 12a9 9 0 11-6.219-8.56"/></svg>
		<span class="notice-text">{$connectionState === 'error' ? 'Connection error' : 'Reconnecting...'}</span>
		<button class="notice-action" onclick={reconnectNow}>Retry</button>
	</div>
{/if}
</div>

<style>
	/* Laid over the column like the header, so a notice covers the content's top edge instead of pushing it down.
	   The strip itself lets taps through; only the capsules take them. */
	.status-notices {
		position: absolute; z-index: 9;
		top: calc(var(--header-bottom) + var(--space-2)); left: 0; right: 0;
		display: flex; flex-direction: column; align-items: center; gap: var(--space-2);
		pointer-events: none;
	}
	/* One compact capsule per notice: a floating card on the elevated surface, never a tinted fill. */
	.notice {
		pointer-events: auto;
		box-sizing: border-box;
		width: min(var(--notice-max-width), 100% - 2 * var(--space-4));
		min-height: var(--touch-target);
		display: flex; align-items: center; gap: var(--space-2);
		padding: var(--space-1) var(--space-1) var(--space-1) var(--space-4);
		background: var(--bg-elevated); color: var(--text-primary);
		border: 1px solid var(--border); border-radius: var(--radius-pill);
		box-shadow: var(--glass-elevation-1);
		font-size: var(--text-subhead); font-weight: var(--fw-medium); line-height: var(--lh-tight);
		animation: notice-in var(--dur-tight) var(--ease-entrance) both;
	}
	/* Without an action, the text keeps the same inset on both sides. */
	.notice.restart { padding-right: var(--space-4); }
	.notice-mark { flex-shrink: 0; }
	.connection .notice-mark { color: var(--amber); }
	.restart .notice-mark { color: var(--accent); }
	.security .notice-mark { color: var(--red-text); }
	.notice-body { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: var(--space-px-2); }
	.notice-text { flex: 1; min-width: 0; }
	.notice-body .notice-text { flex: none; }
	.notice-detail {
		font-family: var(--font-mono); font-size: var(--text-caption); font-weight: var(--fw-regular);
		color: var(--text-secondary); overflow-wrap: anywhere;
	}
	.notice-action {
		flex-shrink: 0;
		min-height: var(--touch-target); padding: 0 var(--space-3);
		background: none; border: none; border-radius: var(--radius-pill);
		color: var(--accent-text); font: inherit; font-weight: var(--fw-semibold);
		cursor: pointer;
	}
	.notice-action:hover { background: var(--bg-hover); }
	.notice-action:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
	@keyframes notice-in {
		from { opacity: 0; transform: translateY(calc(-1 * var(--space-2))); }
		to { opacity: 1; transform: none; }
	}
	@keyframes notice-fade-in {
		from { opacity: 0; }
		to { opacity: 1; }
	}
	@media (prefers-reduced-motion: reduce) {
		.notice { animation-name: notice-fade-in; }
	}
	@media (max-width: 768px) {
		.notice { width: calc(100% - 2 * var(--space-3)); }
		.notice-detail { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; overflow-wrap: normal; }
	}
</style>
