import { describe, expect, it } from 'vitest';
import { splitEnd, splitUsername, usedAgo } from './savedLogins';

describe('login name splitting', () => {
	it('keeps the approved 14-character end for long site and non-address names', () => {
		expect(splitEnd('12345678901234')).toEqual({ head: '12345678901234', tail: '' });
		expect(splitEnd('123456789012345')).toEqual({ head: '1', tail: '23456789012345' });
		expect(splitUsername('123456789012345')).toEqual(splitEnd('123456789012345'));
	});

	it('retains the entire address domain even when it is long', () => {
		const domain = '@login.sso.eng.platform.internal.emea.corp.bigcompany.example.com';
		expect(splitUsername(`person${domain}`)).toEqual({ head: 'person', tail: domain });
	});
});

describe('usedAgo', () => {
	const now = Date.UTC(2026, 0, 2);
	it.each([
		[59_999, 'Used just now'],
		[60_000, 'Used 1 minute ago'],
		[59 * 60_000, 'Used 59 minutes ago'],
		[60 * 60_000, 'Used 1 hour ago'],
		[90 * 60_000, 'Used 1 hour ago'],
		[(23 * 60 + 40) * 60_000, 'Used 23 hours ago'],
		[24 * 60 * 60_000, 'Used 1 day ago'],
		[36 * 60 * 60_000, 'Used 1 day ago'],
		[48 * 60 * 60_000, 'Used 2 days ago'],
	])('floors elapsed time %i ms', (elapsed, expected) => {
		expect(usedAgo(new Date(now - elapsed).toISOString(), now)).toBe(expected);
	});
});
