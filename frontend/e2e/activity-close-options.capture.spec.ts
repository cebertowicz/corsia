import { execSync } from 'node:child_process';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import path from 'node:path';
import { openAppPastLanding } from './support/corsia';

/**
 * Frames for the Activity item's close options: a task's Comment / Won't do / Done row with its
 * comment field, and a decision's Comment beside Answer, at the widths the band is built for.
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
	if (width === 393) await page.locator('[data-activity-row]').filter({ hasText: title }).click();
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
	await page.screenshot({
		path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${head}.png`),
		fullPage: true, animations: 'disabled',
	});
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

/** The comment field open with something typed, then the receipt of sending it. */
async function openField(page: Page, info: TestInfo, prefix: string, width: number, scheme: 'light' | 'dark') {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, taskItem, taskItem.title);
	await page.getByRole('button', { name: 'Comment' }).first().click();
	const field = page.locator('.cmt-field');
	await expect(field).toBeVisible();
	await field.fill('The permit office moved online; renew it there.');
	await capture(page, info, `task-comment-field-${prefix}`);

	// Sending it settles nothing: the band's own line says it went, and Open chat takes Comment's place, focused.
	await page.getByRole('button', { name: 'Send' }).click();
	await expect(page.getByText('Comment sent')).toBeVisible();
	await expect(page.getByRole('button', { name: 'Open chat' })).toBeFocused();
	// The field fades out as Open chat arrives; the frame is the band once it has gone.
	await expect(page.locator('.cmt')).toHaveCount(0);
	expect(await bandLabels(page)).toEqual(['Open chat', 'Won’t do', 'Done']);
	await capture(page, info, `task-comment-sent-${prefix}`);
}

/** A decision's comment field open and empty: its placeholder says a comment is not an answer. */
async function openDecisionField(page: Page, info: TestInfo, prefix: string, width: number, scheme: 'light' | 'dark') {
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
	await openItem(page, width, decisionItem, decisionDetail.title);
	await page.getByRole('button', { name: 'Comment' }).first().click();
	const field = page.locator('.cmt-field');
	await expect(field).toBeFocused();
	await expect(field).toHaveAttribute('placeholder', 'Ask or tell the agent something. This doesn’t answer the decision.');
	// Send is the band's one filled button while the field is up; Answer drops back.
	await expect(page.locator('.rb-actions button', { hasText: 'Answer' })).not.toHaveClass(/primary/);
	await capture(page, info, `decision-comment-field-${prefix}`);
}

test('@surface:attention a task’s close options (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-1440', taskItem, taskItem.title, 1440);
	expect(await bandLabels(page)).toEqual(['Comment', 'Won’t do', 'Done']);
	// The item's own two steps, as the pane's numbered list renders them: the numbers are the list's.
	const steps = page.locator('ol.body.steps li');
	await expect(steps).toHaveCount(2);
	await expect(steps.nth(0)).toHaveText('Find the renewal form on the city site.');
	await expect(steps.nth(1)).toHaveText('Pay the fee and save the receipt.');
});

test('@surface:attention a task’s close options (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393', taskItem, taskItem.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(3);
});

test('@surface:attention a task’s close options (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'task-band-393-dark', taskItem, taskItem.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(3);
});

test('@surface:attention the comment field, open and sent (task 1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '1440', 1440, 'light');
});

test('@surface:attention the comment field, open and sent (task 393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '393', 393, 'light');
});

test('@surface:attention the comment field, open and sent (task 393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openField(page, info, '393-dark', 393, 'dark');
});

test('@surface:attention a decision’s Comment beside Answer (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-1440', decisionItem, decisionDetail.title, 1440);
	expect(await bandLabels(page)).toEqual(['Comment', 'Answer']);
});

test('@surface:attention a decision’s Comment beside Answer (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393', decisionItem, decisionDetail.title, 393);
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
});

test('@surface:attention a decision’s Comment beside Answer (393 dark)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openBand(page, info, 'decision-band-393-dark', decisionItem, decisionDetail.title, 393, 'dark');
	await expect(page.locator('.rb-actions button')).toHaveCount(2);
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

/** The band's own numbers: its width, and how tall it is with the field open and closed. */
async function bandNumbers(page: Page) {
	return page.locator('.rb-dock').evaluate((band) => {
		const box = band.getBoundingClientRect();
		const width = (selector: string) => {
			const found = band.querySelector(selector);
			return found ? Math.round(found.getBoundingClientRect().width) : null;
		};
		const style = getComputedStyle(band);
		const actions = band.querySelector<HTMLElement>('.rb-actions');
		const text = band.querySelector<HTMLElement>('.rb-dock-text');
		const padded = getComputedStyle(band);
		return {
			band: Math.round(box.width), height: Math.round(box.height),
			// What a container query on the band reads: its content box, inside its own padding.
			content: Math.round(band.clientWidth - parseFloat(padded.paddingLeft) - parseFloat(padded.paddingRight)),
			status: width('.rb-dock-q'), name: width('.rb-dock-who'), actions: width('.rb-actions'), field: width('.cmt-field'),
			// What the band is as a container, and what its action row was told to be: the two together say whether
			// the narrow layout is keyed on the band's own width and what it had to work with.
			container: `${style.containerType}/${style.containerName}`,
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
			fieldLine: (() => {
				const node = band.querySelector<HTMLElement>('.cmt-field');
				if (!node) return null;
				const box = getComputedStyle(node);
				return `${Math.round(node.getBoundingClientRect().height)}px lh ${box.lineHeight} min ${box.minHeight} max ${box.maxHeight}`;
			})(),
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
		await page.getByRole('button', { name: 'Comment' }).first().click();
		await page.locator('.cmt-field').fill('The permit office moved online; renew it there.');
		await expectBandControlsInside(page);
		await capture(page, info, `task-comment-field-${width}`);
		await page.getByRole('button', { name: 'Send' }).click();
		await expect(page.locator('.cmt')).toHaveCount(0);
		await expectBandControlsInside(page);
		await capture(page, info, `task-comment-sent-${width}`);
	});

	test(`@surface:attention a decision's band stays inside a narrow pane (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, decisionItem, decisionDetail.title);
		await expectBandControlsInside(page);
		await capture(page, info, `decision-band-${width}`);
	});

	// The band with a long agent name, closed and open, in both themes: the status line's worst case, and the field
	// at the width it really gets in a narrow pane. The numbers say how tall the band is with the field open.
	for (const scheme of ['light', 'dark'] as const) {
		test(`@surface:attention a long agent name in a narrow band (${width} ${scheme})`, async ({ page }, info) => {
			test.skip(info.project.name !== 'chromium-desktop');
			await page.setViewportSize({ width, height: 900 });
			await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
			await openItem(page, width, longNameItem, taskItem.title);
			await capture(page, info, `task-band-long-${width}-${scheme}`);
			const closed = await bandNumbers(page);
			// 900's band is wide enough to hold the three controls on one line at the narrower gap, and that is pinned.
			// 769's and 1100's bands are narrower than the three controls' own 199px, before any gap between them: no
			// gap puts them on one line there, so their frames and numbers say so rather than a green tick pretending.
			if (width === 900) expect(await controlLines(page)).toEqual(['Comment + Won’t do + Done']);
			await page.getByRole('button', { name: 'Comment' }).first().click();
			await page.locator('.cmt-field').fill('The permit office moved online last month, so renew it on the city site.');
			await expectBandControlsInside(page);
			await capture(page, info, `task-comment-field-long-${width}-${scheme}`);
			const open = await bandNumbers(page);
			// With the field up, Cancel and Send keep their own line and the closing controls the line under it.
			if (width === 900) expect(await controlLines(page)).toEqual(['Cancel + Send', 'Won’t do + Done']);
			info.annotations.push({
				type: 'band-numbers',
				description: `${width} ${scheme} long name: closed ${JSON.stringify(closed)}, field open ${JSON.stringify(open)}`,
			});
			console.info('BAND_NUMBERS', JSON.stringify({ width, scheme, name: longNameItem.source.thread_label, closed, open }));
		});
	}
}

/**
 * The same field-open frame on the phone, which is the width the band's own narrow layout was built at: the field
 * grows here too, and the numbers say whether the band is still wider than 22rem, the width the narrow rules read.
 */
for (const scheme of ['light', 'dark'] as const) {
	test(`@surface:attention a long agent name on the phone (${scheme})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width: 393, height: 852 });
		await page.emulateMedia({ colorScheme: scheme, reducedMotion: 'reduce' });
		await openItem(page, 393, longNameItem, taskItem.title);
		await capture(page, info, `task-band-long-393-${scheme}`);
		const closed = await bandNumbers(page);
		await page.getByRole('button', { name: 'Comment' }).first().click();
		await page.locator('.cmt-field').fill('The permit office moved online last month, so renew it on the city site.');
		await expectBandControlsInside(page);
		await capture(page, info, `task-comment-field-long-393-${scheme}`);
		const open = await bandNumbers(page);
		info.annotations.push({
			type: 'band-numbers',
			description: `393 ${scheme} long name: closed ${JSON.stringify(closed)}, field open ${JSON.stringify(open)}`,
		});
		console.info('BAND_NUMBERS', JSON.stringify({ width: 393, scheme, name: longNameItem.source.thread_label, closed, open }));
	});
}

/**
 * The send's own failure line, on screen. The product normally prevents the moment it belongs to: Send is
 * disabled while the socket is down, so the only way to reach it is the socket closing between the press and
 * the send, and closing it for real reloads the page. So the dev server hands back the one module that decides
 * whether the words went with its first line answering no, which is what a closed socket makes it answer. Every
 * other line of the app is its own; nothing is told about this, and the band behaves as it always has.
 */
test('@surface:attention the send’s failure line keeps the words (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await page.route('**/components/activity/activityPress.ts*', async (route) => {
		const response = await route.fetch();
		const body = (await response.text()).replace(
			'if (comment.threadId === null) return null;',
			'return null; if (comment.threadId === null) return null;',
		);
		expect(body, 'the module still holds the line being changed').not.toBe(await response.text());
		await route.fulfill({ response, body });
	});
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
	await openItem(page, 1440, taskItem, taskItem.title);
	await page.getByRole('button', { name: 'Comment' }).first().click();
	await page.locator('.cmt-field').fill('The permit office moved online; renew it there.');
	await page.getByRole('button', { name: 'Send' }).first().click();
	const line = page.locator('.cmt-failure');
	await expect(line).toBeVisible();
	await expect(line).toHaveText('Connection lost before CORSIA could accept this. Your words are still here.');
	await expect(page.locator('.cmt-field')).toHaveValue('The permit office moved online; renew it there.');
	await capture(page, info, 'task-comment-send-failed-1440');
});

test('@surface:attention a decision’s comment field (1440 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openDecisionField(page, info, '1440', 1440, 'light');
});

test('@surface:attention a decision’s comment field (393 light)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await openDecisionField(page, info, '393', 393, 'light');
});
/** The field's own numbers: how tall it is, how much of it is text, and where it is scrolled. */
async function fieldNumbers(page: Page) {
	return page.locator('.cmt-field').evaluate((node) => {
		const box = getComputedStyle(node as HTMLTextAreaElement);
		const field = node as HTMLTextAreaElement;
		return {
			height: Math.round(field.getBoundingClientRect().height), scrollHeight: Math.round(field.scrollHeight),
			clientHeight: Math.round(field.clientHeight), scrollTop: Math.round(field.scrollTop),
			minHeight: box.minHeight, maxHeight: box.maxHeight, lineHeight: box.lineHeight, resize: box.resize,
			lines: Math.round(field.scrollHeight / parseFloat(box.lineHeight)),
			// What the person can read: the first line is in view only while the scroll is at the top.
			firstLineVisible: field.scrollTop < 1,
		};
	});
}

/**
 * Item 1's proof, and the two states the frames above cannot show: the short note in them fits two lines at 900,
 * 1100 and 393, so those are the floor. These are a note that runs past two lines at every width, and one past
 * the six-line cap, where the field stops and scrolls.
 */
const growingNote = 'The permit office moved its renewals online, so the one that expires Friday has to be filed on the city site now, not at the counter.';
const cappedNote = 'The permit office moved its renewals online last month, and the counter it used to take them at is closed for the winter. The renewal that expires on Friday has to be filed on the city site instead, with the plate number and the address the registration carries. Everything else stays the same: the same fee, the same ninety days, and the same sticker on the windscreen when it comes.';

for (const width of [393, 769, 900, 1100]) {
	test(`@surface:attention the band's field grows, then caps (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await openItem(page, width, taskItem, taskItem.title);
		await page.getByRole('button', { name: 'Comment' }).first().click();
		const empty = await fieldNumbers(page);
		await page.locator('.cmt-field').fill(growingNote);
		await capture(page, info, `task-comment-grows-${width}`);
		const grew = await fieldNumbers(page);
		await page.locator('.cmt-field').fill(cappedNote);
		await capture(page, info, `task-comment-cap-${width}`);
		const capped = await fieldNumbers(page);
		// The field is its own text's height between the floor and the cap, and no taller than the cap past it.
		expect(grew.height).toBeGreaterThan(empty.height);
		expect(capped.height).toBe(Math.round(parseFloat(capped.maxHeight)));
		expect(capped.scrollHeight).toBeGreaterThan(capped.clientHeight);
		console.info('FIELD_NUMBERS', JSON.stringify({ width, empty, grew, capped }));
		info.annotations.push({
			type: 'field-numbers',
			description: `${width}: empty ${JSON.stringify(empty)}, growing ${JSON.stringify(grew)}, capped ${JSON.stringify(capped)}`,
		});
	});
}
