/** What the overview under the three counts draws: which parts and groups, in what order, under which words, and the names that keep a place. */
import { viewerTimeZone } from '$lib/stores/measurementGrain';
import { countLines, num, type Counts } from './correctedPoints';

export type Breakdown = 'cause' | 'ended' | 'agent';
/** One group and its points. `recent`: those of the latest days; absent where the first day asked is inside them. */
export type Tally = { key: string; count: number; recent?: number };
export type Groups = {
	/** The three parts of the sorted points: they add up to `sorted_points`. */
	missed: number; detail: number; local: number;
	missed_recent?: number; detail_recent?: number; local_recent?: number;
	/** The causes of `missed`; `none` is a miss with no cause recorded. */
	cause: Tally[];
	/** The endings of every point outside Local only work; `none` is no closing answer. */
	ended: Tally[];
	/** Every sorted point under the agent it reached, private ones too. */
	agent: (Tally & { name: string | null })[];
};
export type Overview = Counts & { groups: Groups };

export const BREAKDOWNS: { id: Breakdown; option: string; column: string }[] = [
	{ id: 'cause', option: 'Cause', column: 'Cause' },
	{ id: 'ended', option: 'Resolution', column: 'Resolution' },
	{ id: 'agent', option: 'Agent', column: 'Agent' },
];

/** In the stored order, which also breaks ties. */
export const CAUSES: [string, string][] = [
	['wrong_rule', 'A rule or fact was untrue or out of date'],
	['no_foundation', 'No rules existed for this work'],
	['rule_gap', 'The rules didn’t cover the case'],
	['process_gap', 'Nothing applied or checked the rule in time'],
	['not_delivered', 'The rule existed and didn’t reach the agent'],
	['not_followed', 'The agent had the rule and didn’t follow it'],
	['cant_be_done', 'CORSIA had no way to do it'],
];
export const ENDINGS: [string, string][] = [
	['instruction', 'Written into an instruction'],
	['fixed', 'Fixed'],
	['workflow', 'Written into a workflow'],
	['lesson', 'Saved as a lesson'],
	['watch', 'Watched for a repeat'],
	['dropped', 'Dropped'],
	['none', 'Not recorded'],
];
const PARTS = {
	missed: 'Work that missed what you asked',
	detail: 'Small details and rules you stated',
	local: 'In Local only work',
};

/** The first groups shown, and the number that must be passed before "Show all" is offered. */
export const FIRST_AGENTS = 5;
export const LOCAL_CHATS = 'local_chats';

export const pointsWord = (count: number) => `${num(count)} ${count === 1 ? 'point' : 'points'}`;

export type Row = { key: string; label: string; count: number; spoken: string; recent?: number };
/** `head`: a part, whose causes are tied to it; null when the rows stand alone. */
export type Section = { head: Row | null; rows: Row[] };

const row = (breakdown: Breakdown, value: string, label: string, count: number, recent?: number): Row =>
	({ key: groupKey(breakdown, value), label, count, spoken: `${label}, ${pointsWord(count)}`, recent });
/** How many of a row's points are from the latest days: the last seven on Days, the last 28 on Weeks, today included. */
export const recentText = (recent: number, grain: 'days' | 'weeks') => `${recent ? num(recent) : 'none'} in the last ${grain === 'days' ? '7 days' : '4 weeks'}`;

/** Names a group's list, on the page and in the saved place. No colon: a saved row's name is the list, then a colon. */
export const groupKey = (breakdown: Breakdown, value: string) => `${breakdown}/${value}`;
export const periodKey = (grain: 'days' | 'weeks', start: string) => `${grain === 'days' ? 'day' : 'week'}/${start}`;
/** Whether a list is a day's or a week's, which the chart's read counts. */
export const isPeriod = (id: string) => id.startsWith('day/') || id.startsWith('week/');
export const isOverviewList = (id: string) => !isPeriod(id);

/** The extra query fields of the list read for one of these names; empty for one of the three counts. */
export function queryFor(key: string): Record<string, string> {
	const at = key.indexOf('/');
	if (at < 0) return { list: key };
	const [kind, value] = [key.slice(0, at), key.slice(at + 1)];
	if (kind === 'day' || kind === 'week') return { period: value, grain: kind === 'day' ? 'days' : 'weeks', timezone: viewerTimeZone() };
	const known: Record<string, string> = value === OTHER ? { known: [...labelsOf(kind as 'cause' | 'ended').keys()].join(',') } : {};
	return { list: 'sorted', breakdown: kind, group: value, ...known };
}

/** The group holding every stored value this screen has no words for. Its read names the values it does know. */
export const OTHER = 'other';
/** A miss with no cause recorded has words too. */
const labelsOf = (breakdown: 'cause' | 'ended') => new Map<string, string>(breakdown === 'cause' ? [...CAUSES, ['none', 'No cause recorded']] : ENDINGS);

/** Most points first; ties keep the stored order. Values this screen does not know share one row, however many there are. */
function ordered(tallies: Tally[], breakdown: 'cause' | 'ended', unknown: string): Row[] {
	const labels = labelsOf(breakdown);
	const order = [...labels.keys(), OTHER];
	const counts = new Map<string, { count: number; recent?: number }>();
	for (const { key, count, recent } of tallies) {
		const at = labels.has(key) ? key : OTHER;
		const had = counts.get(at);
		counts.set(at, had ? { count: had.count + count, recent: had.recent === undefined || recent === undefined ? undefined : had.recent + recent } : { count, recent });
	}
	return [...counts].filter(([, { count }]) => count > 0)
		.sort((a, b) => b[1].count - a[1].count || order.indexOf(a[0]) - order.indexOf(b[0]))
		.map(([key, { count, recent }]) => row(breakdown, key, labels.get(key) ?? unknown, count, recent));
}

export function causeSections(groups: Groups): Section[] {
	const parts: Section[] = [
		{ head: row('cause', 'miss', PARTS.missed, groups.missed, groups.missed_recent), rows: ordered(groups.cause, 'cause', 'Another cause') },
		{ head: row('cause', 'detail', PARTS.detail, groups.detail, groups.detail_recent), rows: [] },
		{ head: row('cause', 'local', PARTS.local, groups.local, groups.local_recent), rows: [] },
	];
	return parts.filter((part) => part.head!.count > 0);
}

export function endedSections(groups: Groups): Section[] {
	const sections: Section[] = [{ head: null, rows: ordered(groups.ended, 'ended', 'Another resolution') }];
	if (groups.local > 0) sections.push({ head: null, rows: [row('ended', 'local', PARTS.local, groups.local, groups.local_recent)] });
	return sections.filter((section) => section.rows.length);
}

export function agentRows(groups: Groups): Row[] {
	return groups.agent.flatMap(({ key, name, count, recent }) => {
		const label = key === LOCAL_CHATS ? 'Chats in Local only work' : name;
		return count > 0 && label ? [row('agent', key, label, count, recent)] : [];
	}).sort((a, b) => b.count - a.count);
}
/** "Show all" is offered only when it would add two rows or more. */
export const foldsAgents = (rows: Row[]) => rows.length > FIRST_AGENTS + 1;
export const shownAgents = (rows: Row[], all: boolean) => foldsAgents(rows) && !all ? rows.slice(0, FIRST_AGENTS) : rows;

/** Agent is offered only with no agent chosen and points that reached two or more: a table of one row says nothing. */
export const offered = (agent: string | null, groups: Groups) => BREAKDOWNS.filter((item) => item.id !== 'agent' || (!agent && agentRows(groups).length > 1));
/** What is drawn when the chosen one is not offered. */
export const current = (chosen: Breakdown, agent: string | null, groups: Groups): Breakdown => offered(agent, groups).some((item) => item.id === chosen) ? chosen : 'cause';

/** Said in place of the causes when points are sorted and none of them missed. */
export function noCauseText(groups: Groups): string | null {
	if (groups.missed > 0) return null;
	const start = 'No cause shown: every sorted point is ';
	if (groups.detail && groups.local) return `${start}a small detail, a rule you stated or work in Local only.`;
	if (groups.local) return `${start}in Local only work.`;
	return `${start}a small detail or a rule you stated.`;
}

export function noteText(breakdown: Breakdown, groups: Groups): string | null {
	if (breakdown === 'ended') return 'This is what the agent did, recorded once. A fixed mistake can still come back.';
	if (breakdown === 'agent') return 'This is the agent each correction reached, which isn’t always the one that made the mistake.';
	return groups.missed > 0 ? 'The cause is the agent’s own answer, and nobody checks it.' : null;
}

/** Whether a name still has a place in the breakdowns, so its list can stay open. */
export function hasGroup(groups: Groups, key: string): boolean {
	const all = [...causeSections(groups), ...endedSections(groups)].flatMap((section) => [...(section.head ? [section.head] : []), ...section.rows]);
	return [...all, ...agentRows(groups)].some((item) => item.key === key);
}
/** Whether these counts still have the list: one of the three counts, or a group. */
export const hasList = (counts: Overview, id: string) => id.includes('/') ? hasGroup(counts.groups, id) : countLines(counts).some((line) => line.id === id);
/** How many points a group holds, for its "Show all". */
export function groupTotal(groups: Groups, key: string): number {
	const all = [...causeSections(groups), ...endedSections(groups)].flatMap((section) => [...(section.head ? [section.head] : []), ...section.rows]);
	return [...all, ...agentRows(groups)].find((item) => item.key === key)?.count ?? 0;
}
