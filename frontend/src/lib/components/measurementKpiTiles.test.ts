import { describe, expect, it } from 'vitest';
import { kpiColumnMinPx, kpiGridTemplate } from './measurementKpiTiles';

/**
 * The row's column rule (#3974): a value is a number and its unit and stays on one line, so the row
 * uses fewer columns wherever a column cannot hold the widest value, and a tile never sits alone on
 * a second row. These are the pure decisions the component feeds to the grid; the component itself
 * measures the rendered values' widths and reads the frame's width from its observer.
 */

describe('kpiColumnMinPx', () => {
	it('reserves the widest measured value plus the tile frame and slack', () => {
		// The widths are the rendered ones the component measures, in px.
		const min = kpiColumnMinPx([60, 148.2, 55]);
		expect(min).toBe(Math.ceil(148.2) + 40); // 12px padding + 1px border each side, plus 8px slack
	});

	it('treats no measured value as the tile frame alone', () => {
		expect(kpiColumnMinPx([])).toBeGreaterThan(0); // never zero or negative
	});
});

describe('kpiGridTemplate', () => {
	// Column minimums as the measured rule produces them: the issue's "750.0 min" measured near
	// 148px wide gives ~188; every short value gives ~120.
	const longMin = 188;
	const shortMin = 120;

	it('stacks the tiles below the five-column range, leaving the base rule in charge', () => {
		expect(kpiGridTemplate(719, longMin)).toBeNull();
		expect(kpiGridTemplate(360, longMin)).toBeNull();
	});

	it('uses five columns only while every column holds the widest value', () => {
		// Short values keep the approved five columns once the band is wide enough for them.
		expect(kpiGridTemplate(800, shortMin)).toBe('repeat(5, minmax(0, 1fr))');
		// The issue's data no longer fits five there: three columns (three plus two) hold one line.
		expect(kpiGridTemplate(740, longMin)).toBe('repeat(3, minmax(0, 1fr))');
	});

	it('never leaves one tile alone on a second row: four fitting columns take three, two take one', () => {
		// A frame wide for exactly four equal columns would strand Tokens alone (#3974 revision).
		expect(kpiGridTemplate(900, longMin)).toBe('repeat(3, minmax(0, 1fr))');
		expect(kpiGridTemplate(950, longMin)).toBe('repeat(3, minmax(0, 1fr))');
		// Two equal columns fit but three do not: the base rule's single stacked column takes over.
		expect(kpiGridTemplate(720, 300)).toBe('repeat(1, minmax(0, 1fr))');
	});

	it('never offers more columns than tiles', () => {
		for (const width of [720, 900, 1200, 2000]) {
			const template = kpiGridTemplate(width, shortMin)!;
			const columns = template.startsWith('repeat(4,') ? 5 : template.startsWith('repeat(') ? parseInt(template.slice(7), 10) : 1;
			expect(columns).toBeLessThanOrEqual(5);
		}
	});

	it('keeps the Tokens tile its 270px track once four measure columns and the track both fit', () => {
		expect(kpiGridTemplate(1054, longMin)).toBe('repeat(4, minmax(0, 1fr)) 270px');
		expect(kpiGridTemplate(1200, shortMin)).toBe('repeat(4, minmax(0, 1fr)) 270px');
		// Below the width where the track fits, the equal columns take the row instead.
		expect(kpiGridTemplate(1053, longMin)).toBe('repeat(5, minmax(0, 1fr))');
	});
});
