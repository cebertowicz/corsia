import { describe, expect, it } from 'vitest';
import { createHeaderInset } from './headerInset.svelte';

describe('createHeaderInset', () => {
	it('gives the header the width the view in front published, and none once that view has gone', () => {
		const inset = createHeaderInset();
		const leave = inset.publish(520);
		expect(inset.width).toBe(520);
		leave();
		expect(inset.width).toBeNull();
	});

	it('keeps the next view\'s width when the one before finishes leaving after it, the same width included', () => {
		const inset = createHeaderInset();
		for (const next of [640, 520]) {
			const leaveActivity = inset.publish(520);
			const leaveChat = inset.publish(next);
			leaveActivity();
			expect(inset.width).toBe(next);
			leaveChat();
			expect(inset.width).toBeNull();
		}
	});
});
