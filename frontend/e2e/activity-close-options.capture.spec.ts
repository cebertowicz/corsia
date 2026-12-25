import { execSync } from 'node:child_process';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import path from 'node:path';
import { openAppPastLanding } from './support/corsia';
import { routeLiveSocket } from './support/liveDocument';
import { mainColumnAtRest } from './support/phoneColumn';

/**
 * Frames for the Activity item's close options: a task's Won't do / Done row, and a decision's
 * Answer, at the widths the band is built for.
 *
 * Every frame is stamped with the head it was captured on, in its name and checked on screen: the
 * tree must be clean, so the build's own stamp carries no dirty mark and agrees with the name.
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const raised = '2026-12-16T10:00:00Z';
const taskItem = {
	key: 'task:permit', external_id: 'node-permit', renderer: 'task', kind: 'task', title: 'Renew the parking permit',
	raised_at: raised, source, open: null, rank: null,
	detail: {
		plan_id: 'plan-1', node_id: 'node-permit', revision: 3,
		description: '1. Find the renewal form on the city site.\n2. Pay the fee and save the receipt.',
	},
};
const decisionDetail = {
	id: 'decision-1', plan_id: 'plan-1', node_id: 'node-decision', source_node_id: 'node-source', thread_id: 'child',
	title: 'Where should decision state live?', context: 'Choose one canonical home.', tradeoff: 'A table adds another row.',
	pick: 'one', recommendation: 'B', rationale: 'Reuse the existing identity.',
	options: [{ id: 'A', label: 'Add a table', detail: 'Adds one table.' }, { id: 'B', label: 'Reuse the identity', detail: 'No schema change.' }],
	other_enabled: true, order_key: 0, revision: 3, raised_at: raised, source,
};
const decisionItem = {
	key: 'decision:one', external_id: 'decision-1', renderer: 'decision', kind: 'decision', title: decisionDetail.title,
	raised_at: raised, source, open: null, rank: null, detail: decisionDetail,
};

async function openItem(page: Page, width: number, item: typeof taskItem, title: string) {
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({ json: { count: 1, items: [item], ranker: null, notifications: { count: 0, items: [] } } });
	});
	await openAppPastLanding(page);
	if (width === 393) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	if (width === 393) {
		await mainColumnAtRest(page);
		await page.locator('[data-activity-row]').filter({ hasText: title }).click();
	}
	await expect(page.getByRole('heading', { name: title })).toBeVisible();
}

/**
 * The frame, named with the head it was taken on. The checkout must be clean first: the app's own
 * stamp is read from git at serve time, and a dirty tree marks it, which would make the name a lie.
 */
async function capture(page: Page, info: TestInfo, name: string) {
	expect(
		execSync('git status --porcelain', { encoding: 'utf8' }).trim(),
		'the checkout is clean, so the build stamp carries no dirty mark',
	).toBe('');
	// What the person's own screen says about the code in front of it: this head, both halves, unmarked.
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).toContainText(`f ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	expect(await page.locator('.app').evaluate((app) => app.scrollLeft), 'the shell is not scrolled sideways').toBe(0);
	await expectNoStrandedDot(page, info, name);
	await page.screenshot({
		path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${head}.png`),
		fullPage: true, animations: 'disabled',
	});
}

/**
 * The band's resting line, measured: the dot between the name and the question is drawn only when the question
 * follows the name on one line. A question that took the next line leaves no dot behind the name and leads with none.
 */
async function expectNoStrandedDot(page: Page, info: TestInfo, name: string) {
	const line = await page.locator('.rb-dock .rb-dock-text').first().evaluate((text) => {
		const by = text.querySelector<HTMLElement>('.rb-dock-by')!;
		const q = text.querySelector<HTMLElement>('.rb-dock-q')!;
		const edge = (value: number) => Math.round(value * 10) / 10;
		const lineHeight = parseFloat(getComputedStyle(q).lineHeight);
		const sep = parseFloat(getComputedStyle(q).paddingLeft);
		const box = text.getBoundingClientRect(), who = by.getBoundingClientRect(), status = q.getBoundingClientRect();
		const named = getComputedStyle(by).display !== 'none';
		return {
			open: !!text.closest('.rb-dock')?.classList.contains('open'), named, sep: edge(sep),
			oneLine: named && Math.abs(who.top - status.top) < lineHeight / 2,
			// The dot is drawn in the question's first `sep` px, and the line is clipped that far in from its start.
			dotShown: sep > 0 && status.left + 0.5 >= box.left + sep,
			nameRight: edge(who.right), dotLeft: edge(status.left), lineStart: edge(box.left + sep),
			statusLines: Math.round(status.height / lineHeight), sideSeparator: getComputedStyle(text.querySelector('.rb-dock-sep')!).display,
		};
	});
	console.info('RESTING_LINE', JSON.stringify({ frame: name, ...line }));
	info.annotations.push({ type: 'resting-line', description: `${name}: ${JSON.stringify(line)}` });
	if (line.open) return;
	expect(line.sideSeparator, 'the dot is the question’s own; no second one is drawn').toBe('none');
	expect(line.dotShown, 'a dot shows exactly when the question follows the name on one line').toBe(line.oneLine);
	if (line.oneLine) expect(line.dotLeft, 'the dot starts where the name ends').toBeGreaterThanOrEqual(line.nameRight - 0.5);
}

/** The band's own controls, in order. A button's text carries the whitespace Svelte keeps around it. */
async function bandLabels(page: Page) {
	return (await page.locator('.rb-actions button').allTextContents()).map((text) => text.trim());
}

async function openBand(
	page: Page, info: TestInfo, name: string, item: typeof taskItem, title: string,
	width: number, scheme: 'light' | 'dark' = 'light',
) {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, item, title);
	await capture(page, info, name);
}

test('@surface:attention a task’s close options (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-1440', taskItem, taskItem.title, 1440);
	expect(await bandLabels(page)).toEqual(['Won’t do', 'Done']);
	// The item's own two steps, as the pane's numbered list renders them: the numbers are the list's.
	const steps = page.locator('ol.body.steps li');
	await expect(steps).toHaveCount(2);
	await expect(steps.nth(0)).toHaveText('Find the renewal form on the city site.');
	await expect(steps.nth(1)).toHaveText('Pay the fee and save the receipt.');
});

test('@surface:attention a task’s close options (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393', taskItem, taskItem.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
});

test('@surface:attention a task’s close options (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393-dark', taskItem, taskItem.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
});

test('@surface:attention a decision’s band (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-1440', decisionItem, decisionDetail.title, 1440);
	expect(await bandLabels(page)).toEqual(['Answer']);
});

test('@surface:attention a decision’s band (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393', decisionItem, decisionDetail.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(1);
});

test('@surface:attention a decision’s band (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393-dark', decisionItem, decisionDetail.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(1);
});

/** Every control in the band lies inside the band and the window: none pushed past an edge. */
async function expectBandControlsInside(page: Page) {
	const band = await page.locator('.rb-dock').boundingBox();
	const width = page.viewportSize()?.width ?? 0;
	expect(band, 'the band is on screen').not.toBeNull();
	for (const button of await page.locator('.rb-dock button:visible').all()) {
		const box = await button.boundingBox();
		const name = (await button.textContent())?.trim();
		expect(box, `${name} is on screen`).not.toBeNull();
		expect(box!.x, `${name} starts inside the band`).toBeGreaterThanOrEqual(band!.x - 0.5);
		expect(box!.x + box!.width, `${name} ends inside the band`).toBeLessThanOrEqual(band!.x + band!.width + 0.5);
		expect(box!.x + box!.width, `${name} ends inside the window`).toBeLessThanOrEqual(width + 0.5);
	}
}

/** How many lines the band's controls sit on, each named: "one row" is then a number, not a look at a picture. */
async function controlLines(page: Page) {
	return page.locator('.rb-dock .rb-actions button:visible').evaluateAll((nodes) => {
		const byTop = new Map<number, string[]>();
		for (const node of nodes) {
			const top = Math.round(node.getBoundingClientRect().top);
			byTop.set(top, [...(byTop.get(top) ?? []), (node.textContent ?? '').trim()]);
		}
		return [...byTop.entries()].sort((a, b) => a[0] - b[0]).map(([top, names]) => names.join(' + '));
	});
}

/** The band's own numbers: its width, and how tall it is with its controls on it. */
async function bandNumbers(page: Page) {
	return page.locator('.rb-dock').evaluate((band) => {
		const box = band.getBoundingClientRect();
		const width = (selector: string) => {
			const found = band.querySelector(selector);
			return found ? Math.round(found.getBoundingClientRect().width) : null;
		};
		const actions = band.querySelector<HTMLElement>('.rb-actions');
		const text = band.querySelector<HTMLElement>('.rb-dock-text');
		return {
			band: Math.round(box.width), height: Math.round(box.height),
			status: width('.rb-dock-q'), name: width('.rb-dock-who'), actions: width('.rb-actions'),
			// What its action row was told to be: what it had to work with, and the gap that keeps one row.
			actionsFlex: actions ? getComputedStyle(actions).flex : null,
			actionsGap: actions ? getComputedStyle(actions).columnGap : null,
			// Which line each control sits on, so "one row" is a number and not a look at a picture.
			lines: (() => {
				const byTop = new Map<number, string[]>();
				for (const node of band.querySelectorAll<HTMLElement>('.rb-actions button')) {
					const top = Math.round(node.getBoundingClientRect().top);
					byTop.set(top, [...(byTop.get(top) ?? []), node.textContent?.trim().slice(0, 12) ?? node.className]);
				}
				return [...byTop.entries()].sort((a, b) => a[0] - b[0]).map(([top, names]) => `${top}: ${names.join(' + ')}`);
			})(),
			// Each control's own width and the row's own content width, so the gap that keeps them on one row is
			// arithmetic and not a guess.
			row: actions ? Math.round(actions.clientWidth) : null,
			controls: [...band.querySelectorAll<HTMLElement>('.rb-actions button')]
				.map((node) => `${node.textContent?.trim().slice(0, 12) ?? node.className}:${Math.round(node.getBoundingClientRect().width)}`),
			statusLines: text
				? Math.round(text.getBoundingClientRect().height / parseFloat(getComputedStyle(text).lineHeight))
				: null,
		};
	});
}

/** The task with an agent name long enough to be the worst case for the band's status line. */
const longNameItem = { ...taskItem, source: { ...source, thread_label: 'North Trailhead Volunteer Coordination and Scheduling Assistant' } };

// Widths where the item pane is narrow: just above the phone breakpoint, beside the list, and with the Workspace panel open.
for (const width of [769, 900, 1100]) {
	test(`@surface:attention the band's controls stay inside a narrow pane (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, taskItem, taskItem.title);
		await expectBandControlsInside(page);
		await capture(page, info, `task-band-${width}`);
	});

	test(`@surface:attention a decision's band stays inside a narrow pane (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, decisionItem, decisionDetail.title);
		await expectBandControlsInside(page);
		await capture(page, info, `decision-band-${width}`);
	});

	// The band with a long agent name, in both themes: the status line's worst case. The numbers say how tall the
	// band is and which line its controls sit on.
	for (const scheme of ['light', 'dark'] as const) {
		test(`@surface:attention a long agent name in a narrow band (${width} ${scheme})`, async ({ page }, info) => {
			test.skip(info.project.name !== 'chromium-desktop');
			await page.setViewportSize({ width, height: 900 });
			await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
			await openItem(page, width, longNameItem, taskItem.title);
			await capture(page, info, `task-band-long-${width}-${scheme}`);
			const closed = await bandNumbers(page);
			// Each close is as wide as Try again at rest too, so a failed press cannot move the other one. With that
			// width 769's and 1100's bands are far too narrow for both on one line: they stack, and that is pinned.
			// 900's band (300 px) is a few px short of one line, too close to pin across font renderers: its frame and
			// numbers say what it does, and activity-close-states.capture.spec.ts pins the row well clear of that point
			// on both sides (stacked at 884, one row at 925) and that no width near it moves a close when a press fails.
			if (width !== 900) expect(await controlLines(page)).toEqual(['Won’t do', 'Done']);
			info.annotations.push({
				type: 'band-numbers',
				description: `${width} ${scheme} long name: closed ${JSON.stringify(closed)}`,
			});
			console.info('BAND_NUMBERS', JSON.stringify({ width, scheme, name: longNameItem.source.thread_label, closed }));
		});
	}
}

/**
 * With the connection down both closes wait, and the band says why. The line comes and goes above them, so neither
 * close moves: stacked, a pair that dropped as the connection came back would put Won't do under a press meant for Done.
 */
for (const width of [1440, 1100, 900, 393]) {
	test(`@surface:attention a task's band says why its closes are paused offline (${width})`, async ({ page, context }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		const link = await routeLiveSocket(context);
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, taskItem, taskItem.title);
		const band = page.locator('.rb-dock');
		const line = band.getByText('Closing this task is paused until this reconnects.');
		await expect(line).toHaveCount(0);
		const places = () => band.locator('.rb-actions button').evaluateAll((buttons) => buttons.map((button) => {
			const box = button.getBoundingClientRect();
			return { name: button.textContent?.trim(), left: Math.round(box.left), top: Math.round(box.top), bottom: Math.round(box.bottom) };
		}));
		const before = await places();
		await link.cut();
		await expect(line).toBeVisible();
		const lineHeight = await line.evaluate((text) => Math.round(text.getBoundingClientRect().height));
		console.info('OFFLINE_CLOSES', JSON.stringify({ width, before, offline: await places(), lineHeight }));
		expect(await places(), 'neither close moves as the line arrives').toEqual(before);
		for (const name of ['Won’t do', 'Done']) await expect(band.getByRole('button', { name })).toBeDisabled();
		await expectBandControlsInside(page);
		await capture(page, info, `task-band-offline-${width}`);
		link.restore();
		await expect(line).toHaveCount(0, { timeout: 45_000 });
		for (const name of ['Won’t do', 'Done']) await expect(band.getByRole('button', { name })).toBeEnabled();
		expect(await places(), 'nor as it leaves').toEqual(before);
	});
}

/** The same band on the phone, at the width the app's own phone layout is built at. */
for (const scheme of ['light', 'dark'] as const) {
	test(`@surface:attention a long agent name on the phone (${scheme})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width: 393, height: 852 });
		await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
		await openItem(page, 393, longNameItem, taskItem.title);
		await capture(page, info, `task-band-long-393-${scheme}`);
		const closed = await bandNumbers(page);
		info.annotations.push({
			type: 'band-numbers',
			description: `393 ${scheme} long name: closed ${JSON.stringify(closed)}`,
		});
		console.info('BAND_NUMBERS', JSON.stringify({ width: 393, scheme, name: longNameItem.source.thread_label, closed }));
	});
}
