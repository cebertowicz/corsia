import { describe, expect, it } from 'vitest';
import { usedAgo } from './savedLogins';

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
