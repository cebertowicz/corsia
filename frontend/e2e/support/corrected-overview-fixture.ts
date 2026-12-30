import { LOCAL_CHATS, type Groups, type Overview, type Tally } from '../../src/lib/components/correctedOverview';
import type { Trend } from '../../src/lib/components/correctedTrend';
import type { Counts, ListId, Point } from '../../src/lib/components/correctedPoints';
import { AGENT, at, BUYER, idealAside, idealSorted, idealWaiting, made, PLANNER, sampleAgentId, task, WRITER, type Item } from './corrected-overview-sample';

// The three reads for the overview's browser fixtures (states named `ov-…`).

export type Lists = Record<ListId, Item[]>;
const ideal = (): Lists => ({ waiting: idealWaiting(), sorted: idealSorted(), set_aside: idealAside() });
const sorted = (change: (item: Item, index: number) => Item): Lists => ({ ...ideal(), sorted: idealSorted().map(change) });
/** `nth`: the correction's place, not the point's, so all points of one correction change alike. */
function byCorrection(change: (item: Item, nth: number) => Item): Lists {
	const keys = [...new Set(idealSorted().map((item) => item.subject_key))];
	return sorted((item) => change(item, keys.indexOf(item.subject_key)));
}
const local = (item: Item): Item => ({ subject_key: item.subject_key, point: item.point, points: item.points, made_at: item.made_at, agent_id: item.agent_id, agent_name: item.agent_name, private: true });
const detail = (item: Item): Item => ({ ...item, private: false, missed: false });

const LONG_AGENT = 'Community events and neighborhood partnerships booking agent';
const URL_AGENT = 'https://www.cityofexample.gov/departments/parks/bookings';
const MORE_AGENTS = ['Newsletter agent', 'Filing agent', 'Minutes agent', 'Inventory agent', 'Membership agent', 'Volunteer agent', 'Grants agent', 'Website agent', 'Travel agent', 'Catering agent', 'Facilities agent', 'Payroll agent', 'Archive agent', 'Survey agent', 'Translation agent', 'Reception agent'];
const AGENTS = [WRITER, AGENT, PLANNER, BUYER, LONG_AGENT, URL_AGENT, ...MORE_AGENTS];

/** Exactly 500 characters, the stored limit. */
export const LONG_SENTENCE = 'When you asked for the change to the agreed schedule I wrote back with the new dates but did not say which other visits moved because of it or by how much, and I left out that two of them now fall on a public holiday, so the letter that went to you for checking could not have been sent as it stood without someone ringing each venue first, and I also kept the old contact name on the second page although you had told me the week before that the venue had a new coordinator who handles each booking.';
const LONG_PATH = 'standards/departments/parks-and-recreation/facilities/community-centers/north-side/opening-hours.md';
const STORES = ['Northgate', 'Riverside', 'Hillcrest', 'Lakeview', 'Old Town', 'Westfield', 'Meadowbrook', 'Harbor', 'Cedar Park', 'Fairview'];
const CAUSE_KEYS = ['wrong_rule', 'no_foundation', 'rule_gap', 'process_gap', 'not_delivered', 'not_followed', 'cant_be_done'];

/** One for each cause but the group's own. */
const LONG_OTHERS = [
	'I booked the hall before the deposit terms were checked.',
	'I used a holiday list from the year before.',
	'I sent the reminder to a venue that had already confirmed.',
	'I priced the chairs per day where the venue charges per visit.',
	'I left the access times out of the setup note.',
	'I promised a room plan that the venue does not offer.',
];
/** All seven causes, six points under one of them, and every kind of task name in that group. */
function longSorted(): Item[] {
	const row = (id: string, date: string, extra: Partial<Item>) => made(id, date, WRITER, { cause: 'not_followed', went_wrong: 'I did not follow the booking steps you had written down.', ...extra });
	return [
		row('l-long', '12-18', { went_wrong: LONG_SENTENCE, about: [task('Community events venue booking and holiday closure checks for the autumn season')], instruction_file: { path: LONG_PATH, name: null }, outcome: 'instruction' }),
		row('l-before', '12-17', { went_wrong: 'I left the deposit date off the booking.', about: null }),
		row('l-unknown', '12-16', { went_wrong: 'I gave the hall’s capacity from memory.', about: [], outcome: 'fixed' }),
		row('l-unnamed', '12-15', { went_wrong: 'I wrote to the old coordinator.', about: [task(null)], outcome: 'fixed' }),
		row('l-private', '12-14', { went_wrong: 'I used the same opening line for every client.', about: [task('Welcome letters'), task(null, null, { private: true })], instruction_file: { path: null, name: null, private: true }, outcome: 'instruction' }),
		row('l-sixth', '12-13', { went_wrong: 'I left the parking note off the invitation.', about: [task('Volunteer evening')] }),
		{ ...local(row('l-local', '12-12', {})), agent_name: URL_AGENT, agent_id: 'sample-agent-6' },
		...CAUSE_KEYS.filter((cause) => cause !== 'not_followed').map((cause, index) => made(`l-${cause}`, `12-0${index + 1}`, index ? WRITER : LONG_AGENT, {
			cause, agent_id: index ? sampleAgentId(WRITER) : 'sample-agent-5', went_wrong: LONG_OTHERS[index], about: [task('Spring event venue')], outcome: index % 2 ? 'workflow' : 'lesson',
		})),
	];
}

export function overviewLists(state: string): Lists | null {
	switch (state) {
		case 'ov-one-cause': {
			let missed = 0;
			return sorted((item) => item.cause ? { ...item, cause: missed++ < 27 ? 'not_followed' : 'rule_gap' } : item);
		}
		case 'ov-no-answer': return sorted((item) => item.private ? item : { ...item, outcome: null, instruction_file: null });
		case 'ov-nocause-detail': return sorted(detail);
		case 'ov-nocause-local': case 'ov-local': case 'ov-local-ended': case 'ov-local-agent': return sorted(local);
		case 'ov-nocause-both': return sorted((item) => item.private ? item : detail(item));
		case 'ov-agents': return byCorrection((item, nth) => {
			const which = nth < AGENTS.length ? nth : nth % 4;
			return { ...item, agent_name: AGENTS[which], agent_id: `sample-agent-${which + 1}` };
		});
		case 'ov-one-agent': {
			const one = (items: Item[]) => items.map((item) => ({ ...item, agent_name: AGENT, agent_id: sampleAgentId(AGENT) }));
			return { waiting: one(idealWaiting()), sorted: one(idealSorted()), set_aside: one(idealAside()) };
		}
		case 'ov-long': return { ...ideal(), sorted: longSorted() };
		case 'ov-waiting-only': return { waiting: idealWaiting(), sorted: [], set_aside: [] };
		case 'ov-set-aside-only': return { waiting: [], sorted: [], set_aside: idealAside() };
		case 'ov-one': return { ...ideal(), sorted: idealSorted().filter((item) => item.subject_key === 'sources') };
		case 'ov-empty': return { waiting: [], sorted: [], set_aside: [] };
		case 'ov-local-chats': return sorted((item) => item.private ? { ...item, agent_id: `sample-chat-${item.subject_key}`, agent_name: null } : item);
		case 'ov-agent-late': {
			const later = idealSorted().filter((item) => item.agent_name === AGENT && item.made_at > at('11-30'));
			const first = made('first-research-miss', '11-30', AGENT, { missed: true, went_wrong: 'I used the wrong date range for the survey.', outcome: 'fixed' });
			return { waiting: [], sorted: [...later, first], set_aside: [] };
		}
		case 'ov-agent': {
			const theirs = (items: Item[]) => items.filter((item) => item.agent_name === AGENT);
			return { waiting: theirs(idealWaiting()), sorted: theirs(idealSorted()), set_aside: theirs(idealAside()) };
		}
		// The first period, still running: the sample's rows, all made on the day counting began.
		case 'ov-first-week': case 'ov-first-day': {
			const early = (items: Item[]) => items.map((item) => ({ ...item, made_at: at('11-04') }));
			const week = state === 'ov-first-week';
			const theirs = week ? ['letters', 'sources', 'early'] : ['letters'];
			return { waiting: early(idealWaiting().slice(0, 1)), sorted: early(idealSorted().filter((item) => theirs.includes(item.subject_key))), set_aside: early(idealAside().slice(0, week ? 1 : 0)) };
		}
		// Nothing was recorded in the seven days before the latest seven, so that window's rate is zero.
		case 'ov-zero-previous': {
			const moved = (items: Item[]) => items.map((item) => item.made_at >= at('12-08') && item.made_at <= at('12-14') ? { ...item, made_at: at('12-05') } : item);
			return { waiting: moved(idealWaiting()), sorted: moved(idealSorted()), set_aside: moved(idealAside()) };
		}
		// Two different endings this screen has no words for, as a later version could send.
		case 'ov-unknown-ending': return sorted((item) => {
			const later = ({ sources: 'superseded', early: 'merged' } as Record<string, string>)[item.subject_key];
			return later ? { ...item, outcome: later as Item['outcome'] } : item;
		});
		// Three of every four corrections are in Local only work, with causes among the rest.
		case 'ov-mostly-local': return byCorrection((item, nth) => nth % 4 ? local(item) : item);
		// Workflow and lesson endings whose file the server did not find.
		case 'ov-ending-unmatched': return sorted((item) => item.outcome === 'workflow' || item.outcome === 'lesson' ? { ...item, ending_file: null } : item);
		case 'ov-thousand': return { waiting: [], sorted: Array.from({ length: 1000 }, (_, index) => {
			const store = STORES[index % STORES.length];
			return made(`t-${index}`, day('2026-11-02', 49 - Math.floor(index / 20)).slice(5), index % 3 ? WRITER : AGENT, {
				cause: 'not_followed', went_wrong: `I left the returns out of the stock report for the ${store} store.`, about: [task(`${store} stock report`)], outcome: 'fixed',
			});
		}), set_aside: [] };
		// One more point than the usual sample, newest: what the server holds after a correction is sorted.
		case 'ov-arrived': {
			const usual = ideal();
			return { ...usual, sorted: [made('arrived', '12-22', WRITER, { cause: 'not_followed', went_wrong: 'I sent the order without the purchase number.', about: [task('Toner order')] }), ...usual.sorted] };
		}
		// Counting began on a Wednesday, so the first week's outcomes are only those from that day.
		case 'ov-since-midweek': {
			const kept = (items: Item[]) => items.filter((item) => item.made_at >= at('11-04'));
			return { waiting: kept(idealWaiting()), sorted: kept(idealSorted()), set_aside: kept(idealAside()) };
		}
		case 'ov-fell-before': case 'ov-fell-after': {
			// The week of Dec 14 holds 3; the rest are letters in one chat, later deleted in part.
			const extra = (state === 'ov-fell-before' ? 11 : 6);
			return { ...ideal(), waiting: [...idealWaiting(), ...Array.from({ length: extra }, (_, index) => made(`fell-${index}`, `12-${14 + index % 5}`, WRITER, { point: null }))] };
		}
		default: return state.startsWith('ov-') ? ideal() : null;
	}
}

/** How many were made on `from` or later; nothing where no latest window is said. */
const recent = (items: Item[], from: string | null) => from === null ? undefined : items.filter((item) => item.made_at.slice(0, 10) >= from).length;
const tally = (items: Item[], keyOf: (item: Item) => string, from: string | null): Tally[] => [...new Set(items.map(keyOf))].map((key) => {
	const held = items.filter((item) => keyOf(item) === key);
	return { key, count: held.length, recent: recent(held, from) };
});

const agentNames = (points: Item[]) => new Map(points.flatMap((item) => item.agent_name ? [[item.agent_id, item.agent_name] as const] : []));
const agentGroup = (item: Item, names: Map<string, string>) => names.has(item.agent_id) ? item.agent_id : LOCAL_CHATS;

/** `from`: the first day of the latest window. */
export function groupsOf(points: Item[], from: string | null = null): Groups {
	const open = points.filter((item) => !item.private);
	const missed = open.filter((item) => item.missed);
	const names = agentNames(points);
	return {
		missed: missed.length, detail: open.length - missed.length, local: points.length - open.length,
		missed_recent: recent(missed, from), detail_recent: recent(open.filter((item) => !item.missed), from), local_recent: recent(points.filter((item) => item.private), from),
		cause: tally(missed, (item) => item.cause ?? 'none', from), ended: tally(open, (item) => item.outcome ?? 'none', from),
		agent: tally(points, (item) => agentGroup(item, names), from).map((item) => ({ ...item, name: names.get(item.key) ?? null })),
	};
}
export function overviewBody(counts: Counts, lists: Lists, state: string, grain: string | null = 'weeks'): Overview {
	const since = state === 'ov-agent-late' ? lists.sorted.at(-1)?.made_at ?? null : ['ov-first-week', 'ov-first-day', 'ov-since-midweek'].includes(state) ? at('11-04') : counts.since && state.startsWith('ov-') ? at('11-02') : counts.since;
	// The sample's today, as the trend below has it. The latest window is the last 7 days on Days and 28 on Weeks, today included.
	const today = state.startsWith('ov-fell') ? '2026-12-29' : state.startsWith('ov-first') ? '2026-11-04' : '2026-12-22';
	const from = day(today, grain === 'days' ? -6 : -27);
	// Not said while the first day asked is inside the window.
	return { ...counts, since, groups: groupsOf(lists.sorted, since && since.slice(0, 10) < from ? from : null) };
}

/** The rows a group or a period opens; null for one of the three counts, which the list read answers as before. */
export function narrowed(lists: Lists, url: URL): Item[] | null {
	const [breakdown, group, period] = ['breakdown', 'group', 'period'].map((name) => url.searchParams.get(name));
	if (period) {
		const days = url.searchParams.get('grain') === 'days' ? 1 : 7;
		const end = new Date(Date.parse(`${period}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);
		const within = (item: Point) => item.made_at.slice(0, 10) >= period && item.made_at.slice(0, 10) < end;
		return (['sorted', 'waiting', 'set_aside'] as const).flatMap((bucket) => lists[bucket].filter(within).map((item) => ({ ...item, bucket })));
	}
	if (!breakdown || !group) return null;
	if (breakdown === 'agent') {
		const names = agentNames(lists.sorted);
		return lists.sorted.filter((item) => agentGroup(item, names) === group);
	}
	if (group === 'local') return lists.sorted.filter((item) => item.private);
	const open = lists.sorted.filter((item) => !item.private);
	if (group === 'other') {
		const known = url.searchParams.get('known')!.split(',');
		return breakdown === 'ended' ? open.filter((item) => !known.includes(item.outcome ?? 'none')) : open.filter((item) => item.missed && !known.includes(item.cause ?? 'none'));
	}
	if (breakdown === 'ended') return open.filter((item) => (item.outcome ?? 'none') === group);
	if (group === 'detail') return open.filter((item) => !item.missed);
	return open.filter((item) => item.missed && (group === 'miss' || (item.cause ?? 'none') === group));
}

const WEEKLY = [18, 22, 24, 25, 21, 27, 24];
/** One agent's share of them, for the frame with an agent chosen. */
const AGENT_WEEKLY = [4, 5, 5, 6, 5, 6, 5];
const day = (from: string, days: number) => new Date(Date.parse(`${from}T00:00:00Z`) + days * 86_400_000).toISOString().slice(0, 10);

/** Accepted outcomes on the `index`th day after Nov 2. */
function outcomesOn(state: string, index: number): number {
	const week = (state.startsWith('ov-agent') && state !== 'ov-agents' ? AGENT_WEEKLY : WEEKLY)[Math.floor(index / 7)] ?? 24;
	const usual = Math.floor(week / 7) + (index % 7 < week % 7 ? 1 : 0);
	if (state === 'ov-no-outcomes') return 0;
	if (state === 'ov-since-midweek' && index < 2) return 0;
	// The week of Dec 14 holds 14 accepted outcomes, fewer than a figure needs.
	if (state === 'ov-break-under20' && index >= 42) return 2;
	// The latest window and the one before it: the last seven days of the fifty, and the seven before.
	const sized = /^ov-(19|20)-(latest|previous)$/.exec(state);
	if (!sized) return usual;
	const latest = index >= 43, previous = index >= 36 && index < 43;
	const total = sized[2] === 'latest' ? (latest ? Number(sized[1]) : previous ? 31 : null) : (latest ? 20 : previous ? Number(sized[1]) : null);
	const position = latest ? index - 43 : index - 36;
	return total === null ? usual : Math.floor(total / 7) + (position < total % 7 ? 1 : 0);
}

export function trendBody(state: string, lists: Lists, grain: 'days' | 'weeks'): Trend {
	if (['empty', 'unasked', 'ov-empty'].includes(state)) return { since: null, periods: [], pending: null, breaks: [] };
	// `first` is the list's sample of one correction, made Dec 21.
	const first = state === 'first' || state === 'ov-first-week' || state === 'ov-first-day';
	const since = state === 'first' ? '2026-12-21' : first || state === 'ov-since-midweek' ? '2026-11-04' : '2026-11-02';
	// Each correction once, whatever it holds.
	const dates = new Map([...lists.waiting, ...lists.sorted, ...lists.set_aside].map((item) => [item.subject_key, item.made_at.slice(0, 10)]));
	if (first) return { since, periods: [], pending: { start: since, end: grain === 'days' ? since : state === 'first' ? '2026-12-27' : '2026-11-08' }, breaks: [] };
	// Yesterday: the sample's today is Dec 22, and Dec 29 once the week after the one that fell has ended.
	const last = state.startsWith('ov-fell') ? '2026-12-28' : '2026-12-21';
	const size = grain === 'weeks' ? 7 : 1;
	const periods: Trend['periods'] = [];
	/** Every row a period's list holds: one for each point. */
	const held = [...lists.waiting, ...lists.sorted, ...lists.set_aside].map((item) => item.made_at.slice(0, 10));
	for (let offset = 0; day('2026-11-02', offset + size - 1) <= last; offset += size) {
		const start = day('2026-11-02', offset), end = day(start, size - 1);
		periods.push({
			start, end, corrections: [...dates.values()].filter((date) => date >= start && date <= end).length,
			rows: held.filter((date) => date >= start && date <= end).length,
			outcomes: Array.from({ length: size }, (_, index) => outcomesOn(state, offset + index)).reduce((sum, value) => sum + value, 0),
		});
	}
	// The page draws the last 14 days or 12 weeks (backend/core/measurement_scope.py, _RANGE_PERIODS).
	const drawn = periods.slice(grain === 'weeks' ? -12 : -14);
	return { since, periods: drawn, pending: null, breaks: state.startsWith('ov-break') ? [{ on: state.startsWith('ov-break-inside-') ? '2026-12-16' : '2026-12-14' }] : [] };
}
