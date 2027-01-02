<script lang="ts">
	import { activeThread, activeThreadId, coordinationThreads, isNavAgent } from '$lib/stores/threads';
	import { threadLocalOnly } from '$lib/stores/threadLocalOnly';
	import { requestModelSheet } from '$lib/stores/modelSheetRequest';
	import { threadSettingsOpen } from '$lib/stores/threadSettings';
	import { openProjectSettings as showProjectSettings, openWorkspaceSettings as showWorkspaceSettings } from '$lib/stores/settingsNavigation';
	import { sidebarCollapsed } from '$lib/stores/ui';
	import { listedNeedsYou } from '$lib/stores/threadPlanStates';
	import { isMobile } from '$lib/stores/viewport';
	import { uiScope } from '$lib/stores/uiScope';
	import { measurementScopeTitle } from '$lib/stores/measurementScopeTitle';
	import { canvasHeader } from '$lib/stores/canvasHeader';
	import { documentBar } from '$lib/stores/documentBar';
	import { headerAside } from '$lib/stores/headerAside';
	import { paneOpen } from '$lib/stores/paneOpen';
	import HeaderDocTitle from './HeaderDocTitle.svelte';
	import { haptic } from '$lib/haptic';
	import { toastTopSurface } from '$lib/stores/toastTop';
	import { statusNoticeLayout } from '$lib/stores/statusNotices';
	import { inlineReach } from '$lib/actions/inlineReach';
	import { openMeasurementFromThread } from '$lib/stores/measurementNavigation';
	import type { HeaderProps } from '$lib/headerProps';

	let { onToggleSidebar, onTogglePane, onMeasurement, onRightControlsWidth, activeView, conductorThreadId, hasPane = true, artifactHeaderInset = null }: HeaderProps = $props();

	const h = $derived($canvasHeader);
	const isTakeover = $derived(h != null);
	const scopeTitle = $derived($uiScope?.name ?? 'Workspace');
	const designatedName = $derived($coordinationThreads.find((thread) => thread.id === conductorThreadId)?.title || ($uiScope ? 'Conductor' : 'CORSIA'));
	const isConductorThread = $derived(conductorThreadId != null && $activeThreadId === conductorThreadId);
	/** A document holds the canvas: its name opens the open-files list and its own controls join this bar. */
	const titleAction = $derived(isTakeover ? h?.titleAction ?? null : null);
	const docBar = $derived(titleAction ? $documentBar : null);
	/** On a phone a document is left by Back, not the sidebar: the sidebar toggle goes, and Back carries its needs-you dot. */
	const phoneDocument = $derived($isMobile && titleAction != null);
	// A phone hides the menu, so its toggle carries the menu rows' needs-you dot.
	const menuNeedsYou = $derived($isMobile && $listedNeedsYou);
	const backNeedsYou = $derived(phoneDocument && $listedNeedsYou);
	/** On a phone with the panel closed, Toggle panel moves into the document's Details as Show panel; open, it is back here to close it. */
	const paneMoved = $derived(phoneDocument && docBar != null && !$paneOpen);

	// isConductor only when no thread is active at all (home/conductor landing).
	// When activeThreadId is set but activeThread is null we are loading or
	// viewing a subagent thread (hidden from the threads store) — show neutral
	// scope title instead of the misleading "conductor" label during that gap.
	const isConductor = $derived(!isTakeover && $activeThread == null && $activeThreadId == null);

	let overflowOpen = $state(false);
	let headerEl = $state<HTMLElement>();
	const overflowActions = $derived((h?.actions ?? []).filter((a) => !a.primary && !a.wideOnly));
	// PL-2: an agent thread opens its own scope, a conductor thread its project.
	const isLaneThread = $derived($activeThread != null && isNavAgent($activeThread));
	const showMeasures = $derived(activeView === 'chat' && !isTakeover && (isConductorThread || isLaneThread));
	const hasOverflow = $derived(overflowActions.length > 0);
	const measuresLabel = $derived(`Measurement for ${isConductorThread ? scopeTitle : ($activeThread?.title ?? 'this agent')}`);
	// LO1: the badge shows exactly when Local only is in force: the thread's own, inherited, or the project's.
	const showLocalOnly = $derived(activeView === 'chat' && !isTakeover && $activeThread != null
		&& threadLocalOnly($activeThread).effective);

	function openMeasures() {
		haptic();
		const threadId = $activeThread?.id ?? conductorThreadId ?? null;
		if (threadId) {
			openMeasurementFromThread({
				threadId,
				agentId: isConductorThread ? null : ($activeThread?.id ?? null),
				projectId: $activeThread?.project_id ?? $uiScope?.id ?? null,
				isConductor: isConductorThread,
			});
		}
		onMeasurement?.();
	}

	function toggleSidebar() { haptic(); onToggleSidebar(); }
	/** A press on a shell toggle leaves focus where the reader is (a field they are writing in stays theirs); a click still toggles, and so do the keys. */
	const keepFocus = (event: MouseEvent) => event.preventDefault();
	function back() { haptic(); overflowOpen = false; h?.onBack?.(); }
	function run(fn: () => void) { overflowOpen = false; fn(); }
	function openThreadSettings() {
		haptic();
		threadSettingsOpen.update((open) => !open);
	}
	function openLocalOnlySettings() {
		haptic();
		requestModelSheet({ focusLocalOnly: true });
	}
	function openProjectSettings() {
		haptic();
		if ($uiScope) showProjectSettings($uiScope.id);
	}
	function openWorkspaceSettings() {
		haptic();
		showWorkspaceSettings();
	}
</script>

{#snippet gearIcon()}
	<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round">
		<circle cx="12" cy="12" r="3"/>
		<path d="M19.4 15a1.8 1.8 0 0 0 .36 2l.04.04a2.1 2.1 0 0 1-3 3l-.04-.04a1.8 1.8 0 0 0-2-.36 1.8 1.8 0 0 0-1.08 1.64V21a2.1 2.1 0 0 1-4.2 0v-.06A1.8 1.8 0 0 0 8.4 19.3a1.8 1.8 0 0 0-2 .36l-.04.04a2.1 2.1 0 0 1-3-3l.04-.04a1.8 1.8 0 0 0 .36-2 1.8 1.8 0 0 0-1.64-1.08H2a2.1 2.1 0 0 1 0-4.2h.06A1.8 1.8 0 0 0 3.7 8.3a1.8 1.8 0 0 0-.36-2l-.04-.04a2.1 2.1 0 0 1 3-3l.04.04a1.8 1.8 0 0 0 2 .36h.02A1.8 1.8 0 0 0 9.4 2.02V2a2.1 2.1 0 0 1 4.2 0v.06a1.8 1.8 0 0 0 1.08 1.64 1.8 1.8 0 0 0 2-.36l.04-.04a2.1 2.1 0 0 1 3 3l-.04.04a1.8 1.8 0 0 0-.36 2v.02A1.8 1.8 0 0 0 21 9.4h.06a2.1 2.1 0 0 1 0 4.2H21A1.8 1.8 0 0 0 19.4 15z"/>
	</svg>
{/snippet}

{#snippet titleInner()}
	{#if titleAction}
		<HeaderDocTitle title={h?.title ?? ''} action={titleAction} titleEnd={docBar?.titleEnd} onclick={() => run(titleAction.onClick)} />
	{:else if isTakeover}
		<span class="h-scope">{h?.title}</span>
		{#if h?.tag}<span class="h-cond-tag">{h.tag}</span>{/if}

	{:else if activeView === 'measurement'}
		<!-- The page is titled by its scope; the thread open before it is not its scope. -->
		<span class="h-scope">{$measurementScopeTitle}</span>
	{:else if isConductor}
		<svg class="h-cond-glyph" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l1.8 5 5 1.8-5 1.8L12 17l-1.8-5-5-1.8 5-1.8z"/></svg>
		<span class="h-scope">{scopeTitle}</span>
		<span class="h-cond-tag">{$uiScope ? 'conductor' : 'CORSIA'}</span>
	{:else if $activeThread}
		{#if isNavAgent($activeThread)}
			<svg class="h-cond-glyph" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="Agent"><path d="M12 3l1.8 5 5 1.8-5 1.8L12 17l-1.8-5-5-1.8 5-1.8z"/></svg>
		{/if}
		<span class="h-scope">{$activeThread.title}</span>
		{#if showLocalOnly}
			<button class="h-local-only" onclick={openLocalOnlySettings} aria-label="Local only. Change in model settings." title="Local only. Change in model settings.">
				<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="5" y="5" width="14" height="14" rx="3"/><path d="M9 12h6M12 9v6"/></svg>
				<span>Local only</span>
			</button>
		{/if}
	{:else}
		<span class="h-scope">{scopeTitle}</span>
	{/if}
{/snippet}

<header bind:this={headerEl} class="shell-header" class:shell-inset={$sidebarCollapsed} class:phone-document={phoneDocument} class:links={isTakeover && h?.links} class:with-notices={$statusNoticeLayout.height > 0} class:notice-beside={artifactHeaderInset !== null && $statusNoticeLayout.readingHeight > 0} data-document-bar-row data-tauri-drag-region use:toastTopSurface>
	<div
		class="chat-header"
		class:with-canvas={artifactHeaderInset !== null}
		style:--artifact-header-inset={artifactHeaderInset === null ? undefined : `${artifactHeaderInset}px`}
	>
		<div class="h-leading">
			<div class="h-zone h-left">
				{#if !phoneDocument}
					<button class="h-icon h-menu" data-shell-control onmousedown={keepFocus} onclick={toggleSidebar} title="Toggle sidebar" aria-label={menuNeedsYou ? 'Toggle sidebar · Needs you' : 'Toggle sidebar'}>
						<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="9" y1="4" x2="9" y2="20"/></svg>
						{#if menuNeedsYou}<span class="needs-you-dot" data-testid="menu-needs-you-dot" aria-hidden="true"></span>{/if}
					</button>
				{/if}
				{#if isTakeover && h?.onBack}
					{@const backName = `${h?.backLabel ?? 'Back'}${backNeedsYou ? ' · Needs you' : ''}`}
					<button class="h-back" class:h-back-phone={phoneDocument} onclick={back} title={h?.backLabel ?? 'Back'} aria-label={backName}>
						<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 18l-6-6 6-6"/></svg>
						<span class="h-back-label">{h?.backLabel ?? 'Back'}</span>
						{#if backNeedsYou}<span class="needs-you-dot" data-testid="back-needs-you-dot" aria-hidden="true"></span>{/if}
					</button>
				{/if}
			</div>

			<span class="h-title">{@render titleInner()}</span>
		</div>

		<div use:inlineReach={{ shell: headerEl, report: onRightControlsWidth }} class="h-zone h-right" data-document-bar-tools>
			<!-- A view's own control comes first in the item's tool group; the tab strip draws it before a document's tools when it holds them. -->
			{#if $headerAside && !($documentBar && !docBar)}<span class="h-aside">{@render $headerAside()}</span>{/if}
			{#if isTakeover && h?.actions?.length}
				{#each h.actions as a (a.id)}
					<button class="h-act" class:active={a.active} class:overflowable={!a.primary} class:wide-only={a.wideOnly} disabled={a.disabled} onclick={() => run(a.onClick)} title={a.title ?? a.label}>{a.label}</button>
				{/each}
			{/if}
			{#if showMeasures}
				<button class="h-icon" onclick={openMeasures} title={measuresLabel} aria-label={measuresLabel}>
					<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3v18h18M7 16l4-5 3 3 4-7"/></svg>
				</button>
			{/if}
			{#if hasOverflow}
				<button class="h-overflow" class:open={overflowOpen} onclick={() => (overflowOpen = !overflowOpen)} aria-label="More actions" title="More">
					<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><circle cx="5" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="19" cy="12" r="1.4"/></svg>
				</button>
			{/if}
			{#if activeView === 'chat' && !isTakeover && ($activeThread || isConductorThread)}
				<button class="h-icon" class:active={$threadSettingsOpen} onclick={openThreadSettings} title={isConductorThread ? `${designatedName} settings` : 'Chat settings'} aria-label={isConductorThread ? `${designatedName} settings` : 'Chat settings'}>
					{@render gearIcon()}
				</button>
			{:else if activeView === 'activity' && !phoneDocument && $uiScope}
				<button class="h-icon" onclick={openProjectSettings} title="Project settings" aria-label="Project settings">
					{@render gearIcon()}
				</button>
			{:else if activeView === 'activity' && !phoneDocument && !$uiScope}
				<button class="h-icon" onclick={openWorkspaceSettings} title="Workspace settings" aria-label="Workspace settings">
					{@render gearIcon()}
				</button>
			{/if}
			{#if docBar}{@render docBar.tools()}{/if}
			{#if hasPane && !paneMoved}
				<button class="h-icon" data-shell-control onmousedown={keepFocus} onclick={onTogglePane} title="Toggle panel" aria-label="Toggle panel">
					<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="15" y1="4" x2="15" y2="20"/></svg>
				</button>
			{/if}
		</div>
	</div>
</header>

{#if overflowOpen && hasOverflow}
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<button class="h-overflow-backdrop" onclick={() => (overflowOpen = false)} aria-label="Close menu"></button>
	<div class="h-overflow-sheet">
		{#each overflowActions as a (a.id)}
			<button class="h-ov-item press-tint" class:active={a.active} onclick={() => run(a.onClick)}>{a.label}</button>
		{/each}
	</div>
{/if}

<style>
	.shell-header {
		position: absolute; top: 0; left: 0; right: 0;
		width: 100%; min-width: 0; box-sizing: border-box;
		z-index: 10; height: var(--header-height);
		--header-inline-end: 12px;
		padding: 0 var(--header-inline-end) 0 max(12px, env(titlebar-area-x, 12px));
		display: flex; align-items: center; gap: 8px; flex-shrink: 0;
		box-shadow: var(--glass-rim);
		-webkit-app-region: drag; app-region: drag;
	}
	/* The header band reaches --notice-gap below the active notice (--status-notices-height), once the view has made room
	   for it (--status-reading-height): before that it would hide controls. Its fade is half the header height, or --notice-gap below
	   a notice. Over a pane beside the chat or list (.notice-beside::after) it keeps the header's own height. */
	.shell-header.notice-beside::after, .shell-header::before {
		content: ''; position: absolute; inset: 0; z-index: -1; pointer-events: none;
		--band-notice: min(var(--status-notices-height, 0px), var(--status-reading-height, 0px));
		bottom: calc(-1 * var(--band-notice));
		--band-fade: max(var(--notice-gap), var(--header-height) / 2 - var(--band-notice));
		background-image: linear-gradient(
			180deg,
			var(--header-gradient-top) 0%,
			var(--glass-thin) calc(var(--header-height) / 2),
			var(--glass-thin) calc(100% - var(--band-fade)),
			color-mix(in srgb, var(--glass-thin) 50%, transparent) calc(100% - 0.4 * var(--band-fade)),
			transparent 100%
		);
		backdrop-filter: var(--glass-blur);
		-webkit-backdrop-filter: var(--glass-blur);
		/* The header's mask is 0.95; from --band-step down it is --band-below (the same 0.95 with no notice). */
		--mask-solid: rgba(0,0,0,1); --mask-header: rgba(0,0,0,0.95); --mask-half: rgba(0,0,0,0.5);
		--band-step: calc(100% - var(--band-fade)); --band-below: var(--mask-header);
		--band-mask: linear-gradient(180deg, var(--mask-solid) 0%, var(--mask-header) calc(var(--header-height) / 2), var(--mask-header) var(--band-step), var(--band-below) calc(var(--band-step) + var(--band-ramp, 0px)), var(--band-below) calc(100% - var(--band-fade)), var(--mask-half) calc(100% - 0.4 * var(--band-fade)), transparent 100%);
		-webkit-mask-image: var(--band-mask); mask-image: var(--band-mask);
	}
	.shell-header.notice-beside::before { right: var(--artifact-header-inset); }
	.shell-header.notice-beside::after { left: calc(100% - var(--artifact-header-inset)); --band-notice: 0px; }
	/* The band ramps to opaque across the top gap, hiding content beside the notice, and starts higher while it grows. */
	@media (min-width: 769px) {
		.shell-header.with-notices::before { --band-step: min(var(--header-height), 100% - var(--band-fade)); --band-below: var(--mask-solid); --band-ramp: var(--notice-gap); }
	}
	:global(html[data-shell="tauri"]) .shell-header.shell-inset { padding-left: 99px; }
	.shell-header :global(button) { -webkit-app-region: no-drag; app-region: no-drag; }

	.chat-header { display: flex; align-items: center; flex: 1; min-width: 0; }
	/* The canvas keeps its own segment: the title stays in the rest, the canvas tabs stop before the right controls. */
	.chat-header.with-canvas .h-leading {
		flex: 0 1 calc(100% - var(--artifact-header-inset));
		max-width: calc(100% - var(--artifact-header-inset));
	}
	/* A view's own control in the tool group keeps the design system's 14px from its neighbours (the zone's gap is 4px). */
	.h-aside { display: inline-flex; margin-inline: calc(var(--space-2) + var(--space-px-2)); }
	.h-zone { display: flex; align-items: center; gap: var(--space-1); flex-shrink: 0; }
	.h-leading { display: flex; align-items: center; min-width: 0; flex: 1; gap: 8px; }
	/* An overlaid drawer covers the inline end; PaneShell publishes how much, so the controls keep clear of it. */
	.h-right { margin-left: auto; padding-inline-end: var(--pane-overlay-inset, 0px); }

	.h-icon {
		display: flex; align-items: center; justify-content: center;
		width: 36px; height: 36px; border-radius: var(--radius-sm);
		background: none; border: none; cursor: pointer; color: var(--text-secondary);
		transition: background var(--dur-tight), color var(--dur-tight);
	}
	@media (hover: hover) {
		.h-icon:hover { background: var(--bg-hover); color: var(--text-primary); }
		.h-back:hover { background: var(--bg-hover); color: var(--text-primary); }
	}
	.h-icon.active { background: var(--accent-wash); color: var(--accent-text); }
	/* The thread row's needs-you dot (ThreadPlanStateMark), carried while a phone's menu is hidden. */
	.h-menu { position: relative; }
	.needs-you-dot {
		position: absolute; top: var(--space-2); right: var(--space-2);
		width: var(--space-2); height: var(--space-2); border-radius: var(--radius-circle);
		background: var(--amber);
	}
	.h-icon:active { scale: 0.94; }
	/* A phone's Back is the 44px chevron alone in a document (its label is hidden at phone width). */
	.h-back-phone { justify-content: center; min-width: var(--touch-target); min-height: var(--touch-target); padding: 0; }


	.h-back {
		position: relative; display: flex; align-items: center; gap: 3px; flex-shrink: 0;
		max-width: 180px;
		padding: 6px 10px 6px 6px; border-radius: var(--radius-sm);
		background: none; border: none; cursor: pointer; color: var(--text-secondary);
		font-size: var(--text-subhead); font-weight: var(--fw-medium);
		transition: background var(--dur-tight), color var(--dur-tight);
	}
	.h-back svg { flex-shrink: 0; }
	.h-back-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

	.h-title {
		flex: 1; min-width: 0;
		display: inline-flex; align-items: center; gap: 5px;
		font-size: var(--text-body); font-weight: var(--fw-semibold);
		letter-spacing: var(--ls-title); color: var(--text-primary);
		white-space: nowrap; overflow: hidden;
	}
	/* A long scoped title yields to the fixed header controls instead of pushing them away. */
	.h-scope { min-width: 0; max-width: 24rem; overflow: hidden; text-overflow: ellipsis; }
	/* The Local only badge: a status mark, not a pill (DESIGN-SYSTEM §0.1, §0.2): no fill or border at rest, teal icon, secondary label. */
	.h-local-only { display: inline-flex; flex: 0 0 auto; align-items: center; gap: var(--space-1); padding: var(--space-1) var(--chip-inline-padding); border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-secondary); font: inherit; font-size: var(--text-footnote); font-weight: var(--fw-medium); cursor: pointer; animation: hLocalOnlyIn var(--dur-tight) var(--ease-snap); transition: background var(--dur-tight), color var(--dur-tight), opacity var(--dur-tight), transform var(--dur-tight); }
	.h-local-only:hover { background: var(--bg-hover); color: var(--text-primary); }
	.h-local-only:active { transform: scale(.96); }
	.h-local-only svg { flex: 0 0 auto; color: var(--teal); }
	@keyframes hLocalOnlyIn { from { opacity: 0; transform: scale(.96); } to { opacity: 1; transform: scale(1); } }
	@media (prefers-reduced-motion: reduce) { .h-local-only { animation: none; } }
	.h-cond-glyph { color: var(--accent-text); flex-shrink: 0; }
	.h-cond-tag { color: var(--text-tertiary); font-weight: var(--fw-medium); flex-shrink: 0; }
	.h-cond-tag::before { content: '· '; }

	.h-act {
		padding: 5px 11px; border-radius: var(--radius-sm);
		background: none; border: none; cursor: pointer; color: var(--text-secondary);
		font-size: var(--text-footnote); font-weight: var(--fw-medium);
		white-space: nowrap; transition: background var(--dur-tight), color var(--dur-tight);
	}
	.h-act:hover:not(:disabled) { background: var(--bg-hover); color: var(--text-primary); }
	.h-act:disabled { color: var(--text-tertiary); cursor: default; }
	.h-act.active { background: var(--accent-subtle, color-mix(in srgb, var(--accent) 14%, transparent)); color: var(--accent-text); }
	.links .h-back, .links .h-act:not(:disabled) { color: var(--accent-text); }

	.h-overflow { display: none; align-items: center; justify-content: center; width: 34px; height: 32px; border-radius: var(--radius-sm); background: none; border: none; cursor: pointer; color: var(--text-secondary); transition: background var(--dur-tight), color var(--dur-tight); }
	.h-overflow:hover, .h-overflow.open { background: var(--bg-hover); color: var(--text-primary); }
	.h-overflow-backdrop { position: fixed; inset: 0; z-index: 59; background: transparent; border: none; }
	.h-overflow-sheet {
		position: absolute; top: calc(var(--header-bottom) - 4px); right: 10px; z-index: 60;
		min-width: 168px; padding: 6px; display: flex; flex-direction: column; gap: 1px;
		background: var(--glass-regular-thick, var(--bg-secondary));
		backdrop-filter: var(--glass-blur); -webkit-backdrop-filter: var(--glass-blur);
		border: 1px solid var(--border-subtle); border-radius: var(--radius);
		box-shadow: var(--glass-rim), var(--shadow-chip, 0 8px 32px rgba(0,0,0,0.4));
		animation: hSheetIn var(--dur-tight) ease-out;
	}
	@keyframes hSheetIn { from { opacity: 0; transform: translateY(-6px); } to { opacity: 1; transform: translateY(0); } }
	.h-ov-item { text-align: left; padding: 9px 11px; border-radius: var(--radius-xs); background: none; border: none; cursor: pointer; color: var(--text-secondary); font-size: var(--text-subhead); font-weight: var(--fw-medium); transition: background var(--dur-tight), color var(--dur-tight); }
	.h-ov-item:hover { background: var(--bg-hover); color: var(--text-primary); }
	.h-ov-item.active { color: var(--accent-text); }

	@media (max-width: 1100px) { .h-act.wide-only { display: none; } }

	@media (max-width: 768px) {
		.shell-header {
			transform: translateY(var(--empty-parallax-offset, 0));
			height: var(--header-bottom);
			padding-top: max(8px, calc(var(--safe-top) - 28px));
			padding-left: max(10px, env(safe-area-inset-left, 0px));
			padding-right: max(10px, env(safe-area-inset-right, 0px));
			box-shadow: none;
			display: grid; grid-template-columns: auto 1fr auto; gap: var(--space-1);
		}
		/* The desktop split wrapper collapses back to the existing three mobile header cells. */
		.chat-header, .chat-header.with-canvas {
			grid-column: 1 / -1;
			width: 100%; max-width: none; min-width: 0; flex: 1;
			display: grid; grid-template-columns: auto minmax(0, 1fr) auto; gap: var(--space-1);
		}
		.h-leading { display: contents; }
		/* An even frosted bar: full blur and one flat tint over the whole header box, ending at its
		   bottom edge. No gradient and no mask: WebKit masks the blurred backdrop too, so a fading
		   mask shows the unblurred transcript through the lower header and ends in a hard line. */
		.shell-header::before {
			background-image: none;
			background-color: color-mix(in srgb, var(--header-top-base) 72%, transparent);
			-webkit-mask-image: none;
			mask-image: none;
		}
		.h-left { justify-self: start; }
		.h-right { justify-self: end; margin-left: 0; }
		/* inline-flex is content-sized; override so the 1fr cell bounds the title and
		   the existing overflow:hidden + text-overflow:ellipsis on .h-scope fires. */
		.h-title { justify-self: center; text-align: center; width: 100%; min-width: 0; }
		.shell-header.phone-document { padding-left: max(var(--space-1), env(safe-area-inset-left, 0px)); padding-right: max(var(--space-1), env(safe-area-inset-right, 0px)); }
		.phone-document .h-title { gap: var(--space-1); }
		/* At 393 the badge is its icon alone in a 44px hit area; the label stays for screen readers. */
		.h-local-only { width: var(--touch-target); height: var(--touch-target); padding: 0; justify-content: center; }
		.h-local-only:hover { background: transparent; color: var(--text-secondary); }
		.h-local-only span { position: absolute; width: 0; height: 0; padding: 0; overflow: hidden; white-space: nowrap; }
		.h-icon { width: var(--touch-target); height: var(--touch-target); }
		.h-back-label { display: none; }
		.links .h-back-label { display: inline; }
		.h-act.overflowable { display: none; }
		.h-overflow { display: flex; }
	}
	/* With reduced transparency --glass-blur is none (app.css), so the phone bar is solid. */
	@media (max-width: 768px) and (prefers-reduced-transparency: reduce) {
		.shell-header::before { background-color: var(--header-top-base); }
	}
</style>
