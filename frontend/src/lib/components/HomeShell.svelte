<script lang="ts">
	import { fade } from 'svelte/transition';
	import { cubicOut } from 'svelte/easing';
	import { activeThread, activeThreadId } from '$lib/stores/threads';
	import { uiScope } from '$lib/stores/uiScope';
	import { updateScreenVisible } from '$lib/update/screenStore';
	import { isMainDrawerWidth, isMobile } from '$lib/stores/viewport';

	import { paneOpen } from '$lib/stores/paneOpen';
	import { paneDragging } from '$lib/stores/paneOpen';
	import { threadSettingsOpen } from '$lib/stores/threadSettings';
	import { settingsNavigation } from '$lib/stores/settingsNavigation';
	import { createMainDrawerController } from '$lib/mainDrawerController';
	import { closesPhoneNav, phoneNavOver } from '$lib/stores/phoneNav.svelte';
	import { get } from 'svelte/store';
	import {
		threadWorkspaces, shownWorkspace,
	} from '$lib/stores/artifactWorkspace';
	import { endActivityVisit } from '$lib/activityVisit';
	import { docPickerTarget } from '$lib/stores/docPickerTarget';
	import { toasts } from '$lib/stores/toast';
	import { toastAnchorSurface } from '$lib/stores/toastAnchor';
	import { shellCanvas } from '$lib/stores/artifactCanvas';
	import { preserveNoticeScroll } from '$lib/actions/preserveNoticeScroll';
	import { statusNoticeLayout } from '$lib/stores/statusNotices';

	import Sidebar from './Sidebar.svelte';
	import Header from './Header.svelte';
	import StatusNotices from './StatusNotices.svelte';
	import ThreadSettingsView from './ThreadSettingsView.svelte';
	import ChatPanel from './ChatPanel.svelte';
	import ChatArtifactSplit from './ChatArtifactSplit.svelte';
	import { createHeaderInset } from '$lib/headerInset.svelte';
	import SettingsView from './SettingsView.svelte';
	import MeasurementPage from './MeasurementPage.svelte';
	import DocumentsView from './DocumentsView.svelte';
	import ActivityView from './activity/ActivityView.svelte';
	import Pane from './Pane.svelte';
	// Document comments render beside their anchored text in DocViewer.
	import DocDetailPane from './DocDetailPane.svelte';

	import type { PaneConfig, View } from '$lib/homePaneConfig';
	import type { ProjectPick } from '$lib/stores/projects';


	let {
		activeView,
		sidebarOpen = $bindable(false),
		chatPanelRef = $bindable<ChatPanel | undefined>(undefined),
		conductorThreadId,
		conductorKnownAbsent = false,
		systemStatus,
		isDraggingOver,
		paneConfig,
		onNewChat,
		onActivity,
		onConductor,
		onDocuments,
		onAttachProject,
		onSelectThread,
		onDeleteThread,
		onArchiveThread,
		onOpenSettings,
		onToggleSidebar,
		onTogglePane,
		onOpenLightbox,
		onAutoCreateThread,
		onPickProject,
		onPickProjectAndClosePane,
		onCloseSettings,
		onMeasurement,
		onCloseMeasurement,
		onGoWorkspace,
	}: {
		activeView: View;
		sidebarOpen: boolean;
		chatPanelRef?: ChatPanel;
		conductorThreadId: string | null;
		conductorKnownAbsent?: boolean;
		systemStatus: { memory?: any; cpu?: any; llama_server?: any };
		isDraggingOver: boolean;
		paneConfig: PaneConfig | null;
		onNewChat: () => void;
		onActivity: () => void;
		onConductor: () => boolean | void | Promise<boolean | void>;
		onDocuments: (lens?: 'all' | 'skills', documentId?: string) => void;
		onAttachProject: (threadId: string, projectId: string | null, projectName?: string | null) => void;
		onSelectThread: (id: string) => void | Promise<void>;
		onDeleteThread: (id: string) => void;
		onArchiveThread: (id: string) => void;
		onOpenSettings: () => void;
		onToggleSidebar: () => void;
		onTogglePane: () => void;
		onOpenLightbox: (url: string) => void;
		onAutoCreateThread: () => Promise<void>;
		onPickProject: (project: ProjectPick) => void;
		onPickProjectAndClosePane: (project: ProjectPick) => void;
		onCloseSettings: () => void;
		/** PL-1/PL-2: the rail, header and Activity doorways open this surface. */
		onMeasurement: () => void;
		/** Close returns to the doorway that opened it, else to Activity. */
		onCloseMeasurement: () => void;
		onGoWorkspace: () => void;
	} = $props();


	const easeOutQuint = cubicOut;
	let mainEl = $state<HTMLElement | undefined>(undefined);
	const headerInset = createHeaderInset();
	const artifactHeaderInset = $derived(headerInset.width);
	let headerRightControlsInset = $state(0);
	let sidebarDragging = $state(false);
	const mainDrawer = createMainDrawerController({
		getMainEl: () => mainEl,
		getSidebarOpen: () => sidebarOpen,
		setSidebarOpen: (open) => { sidebarOpen = open; },
		getPaneOpen: () => get(paneOpen) && viewHasPane,
		setPaneOpen: (open) => paneOpen.set(open),
		setPaneDragging: (dragging) => paneDragging.set(dragging),
		setSidebarDragging: (dragging) => { sidebarDragging = dragging; },
	});
	// On a phone the navigation slides in over the app: a drawer it comes over is covered until it goes (AdaptiveDrawer).
	$effect(() => {
		phoneNavOver.set($isMobile && (sidebarOpen || sidebarDragging));
		return () => phoneNavOver.set(false);
	});
	$effect(() => closesPhoneNav(() => { sidebarOpen = false; }));
	// Before the next view draws, so a chat never shows a tab that Activity opened and is about to close.
	$effect.pre(() => { if (activeView !== 'activity') endActivityVisit(); });
	const workspace = $derived(shownWorkspace($threadWorkspaces, $activeThreadId));
	// Only a composed chat surface with a visible leaf may protect split minima.
	const protectArtifactSplit = $derived(activeView === 'chat' && workspace.tabs.length > 0 && workspace.visible);
	// The configured pane stays visible while document comments open in-canvas.
	const paneView = $derived(activeView === 'documents' ? 'detail' : 'config');
	// Views without a pane (project Activity, Measurement, Settings) hide the toggle.
	const viewHasPane = $derived(paneView === 'detail' || paneConfig != null);
	const paneVisible = $derived($paneOpen && viewHasPane);
	const readingView = $derived.by(() => {
		if ($threadSettingsOpen) return `thread-settings:${$activeThreadId}`;
		if (activeView === 'chat') return `chat:${$activeThreadId}`;
		if (activeView === 'settings') {
			const { section, project, drill } = $settingsNavigation;
			return $isMobile && !drill ? 'settings:list' : `settings:${section}:${project ?? ''}`;
		}
		return activeView;
	});
	const drawerCoversMain = $derived($isMainDrawerWidth && (sidebarOpen || paneVisible));
	// On phones an open rail covers the Settings content; the System Updates row is then not visible.
	const settingsSurfaceVisible = $derived(!$isMobile || !sidebarOpen);

	function browseDocuments() {
		paneOpen.set(false);
		onDocuments('all');
	}

	function browseDocumentsForThread(threadId: string) {
		docPickerTarget.set({ threadId });
		browseDocuments();
	}

	$effect(() => {
		const el = mainEl;
		if (!el) return;
		return mainDrawer.attachTouchMove(el);
	});

	// A drawer state change always drops any leftover drag transform.
	$effect(() => {
		void sidebarOpen;
		void $paneOpen;
		mainDrawer.reset();
	});

	function openDocumentsForContextAttach() {
		onDocuments('all');
	}

	function openDocumentsForSkills() {
		onDocuments('skills');
	}

	function openDocumentsFromThreadSettings() {
		threadSettingsOpen.set(false);
		openDocumentsForContextAttach();
	}

	function openSkillDocumentsFromThreadSettings() {
		threadSettingsOpen.set(false);
		openDocumentsForSkills();
	}

	function attachmentInputForDrop(target: EventTarget | null, app: HTMLElement): HTMLInputElement | null {
		const subagentSurface = target instanceof Element
			? target.closest('[data-drop-composer-surface]')
			: null;
		return subagentSurface?.querySelector<HTMLInputElement>('[data-composer-attachment-input]')
			?? app.querySelector<HTMLInputElement>('[data-drop-default-surface] [data-composer-attachment-input]')
			?? null;
	}
</script>

<!-- svelte-ignore a11y_click_events_have_key_events -->
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div
	class="app"
	in:fade={{ duration: 460, delay: 200, easing: easeOutQuint }}
	ondragover={(e) => { e.preventDefault(); isDraggingOver = true; }}
	ondragleave={(e) => {
		if (!(e.currentTarget as HTMLElement).contains(e.relatedTarget as Node)) isDraggingOver = false;
	}}
	ondrop={(e) => {
		e.preventDefault();
		isDraggingOver = false;
		const files = e.dataTransfer?.files;
		const input = attachmentInputForDrop(e.target, e.currentTarget as HTMLElement);
		if (files && files.length > 0) {
			if (!input) {
				toasts.show('Open a chat to add files', 'info');
				return;
			}
			input.files = files;
			input.dispatchEvent(new Event('change', { bubbles: true }));
		}
	}}
>
	<div class="app-content" inert={$updateScreenVisible} style:--status-notices-height="{$statusNoticeLayout.height}px" use:preserveNoticeScroll={{ height: $statusNoticeLayout.readingHeight, holdOnShrink: $statusNoticeLayout.holdOnShrink, atOnce: $statusNoticeLayout.atOnce, view: readingView }}>
	<Sidebar
		bind:open={sidebarOpen}
		onNewChat={onNewChat}
		onActivity={onActivity}
			onConductor={onConductor}
		{conductorThreadId}
		{conductorKnownAbsent}
		onAttachProject={onAttachProject}
		onSelectThread={onSelectThread}
		onDeleteThread={onDeleteThread}
		onArchiveThread={onArchiveThread}
		onOpenSettings={onOpenSettings}
		onMeasurement={onMeasurement}
		{activeView}
		{onGoWorkspace}
	/>

	<main
		class="main"
		class:open={sidebarOpen}
		class:pane-open={paneVisible}
		style:--artifact-header-inset={artifactHeaderInset === null ? undefined : `${artifactHeaderInset}px`}
		style:--header-right-controls-inset={artifactHeaderInset === null ? undefined : `${headerRightControlsInset}px`}
		bind:this={mainEl}
		use:toastAnchorSurface={$shellCanvas}
		ontransitionstart={mainDrawer.onTransitionStart}
		ontransitionend={mainDrawer.onTransitionEnd}
		ontouchstart={mainDrawer.onTouchStart}
		ontouchend={mainDrawer.onTouchEnd}
		ontouchcancel={mainDrawer.onTouchEnd}
	>
		<Header onToggleSidebar={onToggleSidebar} onTogglePane={onTogglePane} onRightControlsWidth={(width) => { headerRightControlsInset = width; }} {onMeasurement} {activeView} {conductorThreadId} hasPane={viewHasPane} {artifactHeaderInset} />
		<StatusNotices actionsCovered={drawerCoversMain} />
		{#if $threadSettingsOpen && ($activeThread || (conductorThreadId != null && $activeThreadId === conductorThreadId))}
			<ThreadSettingsView
				conductor={conductorThreadId != null && $activeThreadId === conductorThreadId}
				onBrowseContextFiles={openDocumentsFromThreadSettings}
				onBrowseSkills={openSkillDocumentsFromThreadSettings}
			/>
		{:else if activeView === 'activity'}
			<ActivityView projectId={$uiScope?.id ?? null} {onSelectThread} {onOpenLightbox} onHeaderInset={headerInset.publish} />
		{:else if activeView === 'chat'}
			<ChatArtifactSplit
				bind:chatPanelRef
				threadId={$activeThreadId}
				{isDraggingOver}
				onOpenLightbox={onOpenLightbox}
				onAutoCreateThread={onAutoCreateThread}
				onArtifactHeaderInset={headerInset.publish}
			/>
		{:else if activeView === 'settings'}
			<SettingsView
				onClose={onCloseSettings}
				updateSurfaceVisible={settingsSurfaceVisible}
				{systemStatus}
				onBrowseContextFiles={openDocumentsForContextAttach}
				onBrowseSkills={openDocumentsForSkills}
			/>
		{:else if activeView === 'measurement'}
			<div class="measurement-scroller" data-notice-scroll><MeasurementPage onClose={onCloseMeasurement} /></div>
		{:else if activeView === 'documents'}
			<div class="docs-scroller" data-notice-scroll><DocumentsView /></div>
		{/if}
		<button
			class="main-close-tap"
			class:open={drawerCoversMain}
			onclick={() => { sidebarOpen = false; paneOpen.set(false); }}
			aria-label="Close drawer"
			aria-hidden={!drawerCoversMain}
			tabindex={drawerCoversMain ? 0 : -1}
		></button>
	</main>

	{#if paneView === 'detail'}
		<DocDetailPane />
	{:else if paneConfig}
		<Pane
			label={paneConfig.label}
			sections={paneConfig.sections}
			{protectArtifactSplit}
			onPickProject={onPickProjectAndClosePane}
			onBrowseDocuments={browseDocumentsForThread}
			onBrowseProjectDocuments={browseDocuments}
		/>
	{/if}
	</div>
</div>

<style>
	.app { position: fixed; inset: 0; display: flex; overflow: hidden; background: transparent; }
	.app-content { flex: 1; display: flex; min-width: 0; transition-property: --status-notices-height; transition-duration: var(--dur-tight); transition-timing-function: var(--ease-entrance); }
	.app-content :global([data-notice-shifting]) { overflow-anchor: none; }
	/* A pane beside the chat or list: the notice isn't over it, so it takes no room. */
	.app-content :global([data-notice-clear]) { --status-notices-height: 0px; --status-reading-height: 0px; }
	/* Short views need enough scroll room to absorb an arriving notice's inset. */
	.app-content :global([data-notice-room]) { position: relative; }
	.app-content :global([data-notice-room])::after {
		content: ''; position: absolute; top: 0; left: 0; width: 1px;
		height: calc(100% + var(--status-reading-height)); visibility: hidden; pointer-events: none;
	}
	@media (prefers-reduced-motion: reduce) {
		.app-content { transition: none; }
		/* app.css gives everything a 0.01ms transition here; the inset and the offsets must land in one layout. */
		:global(.app-content[data-notice-shifting] *), :global(.app-content[data-notice-shifting] *::before), :global(.app-content[data-notice-shifting] *::after) { transition-property: none !important; }
		/* These follow the notice's live height. A frame late, the header band covers text that has already moved up. */
		.app-content :global(.shell-header::before), .app-content :global(:is(.fold-toggle, .wait-capsule, .first-load-error, .rail)) { transition-property: none; }
	}
	@media (max-width: 1024px) {
		.main { transition: transform var(--dur-spring) var(--ease-entrance); }
		.main.pane-open { transform: translateX(calc(-1 * min(420px, 92vw))); }
	}
	.main {
		flex: 1; display: flex; flex-direction: column; min-width: 0;
		position: relative;
		background: var(--bg-primary);
		z-index: 10;
	}
	.main-close-tap {
		display: none; position: absolute; inset: var(--header-bottom) 0 0; z-index: 11;
		background: transparent; border: none; cursor: default;
		opacity: 0; pointer-events: none;
		-webkit-tap-highlight-color: transparent;
	}
	.main-close-tap.open { display: block; pointer-events: auto; }
	.docs-scroller {
		flex: 1; min-height: 0; overflow-y: auto;
		padding: calc(var(--header-bottom) + var(--status-reading-height, 0px) + 8px) 20px 0;
	}
	/* The translucent header overlays scrollers; start Measurement below it so content cannot blur through. */
	.measurement-scroller {
		flex: 1; min-height: 0; overflow-y: auto;
		margin-top: calc(var(--header-bottom) + var(--status-reading-height, 0px)); padding: 20px 20px 32px;
	}
	@media (max-width: 768px) {
		.measurement-scroller { padding: 14px 14px 24px; }
	}
	:global(.spin) { animation: spin 1s linear infinite; }
	@keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }
	@media (max-width: 768px) {
		.app { bottom: auto; height: 100vh; }
		@media (display-mode: standalone) { .app { height: 100dvh; } }
		.main {
			transform: translateX(0);
			/* Square corners at rest. When the drawer closes, the corners stay round until the
			   slide back ends (a 0s radius change delayed by the slide), then square off. */
			transition:
				transform var(--dur-spring) var(--ease-entrance),
				border-radius 0s var(--dur-spring);
			will-change: transform;
			overflow: hidden;
			box-shadow:
				-12px 0 36px rgba(0, 0, 0, 0.28),
				-1px 0 0 rgba(255, 255, 255, 0.05);
		}
		/* The rounded left edge belongs to the card that slides aside over the drawer, so it shows
		   only while the drawer is open or being dragged open. At rest the web view's top-left is
		   inside the visible screen in an installed app that starts below the status bar, so an
		   always-on radius showed the drawer behind it as a grey wedge there. */
		.main.open,
		.main:global([data-drawer-drag='sidebar']) {
			border-top-left-radius: 32px;
			border-bottom-left-radius: 32px;
			transition: transform var(--dur-spring) var(--ease-entrance);
		}
		.main.open { transform: translateX(min(320px, 85vw)); }
	}
</style>
