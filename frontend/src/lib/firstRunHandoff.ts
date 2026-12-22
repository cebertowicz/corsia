import type { UiScope } from '$lib/stores/uiScope';
import { fetchScopeTarget, landOnFirstRun, type CoordinationLookup } from '$lib/utils/conductor';

type CurrentFirstRunState = {
	authenticated: boolean;
	token: string | null;
	scope: UiScope | null;
	selectionIntent: number;
	activeThread: string | null;
	composingNewChat: boolean;
};

type FirstRunOpen = (id: string, ownsSelection: () => boolean) => Promise<boolean>;

type FailedFirstRun = { token: string | null; scope: UiScope | null; selectionIntent: number };

/** Holds an incomplete setup-time landing until ChatPanel exists after setup. */
export function createFirstRunHandoff() {
	let latestLookup: { lookup: CoordinationLookup; scope: UiScope | null } | null = null;
	let setupFinishedIntent: number | null = null;
	// The last landing failed: its lookup was `unknown`, or its opener rejected. The
	// next thread-list update takes this mark and retries once, if the person's own
	// selection has not moved since the failed attempt began.
	let failedFirstRun: FailedFirstRun | null = null;

	function ownsSelection(
		isActive: () => boolean,
		firstRunIntent: number,
		initialToken: string | null,
		initialScope: UiScope | null,
		current: () => CurrentFirstRunState,
	) {
		return () => {
			const state = current();
			return isActive() && state.authenticated && state.token === initialToken && state.scope === initialScope
				&& state.selectionIntent === firstRunIntent && !state.composingNewChat;
		};
	}

	function startLookup({
		token, scope, selectionIntent, isActive, current, onLookup, open,
	}: {
		token: string | null;
		scope: UiScope | null;
		selectionIntent: number;
		isActive: () => boolean;
		current: () => CurrentFirstRunState;
		onLookup: (lookup: CoordinationLookup) => void;
		open: FirstRunOpen;
	}) {
		// A fresh lookup supersedes any earlier failure.
		failedFirstRun = null;
		void fetchScopeTarget(scope).then((lookup) => {
			if (!isActive()) return;
			if (lookup.kind === 'unknown') failedFirstRun = { token, scope, selectionIntent };
			onLookup(lookup);
			latestLookup = { lookup, scope };
			void landOnFirstRun(lookup, scope, (id) =>
				open(id, ownsSelection(isActive, selectionIntent, token, scope, current)).catch((error: unknown) => {
					failedFirstRun = { token, scope, selectionIntent };
					throw error;
				}));
		});
	}

	return {
		startLookup,
		// One retry per failed landing, offered by any thread-list update (a reload or a
		// changed row: either shows the server is answering). A workspace landing only:
		// it retries when signed in, on the same token and scope, with no thread active,
		// nothing typed, and the same selection intent the failure began with, so any
		// deliberate choice since then wins and retires the failure.
		retryAfterListUpdate({
			isActive, current, onLookup, open,
		}: {
			isActive: () => boolean;
			current: () => CurrentFirstRunState;
			onLookup: (lookup: CoordinationLookup) => void;
			open: FirstRunOpen;
		}) {
			const failed = failedFirstRun;
			if (!failed) return;
			const state = current();
			failedFirstRun = null;
			if (!state.authenticated || failed.scope !== null || state.scope !== failed.scope
				|| state.token !== failed.token || state.activeThread !== null
				|| state.selectionIntent !== failed.selectionIntent || state.composingNewChat) return;
			startLookup({
				token: state.token, scope: state.scope, selectionIntent: state.selectionIntent,
				isActive, current, onLookup, open,
			});
		},
		setupFinished(selectionIntent: number) {
			setupFinishedIntent = selectionIntent;
		},
		landAfterSetup({
			panelReady, activeThread, current, open,
		}: {
			panelReady: boolean;
			activeThread: string | null;
			current: () => CurrentFirstRunState;
			open: FirstRunOpen;
		}) {
			const state = current();
			const cached = latestLookup;
			if (!panelReady || activeThread || setupFinishedIntent !== state.selectionIntent || !state.authenticated
				|| !cached || cached.scope !== state.scope || cached.lookup.kind !== 'target' || !cached.lookup.firstRunPending) return;
			let active = true;
			let openingId: string | undefined;
			void landOnFirstRun(cached.lookup, cached.scope, (id) => {
				openingId = id;
				return open(id, ownsSelection(() => active, state.selectionIntent, state.token, state.scope, current)).catch((error: unknown) => {
					failedFirstRun = { token: state.token, scope: state.scope, selectionIntent: state.selectionIntent };
					throw error;
				});
			});
			return () => {
				// A reactive active-thread update can be this landing's own selection.
				if (openingId === undefined || current().activeThread !== openingId) active = false;
			};
		},
	};
}
