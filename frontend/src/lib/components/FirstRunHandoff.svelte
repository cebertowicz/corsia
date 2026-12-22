<script lang="ts">
	import { onDestroy, untrack } from 'svelte';
	import type { View } from '$lib/homePaneConfig';
	import { threads } from '$lib/stores/threads';
	import { type FirstRunSelectionOwner } from '$lib/homeThreadSelection';
	import type { ThreadOpenSource } from '$lib/openTimingRuntime';
	import type { UiScope } from '$lib/stores/uiScope';
	import type { CoordinationLookup } from '$lib/utils/conductor';
	import { createFirstRunHandoff } from '$lib/firstRunHandoff';

	let {
		authenticated, token, scope, selectionIntent, setupFinishedHandoff, setupFinishedIntent, chatPanelReady, hasUnsentDraft, activeThread, activeView, selectThread,
		conductorLookup = $bindable<CoordinationLookup>({ kind: 'unknown' }),
	}: {
		authenticated: boolean;
		token: string | null;
		scope: UiScope | null;
		selectionIntent: number;
		setupFinishedHandoff: number;
		setupFinishedIntent: number | null;
		chatPanelReady: boolean;
		hasUnsentDraft: () => boolean;
		activeThread: string | null;
		activeView: View;
		selectThread: (id: string, source?: ThreadOpenSource, firstRunOwner?: FirstRunSelectionOwner) => Promise<void>;
		conductorLookup?: CoordinationLookup;
	} = $props();

	const handoff = createFirstRunHandoff();
	let mounted = true;
	onDestroy(() => { mounted = false; });
	let lastLookupKey: string | null = null;
	// The live lookup's own lifetime: a retry captured here stops when this lookup's
	// context ends (cleanup, sign-out, scope change), not when a later one starts.
	let lookupRun: { active: boolean } | null = null;
	// Text typed with no chat open is the person's own start on a new chat: a landing would carry it into CORSIA's.
	// Read untracked, so a key press never re-runs the setup-time landing.
	const current = () => ({
		authenticated, token, scope, selectionIntent, activeThread,
		composingNewChat: activeThread === null && untrack(hasUnsentDraft),
	});
	async function open(id: string, owner: () => boolean) {
		if (!mounted || activeView === 'measurement') return false;
		await selectThread(id, 'other', () => mounted && owner());
		return mounted && chatPanelReady;
	}

	$effect(() => {
		const [lookupToken, lookupScope, lookupAuthenticated] = [token, scope, authenticated];
		const lookupKey = lookupAuthenticated ? `${lookupToken}\u0000${lookupScope?.id ?? ''}` : '';
		if (lookupKey === lastLookupKey) return;
		lastLookupKey = lookupKey;
		conductorLookup = { kind: 'unknown' };
		const run = { active: lookupAuthenticated };
		lookupRun = run;
		if (!lookupAuthenticated) return;
		untrack(() => handoff.startLookup({
			token: lookupToken, scope: lookupScope, selectionIntent, isActive: () => run.active, current,
			onLookup: (lookup) => { conductorLookup = lookup; }, open,
		}));
		return () => { run.active = false; };
	});

	// Every thread-list update offers a failed landing its one retry.
	$effect(() => {
		const listed = $threads;
		void listed;
		untrack(() => {
			const run = lookupRun;
			handoff.retryAfterListUpdate({
				isActive: () => mounted && run !== null && run.active,
				current,
				onLookup: (lookup) => { conductorLookup = lookup; }, open,
			});
		});
	});

	$effect(() => {
		if (!setupFinishedHandoff) return;
		if (setupFinishedIntent === null) return;
		handoff.setupFinished(setupFinishedIntent);
		return handoff.landAfterSetup({ panelReady: chatPanelReady, activeThread, current, open });
	});
</script>
