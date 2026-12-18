import { afterEach, describe, expect, it, vi } from 'vitest';
import { minuteClock, tickingClock } from '$lib/time';

// A wall-clock moment set on the fake clock, so the ticks read exactly.
const NOW = new Date(2026, 8, 25, 10, 0);
const stop: Array<() => void> = [];
const collect = <T>(store: { subscribe(run: (value: T) => void): () => void }): T[] => {
	const seen: T[] = [];
	stop.push(store.subscribe((value) => seen.push(value)));
	return seen;
};

afterEach(() => {
	while (stop.length) stop.pop()?.();
	vi.useRealTimers();
});

describe('the shared ticking clock', () => {
	it('hands every caller of the same interval the one store', () => {
		vi.useFakeTimers();
		expect(tickingClock(5_000)).toBe(tickingClock(5_000));
		expect(tickingClock(60_000)).not.toBe(tickingClock(5_000));
	});

	it('reads now when a reader arrives, and again after its interval', () => {
		vi.useFakeTimers();
		vi.setSystemTime(NOW);
		const seen = collect<number>(tickingClock(15_000));
		expect(seen).toEqual([NOW.getTime()]);
		vi.advanceTimersByTime(15_000);
		expect(seen).toEqual([NOW.getTime(), NOW.getTime() + 15_000]);
	});

	it('stops ticking once the last reader leaves', () => {
		vi.useFakeTimers();
		const clock = tickingClock(15_000);
		const first = clock.subscribe(() => {});
		expect(vi.getTimerCount()).toBe(1);
		const second = clock.subscribe(() => {});
		expect(vi.getTimerCount()).toBe(1);
		first();
		expect(vi.getTimerCount()).toBe(1);
		second();
		expect(vi.getTimerCount()).toBe(0);
	});

	it('still gives minuteClock a Date', () => {
		vi.useFakeTimers();
		vi.setSystemTime(NOW);
		const seen = collect<Date>(minuteClock);
		expect(seen[0]).toBeInstanceOf(Date);
		expect(seen[0].getTime()).toBe(NOW.getTime());
	});
});