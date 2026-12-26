import { describe, expect, it } from 'vitest';
import type { ActivityPlaceReason, ActivityQueueItem } from '$lib/api/activityQueue';
import { activityItem } from '$lib/__tests__/fixtures/attentionQueue';
import { paneLine } from './activityItems';
import { choiceDay, dayWord, dueMark, moveFor, nextChangeDelay, reasonLine, setAsideToast, todayIn, whyHere } from './activityPlace';
import { zoneToSend } from './activityPlacing.svelte';

// Thursday, Dec 17 2026 in the person's day.
const TODAY = '2026-12-17';
const row = (place_reason: ActivityPlaceReason | null, overdue_days: number | null = null, later = true): ActivityQueueItem =>
	activityItem({ key: 'task:a', kind: 'task', place: later ? 'later' : 'today', place_reason, overdue_days });

describe('the person’s day', () => {
	it('is the day in the stored zone on the server’s clock, not this device’s', () => {
		// 06:30 UTC on Dec 18 is still Dec 17 in Los Angeles and already Dec 18 in Tokyo.
		const at = Date.parse('2026-12-18T06:30:00Z');
		expect(todayIn({ zone: 'America/Los_Angeles', skewMs: 0 }, at)).toBe('2026-12-17');
		expect(todayIn({ zone: 'Asia/Tokyo', skewMs: 0 }, at)).toBe('2026-12-18');
		// This device runs two hours slow: the server's clock says it is 08:30 UTC.
		expect(todayIn({ zone: 'UTC', skewMs: 2 * 3_600_000 }, Date.parse('2026-12-17T22:30:00Z'))).toBe('2026-12-18');
	});
	it('falls back to this browser’s zone when the stored one is unknown', () => {
		expect(todayIn({ zone: 'Mars/Base', skewMs: 0 }, Date.parse('2026-12-17T12:00:00Z'))).toMatch(/^2026-12-1[78]$/);
	});
	it('words a day as the plan does', () => {
		expect(dayWord('2026-12-17', TODAY)).toBe('today');
		expect(dayWord('2026-12-18', TODAY)).toBe('tomorrow');
		expect(dayWord('2026-12-21', TODAY)).toBe('Monday');
		expect(dayWord('2026-12-30', TODAY)).toMatch(/Dec 30/);
		expect(dayWord('2027-01-04', TODAY)).toMatch(/2027/);
	});
});

describe('a row’s reason and due mark', () => {
	it('says who set a Later item aside, in every form', () => {
		expect(reasonLine(row({ by: 'person', reason: 'set_aside' }), TODAY)).toBe('Set aside by you');
		expect(reasonLine(row({ by: 'person', reason: 'until', date: '2026-12-18' }), TODAY)).toBe('Set aside by you until tomorrow');
		expect(reasonLine(row({ by: 'asker', reason: 'due', date: '2026-12-21' }), TODAY)).toBe('Due Monday');
		expect(reasonLine(row({ by: 'agent', reason: 'agent_later', note: 'Ecosystem' }), TODAY)).toBe('Set aside by Ecosystem');
		expect(reasonLine(row({ by: 'agent', reason: 'agent_later', note: 'Ecosystem: waits on the release' }), TODAY))
			.toBe('Set aside by Ecosystem: waits on the release');
		expect(reasonLine(row({ by: 'lead', reason: 'set_aside', note: 'Lower than the release items.', name: 'CORSIA Conductor' }), TODAY))
			.toBe('Set aside by CORSIA Conductor: Lower than the release items.');
		expect(reasonLine(row({ by: 'lead', reason: 'set_aside', note: 'Waits on the logo', name: 'CORSIA Conductor', date: '2026-12-21' }), TODAY))
			.toBe('Set aside by CORSIA Conductor until Monday: Waits on the logo');
		// A long name gives up its middle words, never the day or the reason.
		const name = 'Harbor Bakery Operations and Wholesale Coordination Lead';
		expect(reasonLine(row({ by: 'lead', reason: 'lead_later', name, date: '2026-12-21', note: 'Waits on the logo' }), TODAY))
			.toBe('Set aside by Harbor Bakery … Lead until Monday: Waits on the logo');
		expect(reasonLine(row({ by: 'agent', reason: 'agent_later', note: `${name}: waits on the release` }), TODAY))
			.toBe('Set aside by Harbor Bakery … Lead: waits on the release');
		expect(reasonLine(row(null), TODAY)).toBe('Set aside');
	});
	it('says on an open Today row who brought it forward, and otherwise why it is ranked there', () => {
		const forward = row({ by: 'lead', reason: 'pulled_up', note: 'Holds up the release', name: 'CORSIA Conductor' }, null, false);
		const rank = { position: 1, reason: 'Blocks the build' } as never;
		expect(whyHere(forward)).toBe('Brought forward by CORSIA Conductor: Holds up the release');
		expect(whyHere({ ...forward, rank })).toBe('Brought forward by CORSIA Conductor: Holds up the release');
		expect(whyHere({ ...row(null, null, false), rank })).toBe('Why it’s here: Blocks the build');
		expect(whyHere(row(null, null, false))).toBe('Not ranked yet');
	});
	it('marks an asker’s due day once it has come, in either section, and nothing else', () => {
		expect(dueMark(row({ by: 'asker', reason: 'due', date: TODAY }, 0, false))).toBe('Due today');
		expect(dueMark(row({ by: 'asker', reason: 'overdue', date: '2026-12-16' }, 1, false))).toBe('Overdue 1 day');
		expect(dueMark(row({ by: 'asker', reason: 'overdue', date: '2026-12-14' }, 3, false))).toBe('Overdue 3 days');
		// Set aside after it was due: still marked, in Later.
		expect(dueMark(row({ by: 'person', reason: 'set_aside' }, 3))).toBe('Overdue 3 days');
		expect(dueMark(row({ by: 'asker', reason: 'due', date: '2026-12-21' }))).toBeNull();
		expect(dueMark(row({ by: 'person', reason: 'back_today', date: TODAY }, null, false))).toBeNull();
	});
});

describe('the set-aside menu', () => {
	it('sends each choice as the route’s place and day', () => {
		expect(moveFor('later', TODAY)).toEqual({ place: 'later', stays: false });
		expect(moveFor('tomorrow', TODAY)).toEqual({ place: 'later', until: '2026-12-18', stays: false });
		expect(moveFor('next-week', TODAY)).toEqual({ place: 'later', until: '2026-12-21', stays: false });
		expect(moveFor('next-week', '2026-12-20')).toEqual({ place: 'later', until: '2026-12-21', stays: false }); // a Sunday
		expect(moveFor('next-week', '2026-12-21')).toEqual({ place: 'later', until: '2026-12-28', stays: false }); // a Monday
		expect(moveFor('today', TODAY)).toEqual({ place: 'today', stays: false });
		expect(moveFor({ day: '2027-01-08' }, TODAY)).toEqual({ place: 'later', until: '2027-01-08', stays: false });
	});
	it('keeps a picked day that is today or past in Today, and says so', () => {
		expect(moveFor({ day: TODAY }, TODAY)).toEqual({ place: 'later', until: TODAY, stays: true });
		expect(moveFor({ day: '2025-12-20' }, TODAY).stays).toBe(true);
		expect(setAsideToast({ day: '2025-12-20' }, TODAY)).toBe('That day has passed, so it stays in Today');
		expect(setAsideToast({ day: TODAY }, TODAY)).toBe('That day has passed, so it stays in Today');
	});
	it('confirms where the item went in the menu’s own words', () => {
		expect(setAsideToast('tomorrow', TODAY)).toBe('Set aside until tomorrow');
		expect(setAsideToast('next-week', TODAY)).toBe('Set aside until Monday');
		expect(setAsideToast('later', TODAY)).toBe('Set aside');
		expect(setAsideToast('today', TODAY)).toBe('Back to Today');
	});
	it('dates Tomorrow and Next week beside them', () => {
		expect(choiceDay('tomorrow', TODAY)).toMatch(/Fri.*Dec.*18/);
		expect(choiceDay('next-week', TODAY)).toMatch(/Mon.*Dec.*21/);
	});
});

describe('Today empty', () => {
	it('says nothing needs you today while Later still holds items', () => {
		expect(paneLine('tasks', 3, 0)).toBe('Nothing needs you today.');
		expect(paneLine('tasks', 0, 0)).toBe('Nothing needs you.');
		expect(paneLine('tasks', 3, 1)).toBe('Select a task to open it.');
	});
});

describe('reading again', () => {
	it('waits until a second past the next change, on the server’s clock', () => {
		const now = Date.parse('2026-12-17T20:00:00Z');
		expect(nextChangeDelay('2026-12-18T08:00:00Z', { zone: null, skewMs: 0 }, now)).toBe(12 * 3_600_000 + 1_000);
		expect(nextChangeDelay('2026-12-18T08:00:00Z', { zone: null, skewMs: 3_600_000 }, now)).toBe(11 * 3_600_000 + 1_000);
		expect(nextChangeDelay('2026-12-17T08:00:00Z', { zone: null, skewMs: 0 }, now)).toBe(1_000);
		expect(nextChangeDelay(null, { zone: null, skewMs: 0 }, now)).toBeNull();
	});
});

describe('the time zone write', () => {
	const trusted = { isTrusted: true };
	it('sends this browser’s zone only on the person’s own input in a visible window, once per difference', () => {
		expect(zoneToSend(trusted, true, 'America/Los_Angeles', 'Asia/Tokyo', null)).toBe('Asia/Tokyo');
		expect(zoneToSend({ isTrusted: false }, true, 'America/Los_Angeles', 'Asia/Tokyo', null)).toBeNull();
		expect(zoneToSend(trusted, false, 'America/Los_Angeles', 'Asia/Tokyo', null)).toBeNull();
		expect(zoneToSend(trusted, true, 'Asia/Tokyo', 'Asia/Tokyo', null)).toBeNull();
		expect(zoneToSend(trusted, true, null, 'Asia/Tokyo', null)).toBeNull();
		expect(zoneToSend(trusted, true, 'America/Los_Angeles', 'Asia/Tokyo', 'Asia/Tokyo|America/Los_Angeles')).toBeNull();
	});
});
