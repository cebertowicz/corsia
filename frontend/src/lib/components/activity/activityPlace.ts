import type { ActivityPlace, ActivityQueueItem } from '$lib/api/activityQueue';
import { shortenMiddle } from '$lib/browserSaveOfferText';

/**
 * Where an item sits in Your tasks and what its row says about it, from the read's placement fields. Days are
 * `YYYY-MM-DD` in the person's stored zone (the read's `time_zone`), counted on the server's clock (`server_now`),
 * so a device in another zone or with a wrong clock shows the same days the server keeps.
 */

/** The person's zone and how far this device's clock is from the server's. */
export interface PlaceClock {
	zone: string | null;
	skewMs: number;
}

export const isLater = (item: ActivityQueueItem) => item.place === 'later';

/** A zone `Intl` can use: the stored one, else this browser's. */
function usableZone(zone: string | null): string | undefined {
	if (!zone) return undefined;
	try {
		new Intl.DateTimeFormat('en-CA', { timeZone: zone });
		return zone;
	} catch {
		return undefined;
	}
}

/** The person's day now, as `YYYY-MM-DD`. */
export function todayIn(clock: PlaceClock, now = Date.now()): string {
	const parts = new Intl.DateTimeFormat('en-CA', {
		timeZone: usableZone(clock.zone), year: 'numeric', month: '2-digit', day: '2-digit',
	}).formatToParts(new Date(now + clock.skewMs));
	const part = (type: string) => parts.find((p) => p.type === type)?.value ?? '';
	return `${part('year')}-${part('month')}-${part('day')}`;
}

const utcOf = (day: string) => {
	const [y, m, d] = day.split('-').map(Number);
	return Date.UTC(y, m - 1, d);
};
const dayOf = (ms: number) => new Date(ms).toISOString().slice(0, 10);
export const addDays = (day: string, days: number) => dayOf(utcOf(day) + days * 86_400_000);
const daysBetween = (from: string, to: string) => Math.round((utcOf(to) - utcOf(from)) / 86_400_000);
const shown = (day: string, options: Intl.DateTimeFormatOptions) =>
	new Date(utcOf(day)).toLocaleDateString(undefined, { ...options, timeZone: 'UTC' });

/** A day as the plan says it (`plans/planWaits.ts`'s `setAsideLine`): "today", "tomorrow", "Thursday", or a date beyond a week. */
export function dayWord(day: string, today: string): string {
	const days = daysBetween(today, day);
	if (days === 0) return 'today';
	if (days === 1) return 'tomorrow';
	if (days === -1) return 'yesterday';
	if (days > 1 && days < 7) return shown(day, { weekday: 'long' });
	const sameYear = day.slice(0, 4) === today.slice(0, 4);
	return shown(day, sameYear ? { month: 'short', day: 'numeric' } : { month: 'short', day: 'numeric', year: 'numeric' });
}

/** The asker's due day, where it has come: "Due today", "Overdue 1 day", "Overdue 3 days"; in either section. */
export function dueMark(item: ActivityQueueItem): string | null {
	const days = item.overdue_days;
	if (days === null || days === undefined || days < 0) return null;
	if (days === 0) return 'Due today';
	return `Overdue ${days} ${days === 1 ? 'day' : 'days'}`;
}

/** An agent's name in a reason: a long one gives up its middle words, so the day and the reason still show in two lines. */
const agentName = (name: string) => shortenMiddle(name, 28).replace(/\s\S*…\S*\s/, ' … ');

/**
 * A Later row's reason, under its title: "Set aside by you", "Set aside by you until Monday", "Due Monday",
 * "Set aside by Ecosystem: waiting on the release", "Set aside by CORSIA Conductor: <the lead's reason>",
 * "Set aside by CORSIA Conductor until Monday: <the lead's reason>".
 * The lead is the one who leads the item's own project, whichever list shows it, so its name comes with the reason.
 * The reason is whole here, and the row clips it to two lines.
 */
export function reasonLine(item: ActivityQueueItem, today: string): string {
	const why = item.place_reason;
	if (!why) return 'Set aside';
	if (why.by === 'person') return why.reason === 'until' && why.date ? `Set aside by you until ${dayWord(why.date, today)}` : 'Set aside by you';
	if (why.by === 'asker') return why.date ? `Due ${dayWord(why.date, today)}` : 'Set aside';
	if (why.by === 'agent') return why.note ? `Set aside by ${why.note.replace(/^[^:]+/, agentName)}` : 'Set aside';
	if (why.by !== 'lead' || !why.name) return 'Set aside';
	const until = why.date ? ` until ${dayWord(why.date, today)}` : '';
	return `Set aside by ${agentName(why.name)}${until}${why.note ? `: ${why.note}` : ''}`;
}

/** Why an open Today row is there: "Brought forward by <lead>: <its reason>" for an item its asker dated ahead, else its rank's reason. */
export function whyHere(item: ActivityQueueItem): string {
	const why = item.place_reason;
	if (why?.reason === 'pulled_up' && why.name && why.note) return `Brought forward by ${agentName(why.name)}: ${why.note}`;
	return item.rank ? `Why it’s here: ${item.rank.reason}` : 'Not ranked yet';
}

/** What the set-aside menu offers. */
export type SetAsideChoice = 'later' | 'tomorrow' | 'next-week' | 'today' | { day: string };

/** The move a choice sends; `stays` when the item keeps its place in Today (a picked day that is today or past). */
export interface PlaceMove {
	place: ActivityPlace | null;
	until?: string;
	stays: boolean;
}

/** Next week is the coming Monday (on a Sunday, tomorrow). */
function nextWeek(today: string): string {
	const weekday = new Date(utcOf(today)).getUTCDay();
	return addDays(today, (8 - weekday) % 7 || 7);
}

export function moveFor(choice: SetAsideChoice, today: string): PlaceMove {
	if (choice === 'today') return { place: 'today', stays: false };
	if (choice === 'later') return { place: 'later', stays: false };
	if (choice === 'tomorrow') return { place: 'later', until: addDays(today, 1), stays: false };
	if (choice === 'next-week') return { place: 'later', until: nextWeek(today), stays: false };
	// A day the person picks that is today or already past keeps the item in Today, unmarked (rule 3); it is still sent.
	return { place: 'later', until: choice.day, stays: choice.day <= today };
}

/** The day a dated menu choice lands on, beside it in the menu: "Fri, Dec 19". */
export function choiceDay(choice: 'tomorrow' | 'next-week', today: string): string {
	return shown(moveFor(choice, today).until!, { weekday: 'short', month: 'short', day: 'numeric' });
}

/** The line that confirms a choice, with Undo beside it: where the item went. */
export function setAsideToast(choice: SetAsideChoice, today: string): string {
	if (choice === 'today') return 'Back to Today';
	const move = moveFor(choice, today);
	if (move.stays) return 'That day has passed, so it stays in Today';
	return move.until ? `Set aside until ${dayWord(move.until, today)}` : 'Set aside';
}

/** How long until the next item comes back, read on this device's clock; null when nothing is dated. */
export function nextChangeDelay(nextChangeAt: string | null, clock: PlaceClock, now = Date.now()): number | null {
	if (!nextChangeAt) return null;
	const at = Date.parse(nextChangeAt);
	if (!Number.isFinite(at)) return null;
	// A second past the boundary, so the server's day has turned; never sooner than a second, never past a timer's range.
	return Math.min(2_147_000_000, Math.max(1_000, at - (now + clock.skewMs) + 1_000));
}
