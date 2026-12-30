import { describe, expect, it } from 'vitest';
import {
	agentRows, causeSections, current, endedSections, foldsAgents, groupTotal, hasGroup, noCauseText, noteText, offered, periodKey, queryFor, recentText, shownAgents, type Groups,
} from './correctedOverview';

const groups = (extra: Partial<Groups> = {}): Groups => ({
	missed: 30, detail: 8, local: 4,
	cause: [['not_followed', 12], ['rule_gap', 8], ['process_gap', 5], ['not_delivered', 3], ['wrong_rule', 2]].map(([key, count]) => ({ key: key as string, count: count as number })),
	ended: [{ key: 'fixed', count: 10 }, { key: 'instruction', count: 10 }, { key: 'none', count: 18 }, { key: 'watch', count: 0 }],
	agent: [{ key: 'a', name: 'Research agent', count: 3 }, { key: 'b', name: 'Writer', count: 39 }],
	...extra,
});
const labels = (sections: ReturnType<typeof causeSections>) => sections.flatMap((section) => [...(section.head ? [`${section.head.label}: ${section.head.count}`] : []), ...section.rows.map((row) => `${row.label}: ${row.count}`)]);

describe('by cause', () => {
	it('draws the three parts, causes under the first, most first', () => {
		expect(labels(causeSections(groups()))).toEqual([
			'Work that missed what you asked: 30', 'The agent had the rule and didn’t follow it: 12', 'The rules didn’t cover the case: 8',
			'Nothing applied or checked the rule in time: 5', 'The rule existed and didn’t reach the agent: 3', 'A rule or fact was untrue or out of date: 2',
			'Small details and rules you stated: 8', 'In Local only work: 4',
		]);
	});
	it('keeps the stored order on a tie, and gives an unknown value and a missing one their own words', () => {
		const rows = causeSections(groups({ cause: [{ key: 'none', count: 1 }, { key: 'later', count: 1 }, { key: 'rule_gap', count: 2 }, { key: 'wrong_rule', count: 2 }] }))[0].rows;
		expect(rows.map((row) => row.label)).toEqual(['A rule or fact was untrue or out of date', 'The rules didn’t cover the case', 'No cause recorded', 'Another cause']);
	});
	it('drops a part at zero and names the group with its count', () => {
		const sections = causeSections(groups({ detail: 0 }));
		expect(sections.map((section) => section.head!.label)).toEqual(['Work that missed what you asked', 'In Local only work']);
		expect(sections[0].rows[0].spoken).toBe('The agent had the rule and didn’t follow it, 12 points');
		expect(sections[0].rows[0].key).toBe('cause/not_followed');
	});
});

describe('values this screen does not know', () => {
	const held = (sections: ReturnType<typeof causeSections>) => sections.flatMap((section) => section.rows);
	it('counts every unknown ending in one row, and the parts still add up', () => {
		const rows = held(endedSections(groups({ ended: [{ key: 'superseded', count: 3 }, { key: 'fixed', count: 4 }, { key: 'merged', count: 2 }], local: 4 })));
		expect(rows.map((row) => `${row.label}: ${row.count}`)).toEqual(['Another resolution: 5', 'Fixed: 4', 'In Local only work: 4']);
		expect(rows[0].key).toBe('ended/other');
		expect(rows.reduce((sum, row) => sum + row.count, 0)).toBe(13);
	});
	it('counts every unknown cause in one row, beside a miss with none recorded', () => {
		const rows = held(causeSections(groups({ cause: [{ key: 'later', count: 2 }, { key: 'sooner', count: 3 }, { key: 'none', count: 1 }] })));
		expect(rows.map((row) => `${row.label}: ${row.count}`)).toEqual(['Another cause: 5', 'No cause recorded: 1']);
	});
	it('reads that row by naming the values it does know', () => {
		expect(queryFor('ended/other')).toEqual({ list: 'sorted', breakdown: 'ended', group: 'other', known: 'instruction,fixed,workflow,lesson,watch,dropped,none' });
		expect(queryFor('cause/other').known).toBe('wrong_rule,no_foundation,rule_gap,process_gap,not_delivered,not_followed,cant_be_done,none');
		expect(queryFor('cause/rule_gap').known).toBeUndefined();
	});
});

describe('how it ended and by agent', () => {
	it('orders endings by points and puts Local only work last', () => {
		expect(labels(endedSections(groups()))).toEqual(['Not recorded: 18', 'Written into an instruction: 10', 'Fixed: 10', 'In Local only work: 4']);
		expect(labels(endedSections(groups({ ended: [] })))).toEqual(['In Local only work: 4']);
	});
	it('orders agents by points and shows five before "Show all"', () => {
		expect(agentRows(groups()).map((row) => row.key)).toEqual(['agent/b', 'agent/a']);
		const many = agentRows(groups({ agent: Array.from({ length: 22 }, (_, index) => ({ key: `t${index}`, name: `Agent ${index}`, count: 1 })) }));
		expect(shownAgents(many, false)).toHaveLength(5);
		expect(shownAgents(many, true)).toHaveLength(22);
		expect(foldsAgents(many.slice(0, 6))).toBe(false);
		expect(foldsAgents(many.slice(0, 7))).toBe(true);
	});
	const one = () => groups({ agent: [{ key: 'b', name: 'Writer', count: 42 }] });
	const options = (agent: string | null, of: Groups) => offered(agent, of).map((item) => item.id);
	it('offers Agent only with no agent chosen and points that reached two or more', () => {
		expect(options(null, one())).toEqual(['cause', 'ended']);
		expect(options(null, groups())).toEqual(['cause', 'ended', 'agent']);
		expect(options('t1', groups())).toEqual(['cause', 'ended']);
		expect(current('agent', 't1', groups())).toBe('cause');
		expect(current('ended', 't1', groups())).toBe('ended');
	});
	it('shows Cause when the Agent option goes while it is showing', () => {
		expect(current('agent', null, groups())).toBe('agent');
		expect(current('agent', null, one())).toBe('cause');
		expect(current('ended', null, one())).toBe('ended');
	});
});

describe('sentences', () => {
	it('says why no cause is shown', () => {
		expect(noCauseText(groups())).toBeNull();
		expect(noCauseText(groups({ missed: 0, local: 0 }))).toBe('No cause shown: every sorted point is a small detail or a rule you stated.');
		expect(noCauseText(groups({ missed: 0, detail: 0 }))).toBe('No cause shown: every sorted point is in Local only work.');
		expect(noCauseText(groups({ missed: 0 }))).toBe('No cause shown: every sorted point is a small detail, a rule you stated or work in Local only.');
	});
	it('says one note for each breakdown', () => {
		const cause = 'The cause is the agent’s own answer, and nobody checks it.';
		expect(noteText('cause', groups())).toBe(cause);
		expect(noteText('cause', groups({ detail: 0, local: 0 }))).toBe(cause);
		expect(noteText('cause', groups({ missed: 0 }))).toBeNull();
		expect(noteText('ended', groups())).toBe('This is what the agent did, recorded once. A fixed mistake can still come back.');
		expect(noteText('agent', groups())).toBe('This is the agent each correction reached, which isn’t always the one that made the mistake.');
	});
});

describe('the points from the latest days', () => {
	it('are worded by the unit, with "none" at zero', () => {
		expect(recentText(5, 'weeks')).toBe('5 in the last 4 weeks');
		expect(recentText(5, 'days')).toBe('5 in the last 7 days');
		expect(recentText(0, 'weeks')).toBe('none in the last 4 weeks');
	});
	it('are carried by every row, added up where unknown values share one, and absent where not answered', () => {
		const sections = causeSections(groups({ missed_recent: 3, detail_recent: 0, cause: [{ key: 'later', count: 2, recent: 1 }, { key: 'sooner', count: 3, recent: 2 }] }));
		expect(sections.flatMap((section) => [section.head!, ...section.rows]).map((row) => row.recent)).toEqual([3, 3, 0, undefined]);
	});
});

describe('names that keep a place', () => {
	it('turns a name into the read it needs', () => {
		expect(queryFor('sorted')).toEqual({ list: 'sorted' });
		expect(queryFor('cause/rule_gap')).toEqual({ list: 'sorted', breakdown: 'cause', group: 'rule_gap' });
		const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
		expect(queryFor(periodKey('weeks', '2026-12-14'))).toEqual({ period: '2026-12-14', grain: 'weeks', timezone });
		expect(queryFor(periodKey('days', '2026-12-14'))).toEqual({ period: '2026-12-14', grain: 'days', timezone });
	});
	it('knows whether a group is still there, and how many it holds', () => {
		expect(hasGroup(groups(), 'cause/miss')).toBe(true);
		expect(hasGroup(groups(), 'ended/watch')).toBe(false);
		expect(groupTotal(groups(), 'agent/b')).toBe(39);
		expect(periodKey('weeks', '2026-12-14')).not.toContain(':');
	});
});
