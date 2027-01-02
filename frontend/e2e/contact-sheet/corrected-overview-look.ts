import type { Page } from '@playwright/test';
import type { openState } from './corrected-mistakes';

// What the overview's proof reads: where everything in the section is, on every frame.

export type Step = (name: string, state: string, run: (page: Page, seen: string[], drop: Awaited<ReturnType<typeof openState>>) => Promise<void>, reduced?: boolean) => Promise<void>;
/** One frame: the top of each table row, the right edge of each count, the control, the heights of the parts, and where the next section, the chart's heading and the table are in the window. */
export type Look = { rows: number[]; counts: number[]; control: number[]; heights: number[]; trendHeight: number; below: number; places: number[] };

/** Reads every frame while `press` runs, then until the page has had time to settle. */
export async function watch(page: Page, press: () => Promise<unknown>, ms = 900): Promise<Look[]> {
	await page.evaluate(() => {
		const looks: unknown[] = [];
		const store = window as unknown as { looks: unknown[]; watching: boolean };
		store.looks = looks; store.watching = true;
		const box = document.querySelector<HTMLElement>('.measurement-scroller')!;
		const root = document.querySelector<HTMLElement>('[data-testid="measurement-corrected-mistakes"]')!;
		// Heights in the page, not on the screen, so a scroll is not read as a move.
		const y = (el: Element) => Math.round(el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop);
		const look = () => {
			const table = root.querySelector('[data-testid="corrected-overview"]');
			const rows = [...table?.querySelectorAll('tr:not(.holder)') ?? []];
			const control = table?.querySelector('.segmented');
			looks.push({
				rows: rows.map(y),
				counts: rows.flatMap((row) => [...row.querySelectorAll('button.count')].map((el) => Math.round(el.getBoundingClientRect().right))),
				control: control ? [Math.round(control.getBoundingClientRect().left), y(control)] : [],
				heights: [table, root.querySelector('[data-testid="corrected-trend"]'), root].map((el) => Math.round(el?.getBoundingClientRect().height ?? 0)),
				trendHeight: Math.round(root.querySelector('.trend-shell')?.getBoundingClientRect().height ?? 0),
				below: root.nextElementSibling ? y(root.nextElementSibling) - y(root) : 0,
				places: [root.nextElementSibling, root.querySelector('.trend h4'), table].map((el) => Math.round((el?.getBoundingClientRect().top ?? 0) * 10) / 10),
			});
			// After the frame is painted: a height that only lasts until the chart has read its width is never seen.
			if (store.watching) requestAnimationFrame(() => setTimeout(look));
		};
		look();
	});
	await press();
	await page.waitForTimeout(ms);
	return page.evaluate(() => {
		const store = window as unknown as { looks: Look[]; watching: boolean };
		store.watching = false;
		return store.looks;
	});
}

/** The different values one number took, in the order drawn. */
export const path = (looks: Look[], of: (look: Look) => number) => looks.map(of).filter((value, index, all) => value !== all[index - 1]);
export const spread = (values: number[]) => values.length ? Math.max(...values) - Math.min(...values) : 0;
