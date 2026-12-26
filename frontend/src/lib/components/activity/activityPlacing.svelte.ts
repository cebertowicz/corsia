import { ActivityMoveError, moveAsk, putTimeZone, restoreAsk, type ActivityQueue, type ActivityQueueItem } from '$lib/api/activityQueue';
import { toasts } from '$lib/stores/toast';
import { isLater, moveFor, nextChangeDelay, setAsideToast, todayIn, type PlaceClock, type PlaceMove, type SetAsideChoice } from './activityPlace';

/** What a set-aside choice that didn't go through says, when the server gave no reason of its own. */
export const moveFailed = (choice: SetAsideChoice) =>
	choice === 'today' ? 'Couldn’t move this back to Today. Try again.' : 'Couldn’t set this aside. Try again.';
const refused = (error: unknown, failed: string) => (error instanceof ActivityMoveError && error.message) || failed;

/**
 * Sends one set-aside choice and says where the ask went, with Undo; a refusal says why instead. Returns the move, or
 * null when it was refused. `reload` re-reads what shows the ask's place after the Undo.
 */
export async function placeAsk(
	key: string, choice: SetAsideChoice, day: string, reload: () => void | Promise<void>,
): Promise<PlaceMove | null> {
	const move = moveFor(choice, day);
	let replaced: Record<string, unknown>;
	try {
		replaced = await moveAsk(key, move.place, move.until);
	} catch (error) {
		toasts.show(refused(error, moveFailed(choice)), 'error');
		return null;
	}
	toasts.showAction(setAsideToast(choice, day), {
		label: 'Undo',
		run: async () => {
			try {
				await restoreAsk(key, replaced);
			} catch (error) {
				toasts.show(refused(error, 'Couldn’t undo that. Try again.'), 'error');
			}
			await reload();
		},
	});
	return move;
}

/** This browser's zone, or null when it reports none. */
export function browserZone(): string | null {
	try {
		return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
	} catch {
		return null;
	}
}

/**
 * Whether a person's input should send this browser's zone: only their own tap or key (never a script's event), in a
 * window they can see, when the browser's zone differs from the stored one, and once for each such pair.
 */
export function zoneToSend(
	event: Pick<Event, 'isTrusted'>, visible: boolean, stored: string | null, browser: string | null, sent: string | null,
): string | null {
	if (!event.isTrusted || !visible || !stored || !browser || stored === browser) return null;
	return sent === `${browser}|${stored}` ? null : browser;
}

/**
 * The person's own placement in Activity: the moves the set-aside menu sends, with Undo; this browser's zone, written
 * only on their own input; and one re-read when the next dated item comes back. Nothing here holds a placement: every
 * row's place is the server's, read again after each move.
 */
export function createPlacing(options: {
	queue: () => ActivityQueue | null;
	reload: () => Promise<void>;
	/** The open item went to Later: move on from it, as answering does. */
	onLeft: (key: string) => void;
	openKey: () => string | null;
}) {
	let skewMs = $state(0);
	const clock = $derived<PlaceClock>({ zone: options.queue()?.timeZone ?? null, skewMs });
	$effect.pre(() => {
		const at = Date.parse(options.queue()?.serverNow ?? '');
		skewMs = Number.isFinite(at) ? at - Date.now() : 0;
	});
	/** The person's day now, read fresh: the menu dates its choices and the move sends the day from it. */
	const today = () => todayIn(clock);

	async function choose(item: ActivityQueueItem, choice: SetAsideChoice) {
		const move = await placeAsk(item.key, choice, today(), options.reload);
		// A refused move leaves the row where it was.
		if (!move) return;
		if (item.key === options.openKey() && !isLater(item) && move.place === 'later' && !move.stays) options.onLeft(item.key);
		await options.reload();
	}

	// The zone follows the device the person last tapped or typed on; a window left open never writes it.
	$effect(() => {
		let sent: string | null = null;
		const onInput = (event: Event) => {
			const stored = options.queue()?.timeZone ?? null;
			const zone = zoneToSend(event, document.visibilityState === 'visible', stored, browserZone(), sent);
			if (!zone) return;
			sent = `${zone}|${stored}`;
			void putTimeZone(zone).then(options.reload, () => {});
		};
		window.addEventListener('pointerdown', onInput, true);
		window.addEventListener('keydown', onInput, true);
		return () => {
			window.removeEventListener('pointerdown', onInput, true);
			window.removeEventListener('keydown', onInput, true);
		};
	});

	// One re-read when the next dated item comes back or its overdue count moves on; no other timer. A time already
	// re-read for is never read for again, so a server that answers the same past time can't start a loop.
	let readFor: string | null = null;
	$effect(() => {
		const at = options.queue()?.nextChangeAt ?? null;
		const delay = nextChangeDelay(at, clock);
		if (delay === null || at === readFor) return;
		const timer = setTimeout(() => { readFor = at; void options.reload(); }, delay);
		return () => clearTimeout(timer);
	});

	return { choose, today };
}
