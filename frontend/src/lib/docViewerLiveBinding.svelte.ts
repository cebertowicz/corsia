import type { LiveDocumentSession } from '$lib/stores/liveDocumentSession';

export function reopenOnReconnect(connected: () => boolean, refused: () => boolean, reopen: () => void): void {
	let wasConnected = false;
	$effect(() => {
		const nowConnected = connected();
		const shouldReopen = nowConnected && !wasConnected && refused();
		wasConnected = nowConnected;
		if (shouldReopen) reopen();
	});
}

/** A document opened awaiting its first save reloads once its draft has saved. */
export function reloadAfterLegacySave(awaiting: () => boolean, saved: () => boolean, done: () => void, reload: () => void): void {
	$effect(() => {
		if (!awaiting() || !saved()) return;
		done();
		reload();
	});
}

/** The viewer shows its session's state, and the session counts as looked at while it is shown. */
export function bindViewerSession(session: () => LiveDocumentSession | undefined, apply: (state: LiveDocumentSession | null) => void): void {
	lookAtWhileShown(session);
	$effect(() => {
		const current = session();
		if (!current) { apply(null); return; }
		return current.subscribe(apply);
	});
}

/** The shown document is looked at while the page is visible; leaving it, or hiding the page, ends that. */
export function lookAtWhileShown(session: () => LiveDocumentSession | undefined): void {
	let pageShown = $state(typeof document === 'undefined' || document.visibilityState !== 'hidden');
	$effect(() => {
		const changed = () => { pageShown = document.visibilityState !== 'hidden'; };
		document.addEventListener('visibilitychange', changed);
		return () => document.removeEventListener('visibilitychange', changed);
	});
	$effect(() => {
		const current = session();
		if (!current || !pageShown) return;
		current.focus(true);
		return () => current.focus(false);
	});
}
