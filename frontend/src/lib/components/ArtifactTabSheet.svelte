<!--
	The list of open side-panel items.

	Presentation, gesture, focus, history back layer, responsive geometry and
	accessibility all belong to `AdaptiveDrawer`; this component owns only the
	list and its selection/close semantics. It previously duplicated all of that
	machinery, and the duplicate drifted: its background referenced a token that
	never existed, so the browser dropped the declaration and the sheet rendered
	transparent over the content beneath it.
-->
<script lang="ts">
	import AdaptiveDrawer from '$lib/components/ui/AdaptiveDrawer.svelte';
	import { isTabChanged, type ArtifactTab } from '$lib/stores/artifactWorkspace';
	import { emailDraftHeaders } from '$lib/stores/emailDraftHeaders';
	import { emailTabTitle } from '$lib/emailDraft';
	import MiddleName from './MiddleName.svelte';
	import { extensionOf, tabIcon, tabIconKind } from './ArtifactTabStrip.svelte';

	let { tabs, activeKey, onSelect, onClose, onCloseSheet }: {
		tabs: ArtifactTab[];
		activeKey: string | null;
		onSelect: (instanceId: string) => void;
		onClose: (instanceId: string) => void;
		onCloseSheet: () => void;
	} = $props();

	function pick(instanceId: string) {
		onSelect(instanceId);
		onCloseSheet();
	}
</script>

<AdaptiveDrawer ariaLabel="Open side panel items" heading="Open items" onClose={onCloseSheet}>
	<ul class="sheet-list">
		{#each tabs as t (t.instanceId)}
			{@const title = emailTabTitle(t.artifactId ? $emailDraftHeaders[t.artifactId] : undefined, t.title)}
			<li class="sheet-row" class:active={t.instanceId === activeKey}>
				<button
					class="sheet-pick press-tint"
					type="button"
					aria-current={t.instanceId === activeKey}
					data-drawer-autofocus={t.instanceId === activeKey ? '' : undefined}
					onclick={() => pick(t.instanceId)}
				>
					<!-- The strip's own glyph pick. The sheet is not told which documents are images, so they draw as pages here. -->
					<span class="sheet-ico">
						{@render tabIcon(tabIconKind(t, { email: !!(t.artifactId && $emailDraftHeaders[t.artifactId]), image: false }), 16, 1.7, undefined)}
					</span>
					<span class="sheet-title"><MiddleName name={title} tail={extensionOf(title)} /></span>
					{#if t.status === 'error' || t.status === 'unavailable'}
						<span class="sheet-tag err">{t.status === 'error' ? 'Failed' : 'Unavailable'}</span>
					{:else if t.status === 'readonly'}
						<span class="sheet-tag">Read-only</span>
					{:else if isTabChanged(t)}
						<span class="sheet-dot" aria-label="Updated elsewhere"></span>
					{/if}
				</button>
				<button class="sheet-close" type="button" aria-label="Close {title}" onclick={() => onClose(t.instanceId)}>
					<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M18 6 6 18M6 6l12 12" /></svg>
				</button>
			</li>
		{/each}
	</ul>
</AdaptiveDrawer>

<style>
	.sheet-list { list-style: none; margin: 0; padding: 0; }
	.sheet-row {
		display: flex; align-items: center; gap: 2px;
		border-radius: var(--radius-sm);
	}
	.sheet-row.active { background: var(--accent-wash); }
	.sheet-pick {
		flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px;
		padding: 12px 8px; background: none; border: none; cursor: pointer;
		font: inherit; font-size: var(--text-body); color: var(--text-primary); text-align: left;
	}
	.sheet-row.active .sheet-pick { color: var(--accent-text); font-weight: var(--fw-medium); }
	.sheet-ico { display: flex; flex-shrink: 0; color: var(--text-tertiary); }
	.sheet-row.active .sheet-ico { color: var(--accent-text); }
	.sheet-title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
	.sheet-dot {
		flex-shrink: 0; width: 8px; height: 8px;
		border-radius: var(--radius-circle); background: var(--accent);
	}
	.sheet-tag {
		flex-shrink: 0; font-size: var(--text-caption); color: var(--text-tertiary);
		background: color-mix(in srgb, var(--text-primary) 7%, transparent);
		border-radius: var(--radius-pill); padding: 2px 8px;
	}
	.sheet-tag.err { color: var(--red-text); background: var(--red-bg); }
	.sheet-close {
		flex-shrink: 0; display: flex; align-items: center; justify-content: center;
		width: 36px; height: 36px; margin-right: 4px; border-radius: var(--radius-xs);
		background: none; border: none; cursor: pointer; color: var(--text-tertiary);
	}
	.sheet-close:hover { color: var(--red); background: var(--bg-hover); }
	.sheet-pick:focus-visible, .sheet-close:focus-visible {
		outline: 2px solid var(--accent); outline-offset: -2px; border-radius: var(--radius-sm);
	}
	@media (max-width: 620px) {
		.sheet-close { width: 44px; height: 44px; }
	}
</style>
