import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import { createThread, openAppPastLanding } from './support/corsia';
import { mainColumnAtRest } from './support/phoneColumn';

/**
 * Frames for the states a task's two closes pass through in Activity: pending on the button that was pressed, a
 * failed press and its retry, the two tap areas on a touch screen, where keyboard focus lands on a phone, and the
 * band beside a browser. Each frame is named with the head it was captured on, from a clean checkout, as the
 * band's own frames are (`activity-close-options.capture.spec.ts`).
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
const source = { thread_id: 'child', thread_label: 'Reviewer', project_id: null, project_label: null, parent_reviewed: true };
const titles = ['Renew the parking permit', 'Book the porta-potty'];
// Each task has steps of its own, so a frame of the task that opens after a close shows its body changed with its title.
const reference = 'K7Q2MX';
const steps = ['1. Find the renewal form on the city site.\n2. Pay the fee and save the receipt.', '1. Call the rental company.\n2. Ask for delivery to the trailhead on Saturday.'];
const tasks = titles.map((title, index) => ({
	key: `task:${index}`, external_id: `node-${index}`, renderer: 'task', kind: 'task', title,
	raised_at: '2026-12-16T10:00:00Z', source, open: null, rank: null,
	detail: {
		plan_id: 'plan-1', node_id: `node-${index}`, revision: 3, description: steps[index],
	} as { plan_id: string; node_id: string; revision: number; description: string; browser_thread_id?: string },
}));

/**
 * The queue and the settle, answered here: the mock instance holds no such plan. `gate` holds a settle open. `fail`
 * is the server's own failure, which comes with a reference (`reference`, which a case may change between presses);
 * `'reset'` drops the connection, which comes with none.
 */
async function serve(page: Page, items = [...tasks]) {
	const state = { fail: false as boolean | 'reset', gate: null as Promise<void> | null, reference };
	let remaining = items;
	await page.route('**/api/attention/queue**', async (route) => {
		if (!route.request().url().includes('view=activity')) return route.fallback();
		await route.fulfill({ json: { count: remaining.length, items: remaining, ranker: null, notifications: { count: 0, items: [] } } });
	});
	await page.route('**/api/plans/*/mutations**', async (route) => {
		const body = route.request().postDataJSON() as { params?: { node_id?: string } };
		if (state.gate) await state.gate;
		if (state.fail === 'reset') return route.abort('connectionreset');
		// What the server answers a failure of its own with: the generic line and the reference it logged it under.
		if (state.fail) return route.fulfill({ status: 500, json: { detail: 'Something went wrong in CORSIA. Try again.', reference: state.reference } });
		remaining = remaining.filter((item) => item.detail.node_id !== body?.params?.node_id);
		await route.fulfill({ json: { ok: true } });
	});
	return state;
}

async function open(page: Page, phone: boolean) {
	await openAppPastLanding(page);
	if (phone) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByRole('navigation', { name: 'Global' }).getByRole('button', { name: 'Activity' }).click();
	if (phone) {
		await mainColumnAtRest(page);
		await page.locator('[data-activity-row]').first().click();
	}
	await expect(close(page, 'Done')).toBeVisible();
}

/** Where the two closes sit: a pressed one must keep its size, and the other its place, while the press is pending. */
async function closeBoxes(page: Page) {
	return page.locator('.rb-actions.closes button').evaluateAll((buttons) => buttons.map((button) => {
		const box = button.getBoundingClientRect();
		const edge = (value: number) => Math.round(value * 100) / 100;
		return { left: edge(box.left), right: edge(box.right), width: edge(box.width), height: edge(box.height) };
	}));
}

const close = (page: Page, name: string) => page.locator('.rb-actions').getByRole('button', { name, exact: true });

/** A reading lasts until this many frames are drawn as well as its time: a busy machine draws few in a fixed time. */
const DRAWN_AT_LEAST = 12;

/**
 * The band on every frame drawn for `ms` after the close named `press` is pressed (no press: the band now). Each
 * frame reads the band's top edge and, for each close, its left edge, its width and how far it sits below that top,
 * so a close that moves sideways, changes size or changes row shows up whether or not the band is growing. `fades`
 * is every opacity animation started on a drawn reference after the press (`0>1 120ms` is one fading in).
 */
async function bandFrames(page: Page, press: string | null, ms = 900) {
	return page.evaluate(({ press, ms, drawnAtLeast }) => new Promise<{ top: number; closes: string; fades: string[] }[]>((resolve) => {
		const dock = document.querySelector('.rb-dock')!;
		const fades: string[] = [];
		const edge = (value: number) => Math.round(value * 100) / 100;
		const read = () => {
			const top = dock.getBoundingClientRect().top;
			const closes = [...dock.querySelectorAll('.rb-actions.closes button')].map((button) => {
				const box = button.getBoundingClientRect();
				return `${button.textContent?.trim()} left ${edge(box.left)} width ${edge(box.width)} below top ${edge(box.top - top)}`;
			});
			return { top: edge(top), closes: closes.join('; '), fades };
		};
		if (press === null) return resolve([read()]);
		// The fade is read where it is started, so a frame that falls between two samples cannot hide it.
		const animate = Element.prototype.animate;
		Element.prototype.animate = function (this: Element, keyframes: Keyframe[] | PropertyIndexedKeyframes | null, options?: number | KeyframeAnimationOptions) {
			const steps = Array.isArray(keyframes) ? keyframes : [];
			if (this.matches('.reference .shown') && steps.length > 1 && 'opacity' in steps[0]) {
				fades.push(`${steps[0].opacity}>${steps[steps.length - 1].opacity} ${typeof options === 'number' ? options : options?.duration}ms`);
			}
			return animate.call(this, keyframes, options);
		};
		const seen = [read()];
		const from = performance.now();
		const frame = () => {
			seen.push(read());
			if (performance.now() - from < ms || seen.length < drawnAtLeast) { requestAnimationFrame(frame); return; }
			Element.prototype.animate = animate;
			resolve(seen);
		};
		[...document.querySelectorAll<HTMLButtonElement>('.rb-actions button')].find((button) => button.textContent?.trim() === press)!.click();
		requestAnimationFrame(frame);
	}), { press, ms, drawnAtLeast: DRAWN_AT_LEAST });
}

/** Where each close sits, with its label left out: the label changes when a press fails, and nothing else may. */
const places = (frames: { closes: string }[]) => [...new Set(frames.map((frame) => frame.closes.replace(/(^|; )[^;]*? left /g, '$1left ')))];

async function capture(page: Page, info: TestInfo, name: string) {
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).toContainText(`f ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	expect(await page.locator('.app').evaluate((app) => app.scrollLeft), 'the shell is not scrolled sideways').toBe(0);
	await page.screenshot({ path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${head}.png`), animations: 'disabled' });
}

/** Each close's tap area along its own middle line, read by hit-testing every pixel, and the clear space between the two. */
async function tapAreas(page: Page) {
	return page.locator('.rb-actions').first().evaluate((row) => {
		const areas = [...row.querySelectorAll('button')].map((button) => {
			const box = button.getBoundingClientRect();
			const hits = (axis: 'x' | 'y') => {
				const from = Math.floor(axis === 'x' ? box.left : box.top) - 60;
				const to = Math.ceil(axis === 'x' ? box.right : box.bottom) + 60;
				const seen: number[] = [];
				for (let at = from; at < to; at += 1) {
					const hit = axis === 'x'
						? document.elementFromPoint(at, (box.top + box.bottom) / 2)
						: document.elementFromPoint((box.left + box.right) / 2, at);
					if (hit?.closest('button') === button) seen.push(at);
				}
				return [seen[0], seen[seen.length - 1] + 1];
			};
			const [x1, x2] = hits('x');
			const [y1, y2] = hits('y');
			const edge = (value: number) => Math.round(value * 100) / 100;
			return { name: button.textContent?.trim(), x1, x2, y1, y2, width: x2 - x1, height: y2 - y1, box: { left: edge(box.left), right: edge(box.right), top: edge(box.top), bottom: edge(box.bottom) } };
		});
		const sameRow = areas[0].y1 < areas[1].y2 && areas[1].y1 < areas[0].y2;
		return { areas, sameRow, gap: sameRow ? areas[1].x1 - areas[0].x2 : areas[1].y1 - areas[0].y2 };
	});
}

/** Side by side, the two closes are further apart than the smaller of them is wide; stacked, they only must not overlap. */
function expectApart(measured: Awaited<ReturnType<typeof tapAreas>>, when: string) {
	const smaller = Math.min(...measured.areas.map((area) => area.width));
	expect(measured.gap, `${when}: ${measured.sameRow ? `the gap is at least the smaller close’s width (${smaller})` : 'stacked closes do not overlap'}`)
		.toBeGreaterThanOrEqual(measured.sameRow ? smaller : 0);
}

for (const width of [1440, 393]) {
	test(`@surface:attention Won't do shows pending on its own button (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		const state = await serve(page);
		let land = () => {};
		state.gate = new Promise((resolve) => { land = resolve; });
		await open(page, width === 393);
		const atRest = await closeBoxes(page);
		await close(page, 'Won’t do').click();
		await expect(close(page, 'Won’t do')).toHaveAttribute('aria-busy', 'true');
		await expect(close(page, 'Done')).not.toHaveAttribute('aria-busy', 'true');
		await expect(close(page, 'Done')).toBeDisabled();
		const pending = await closeBoxes(page);
		console.info('PENDING_BOXES', JSON.stringify({ width, pressed: 'Won’t do', atRest, pending }));
		expect(pending, 'neither close moves or changes size while Won’t do is pending').toEqual(atRest);
		await capture(page, info, `task-band-pending-wont-do-${width}`);
		land();
		await expect(page.getByRole('heading', { name: titles[1] })).toBeVisible();
	});

	test(`@surface:attention a failed Won't do says so and offers the retry (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		const state = await serve(page);
		state.fail = true;
		await open(page, width === 393);
		const atRest = await tapAreas(page);
		await close(page, 'Won’t do').click();
		await expect(page.locator('.act-failure')).toHaveText('Couldn’t close this task. Try again.');
		// The reference the failure was logged under sits under its line, for the person to quote.
		await expect(page.locator('.act-failure-row .act-failure + .reference')).toHaveText(`Reference: ${reference}`);
		await expect(close(page, 'Try again')).toBeVisible();
		await expect(close(page, 'Done')).toBeEnabled();
		const failed = await tapAreas(page);
		for (const [stateName, measured] of [['at rest', atRest], ['after a failed Won’t do', failed]] as const) {
			console.info('CLOSE_GAP', JSON.stringify({ width, pointer: 'fine', state: stateName, ...measured }));
			info.annotations.push({ type: 'close-gap', description: `${width} fine pointer, ${stateName}: ${JSON.stringify(measured)}` });
			expectApart(measured, stateName);
		}
		await capture(page, info, `task-band-failed-wont-do-${width}`);
		state.fail = false;
		await close(page, 'Try again').click();
		await expect(page.getByRole('heading', { name: titles[1] })).toBeVisible();
	});
}

// A failed Done is the tightest case for the space between the two closes: both are then at their widest.
for (const width of [1440, 393]) {
	test(`@surface:attention a failed Done keeps the two closes apart (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		const state = await serve(page);
		state.fail = true;
		await open(page, width === 393);
		await close(page, 'Done').click();
		await expect(page.locator('.act-failure')).toHaveText('Couldn’t mark this task done. Try again.');
		await expect(page.locator('.act-failure-row .act-failure + .reference')).toHaveText(`Reference: ${reference}`);
		await expect(close(page, 'Won’t do')).toBeEnabled();
		const measured = await tapAreas(page);
		console.info('CLOSE_GAP', JSON.stringify({ width, pointer: 'fine', state: 'after a failed Done', ...measured }));
		info.annotations.push({ type: 'close-gap', description: `${width} fine pointer, after a failed Done: ${JSON.stringify(measured)}` });
		expectApart(measured, 'after a failed Done');
		await capture(page, info, `task-band-failed-done-${width}`);
	});
}

test('@surface:attention Done shows pending on its own button (393)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await page.setViewportSize({ width: 393, height: 852 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
	const state = await serve(page);
	let land = () => {};
	state.gate = new Promise((resolve) => { land = resolve; });
	await open(page, true);
	const atRest = await closeBoxes(page);
	await close(page, 'Done').click();
	await expect(close(page, 'Done')).toHaveAttribute('aria-busy', 'true');
	await expect(close(page, 'Won’t do')).not.toHaveAttribute('aria-busy', 'true');
	await expect(close(page, 'Won’t do')).toBeDisabled();
	const pending = await closeBoxes(page);
	console.info('PENDING_BOXES', JSON.stringify({ width: 393, pressed: 'Done', atRest, pending }));
	expect(pending, 'neither close moves or changes size while Done is pending').toEqual(atRest);
	await capture(page, info, 'task-band-pending-done-393');
	land();
	await expect(page.getByRole('heading', { name: titles[1] })).toBeVisible();
});

// With motion on, the shared button fades every change over 120 ms. A pressed close must not: its label would show
// through the spinner that stands in for it, and a close that lands quickly would show nothing else.
test('@surface:attention a pressed close swaps its label for the spinner at once (1440, full motion)', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
	const state = await serve(page);
	let land = () => {};
	state.gate = new Promise((resolve) => { land = resolve; });
	await open(page, false);
	await close(page, 'Won’t do').evaluate((button) => {
		const started: string[] = [];
		(window as unknown as { closeTransitions: string[] }).closeTransitions = started;
		button.addEventListener('transitionrun', (event) => started.push((event as TransitionEvent).propertyName));
	});
	await close(page, 'Won’t do').click();
	await expect(close(page, 'Won’t do')).toHaveAttribute('aria-busy', 'true');
	const label = await close(page, 'Won’t do').evaluate(async (button) => {
		// Two frames, so a transition that was going to start has started.
		await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
		return { fill: getComputedStyle(button).webkitTextFillColor, started: (window as unknown as { closeTransitions: string[] }).closeTransitions };
	});
	console.info('PENDING_LABEL', JSON.stringify(label));
	expect(label.started, 'the pressed close starts no fade of its label').not.toContain('-webkit-text-fill-color');
	expect(label.fill, 'the label is gone as soon as the spinner shows').toBe('rgba(0, 0, 0, 0)');
	land();
	await expect(page.getByRole('heading', { name: titles[1] })).toBeVisible();
});

// The recording needs a context of its own: a video setting inside a group is refused, so the context is opened here
// with the signed-in state of the test's own page, as the Later frames record theirs (`design/activity-later-frames.spec.ts`).
test('@surface:attention the failure line grows in: the band’s top moves through steps, not one jump (1440)', async ({ page: first, browser }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await openAppPastLanding(first);
	const size = { width: 1440, height: 900 };
	const context = await browser.newContext({
		storageState: await first.context().storageState(), baseURL: info.project.use.baseURL, viewport: size,
		colorScheme: 'light', reducedMotion: 'no-preference', recordVideo: { dir: info.outputPath('video'), size },
	});
	const page = await context.newPage();
	const state = await serve(page);
	state.fail = true;
	await open(page, false);
	await page.waitForTimeout(700);
	// The band's top edge before the press, half-way through the line's own animation, and on every frame until it has
	// settled. How many frames a run draws depends on how busy the machine is, so the half-way position is read from the
	// animation's own clock: set it to the middle, read the band, set it back. It is read as the line is added, before any
	// frame: `animationstart` comes with a frame, and a slow one can come after the animation has already ended.
	const { tops, started, mid, timing } = await page.evaluate(() => new Promise<{ tops: number[]; started: string[]; mid: number | null; timing: string }>((resolve) => {
		const dock = document.querySelector('.rb-dock')!;
		const top = () => Math.round(dock.getBoundingClientRect().top * 10) / 10;
		const seen: number[] = [top()];
		const names: string[] = [];
		let mid: number | null = null;
		dock.addEventListener('animationstart', (event) => names.push((event as AnimationEvent).animationName));
		const added = new MutationObserver(() => {
			const grow = dock.querySelector('div.act-failure-row')?.getAnimations().find((animation) => (animation as CSSAnimation).animationName.endsWith('act-grow'));
			if (!grow) return;
			added.disconnect();
			const at = grow.currentTime;
			grow.currentTime = Number(grow.effect?.getTiming().duration) / 2;
			mid = top();
			grow.currentTime = at;
		});
		added.observe(dock, { childList: true, subtree: true });
		const from = performance.now();
		const frame = () => {
			seen.push(top());
			if (performance.now() - from < 900) return requestAnimationFrame(frame);
			const row = document.querySelector('div.act-failure-row');
			resolve({ tops: seen, started: names, mid, timing: row ? `${getComputedStyle(row).animationName} ${getComputedStyle(row).animationDuration}` : 'no row' });
		};
		[...document.querySelectorAll<HTMLButtonElement>('.rb-actions button')].find((button) => button.textContent?.trim() === 'Won’t do')!.click();
		requestAnimationFrame(frame);
	}));
	await expect(page.locator('.act-failure')).toHaveText('Couldn’t close this task. Try again.');
	const steps = [...new Set(tops)];
	const before = tops[0];
	const after = tops[tops.length - 1];
	console.info('FAILURE_LINE_TOPS', JSON.stringify({ before, mid, after, drawn: steps.length, steps, started, timing }));
	info.annotations.push({ type: 'failure-line-motion', description: `band top ${before} -> ${mid} at half-way -> ${after}; ${steps.length} positions drawn; started ${started.join(', ')}; ${timing}` });
	expect(after).toBeLessThan(before);
	expect(started.some((name) => name.endsWith('act-grow')), 'the line arrives with its grow animation').toBe(true);
	expect(mid, 'half-way through, the band is between where it started and where it ends').not.toBeNull();
	expect(mid!).toBeLessThan(before);
	expect(mid!).toBeGreaterThan(after);
	await page.waitForTimeout(700);
	const video = page.video();
	await context.close();
	await video?.saveAs(path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `task-band-failure-grows-1440-${head}.webm`));
});

// Try again must not shrink the band while the retry runs and grow it back when it fails again: the line of the
// last press stays until the next outcome replaces it. The band's top is read on every drawn frame.
for (const motion of ['no-preference', 'reduce'] as const) {
	test(`@surface:attention the band holds still across Try again, pending and failed again (1440, motion ${motion})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width: 1440, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: motion });
		const state = await serve(page);
		state.fail = true;
		await open(page, false);
		const top = () => page.locator('.rb-dock').evaluate((dock) => Math.round(dock.getBoundingClientRect().top * 100) / 100);
		const atRest = await top();
		await close(page, 'Won’t do').click();
		await expect(page.locator('.act-failure')).toHaveText('Couldn’t close this task. Try again.');
		await page.waitForTimeout(700); // the line's own arrival has finished
		const failed = await top();
		expect(failed, 'the failed line made the band taller').toBeLessThan(atRest);
		const boxes = await closeBoxes(page);
		let land = () => {};
		state.gate = new Promise((resolve) => { land = resolve; });
		// Every frame drawn from the press on, for at least 600 ms, with the retry held pending the whole time.
		const pending = await page.evaluate((drawnAtLeast) => new Promise<number[]>((resolve) => {
			const dock = document.querySelector('.rb-dock')!;
			const seen: number[] = [];
			const from = performance.now();
			const frame = () => {
				seen.push(Math.round(dock.getBoundingClientRect().top * 100) / 100);
				if (performance.now() - from < 600 || seen.length < drawnAtLeast) requestAnimationFrame(frame); else resolve(seen);
			};
			[...document.querySelectorAll<HTMLButtonElement>('.rb-actions button')].find((button) => button.textContent?.trim() === 'Try again')!.click();
			requestAnimationFrame(frame);
		}), DRAWN_AT_LEAST);
		await expect(close(page, 'Try again')).toHaveAttribute('aria-busy', 'true');
		await expect(page.locator('.act-failure')).toHaveText('Couldn’t close this task. Try again.');
		const colour = () => page.locator('.act-failure').evaluate((line) => getComputedStyle(line).color);
		const pendingColour = await colour();
		expect(await closeBoxes(page), 'neither close moves or changes size while the retry is pending').toEqual(boxes);
		await capture(page, info, `task-band-retry-pending-1440-${motion === 'reduce' ? 'reduced' : 'motion'}`);
		land();
		await expect(close(page, 'Try again')).not.toHaveAttribute('aria-busy', 'true');
		await expect(page.locator('.act-failure')).toHaveText('Couldn’t close this task. Try again.');
		await page.waitForTimeout(700);
		const failedAgain = await top();
		const failedColour = await colour();
		console.info('RETRY_LINE_COLOUR', JSON.stringify({ motion, pending: pendingColour, failedAgain: failedColour }));
		expect(pendingColour, 'the last press’s line is greyed while the retry runs, and red again when it fails').not.toBe(failedColour);
		const drawn = [...new Set(pending)];
		console.info('RETRY_TOPS', JSON.stringify({ motion, atRest, failed, pendingFrames: pending.length, pendingTops: drawn, failedAgain }));
		info.annotations.push({ type: 'retry-tops', description: `${motion}: at rest ${atRest}, failed ${failed}, ${pending.length} frames while pending at ${JSON.stringify(drawn)}, failed again ${failedAgain}` });
		expect(drawn, 'the band’s top never moves while the retry is pending').toEqual([failed]);
		expect(failedAgain, 'nor when the retry fails again').toBe(failed);
		state.gate = null;
		state.fail = false;
		await close(page, 'Try again').click();
		await expect(page.getByRole('heading', { name: titles[1] })).toBeVisible();
		await expect(page.locator('.act-failure')).toHaveCount(0);
	});
}

// A retry can end another way than the press before it: the server's own failure comes with a reference, a dropped
// connection with none, and two failures of the server's own come with two references. Whichever way, the band's top
// and both closes are where they were on every drawn frame, and the reference fades in its room. The room is as tall
// as the widest reference at that pane width, so each width is walked with a reference of ordinary letters and with
// the widest there is: in the 188 px pane an 1100 px window leaves (#4524) `WWWWWW` takes two lines and `HX5SR7` one.
const widest = 'WWWWWW';
/** What a press ends in: the reference the server's own failure comes with, or none (a dropped connection). */
type Ending = string | null;
const retries: { width: number; order: string; first: Ending; second: Ending }[] = [];
for (const [width, codes] of [[1440, [reference, widest]], [1100, ['HX5SR7', widest, 'WKW6WF']], [1025, ['HX5SR7', widest]]] as const) for (const code of codes) {
	retries.push({ width, order: `${code}-then-none`, first: code, second: null }, { width, order: `none-then-${code}`, first: null, second: code });
}
retries.push({ width: 1100, order: `HX5SR7-then-${widest}`, first: 'HX5SR7', second: widest }, { width: 1100, order: `${widest}-then-HX5SR7`, first: widest, second: 'HX5SR7' });
for (const motion of ['no-preference', 'reduce'] as const) for (const { width, order, first, second } of retries) for (const pressed of ['Won’t do', 'Done']) {
	test(`@surface:attention the band holds still when Try again ends another way (${pressed}, ${order}, ${width}, motion ${motion})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: motion });
		const state = await serve(page);
		const end = (ending: Ending) => { state.fail = ending === null ? 'reset' : true; state.reference = ending ?? reference; };
		const shown = (ending: Ending) => (ending === null ? '' : `Reference: ${ending}`);
		const room = () => page.locator('.act-failure-in > .reference').evaluate((line) => Math.round(line.getBoundingClientRect().height * 100) / 100);
		end(first);
		await open(page, false);
		const [atRest] = await bandFrames(page, null);
		await close(page, pressed).click();
		const line = pressed === 'Done' ? 'Couldn’t mark this task done. Try again.' : 'Couldn’t close this task. Try again.';
		await expect(page.locator('.act-failure')).toHaveText(line);
		await expect(page.locator('.act-failure-in > .reference')).toHaveText(shown(first));
		await page.waitForTimeout(700); // the line's own arrival has finished
		const roomBefore = await room();
		end(second);
		const frames = await bandFrames(page, 'Try again');
		await expect(close(page, 'Try again')).not.toHaveAttribute('aria-busy', 'true');
		await expect(page.locator('.act-failure')).toHaveText(line);
		await expect(page.locator('.act-failure-in > .reference')).toHaveText(shown(second));
		await page.waitForTimeout(400);
		const [settled] = await bandFrames(page, null);
		const roomAfter = await room();
		const pane = await page.locator('.rb-dock').evaluate((dock) => Math.round(dock.getBoundingClientRect().width * 100) / 100);
		const tops = [...new Set([...frames, settled].map((frame) => frame.top))];
		const where = places([...frames, settled]);
		const fades = frames[0].fades;
		console.info('RETRY_OTHER_WAY', JSON.stringify({ pressed, order, width, pane, motion, atRest, frames: frames.length, tops, where, roomBefore, roomAfter, fades }));
		info.annotations.push({ type: 'retry-other-way', description: `${pressed}, ${order}, ${width} (pane ${pane}), ${motion}: at rest top ${atRest.top}; ${frames.length} frames from the retry’s press, tops ${JSON.stringify(tops)}, closes ${JSON.stringify(where)}, reference room ${roomBefore} then ${roomAfter}, fades ${JSON.stringify(fades)}` });
		expect(tops, 'the band’s top is where the first failure left it on every frame, and after').toHaveLength(1);
		expect(where, 'neither close moves or changes size').toHaveLength(1);
		expect(roomAfter, 'the reference’s room is as tall after the retry as before it').toBe(roomBefore);
		// The reference that left fades out and the one that came fades in, each for longer than nothing, in either motion setting.
		const faded = (from: number, to: number) => fades.some((fade) => fade.startsWith(`${from}>${to} `) && Number.parseFloat(fade.split(' ')[1]) > 0);
		expect(faded(1, 0), `what was shown fades out (${JSON.stringify(fades)})`).toBe(true);
		expect(faded(0, 1), `what is shown now fades in (${JSON.stringify(fades)})`).toBe(true);
		await capture(page, info, `task-band-retry-${order}-${pressed === 'Done' ? 'done' : 'wont-do'}-${width}-${motion === 'reduce' ? 'reduced' : 'motion'}`);
	});
}

// The room's height comes from six of the letter `W`. That holds only while no letter a reference can carry is wider
// than `W` in the font the band draws it in, so every letter of the alphabet (`failure_reference._SPOKEN_ALPHABET`)
// is measured there, six at a time, as the reference line draws it.
test('@surface:attention no letter a reference can carry is wider than the room’s W', async ({ page }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	await page.setViewportSize({ width: 1100, height: 900 });
	await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
	const state = await serve(page);
	state.fail = true;
	await open(page, false);
	await close(page, 'Done').click();
	await expect(page.locator('.act-failure-in > .reference')).toHaveText(`Reference: ${reference}`);
	const widths = await page.locator('.act-failure-in > .reference .shown').evaluate((shown) => {
		const probe = document.createElement('span');
		probe.style.cssText = 'position:absolute; visibility:hidden; white-space:nowrap;';
		shown.parentElement!.append(probe);
		const measured = [...'0123456789ABCDEFGHJKMNPQRSTVWXYZ'].map((letter) => {
			probe.textContent = letter.repeat(6);
			return [letter, Math.round(probe.getBoundingClientRect().width * 100) / 100] as const;
		});
		probe.remove();
		return { font: getComputedStyle(shown).fontFamily, measured };
	});
	const byWidth = [...widths.measured].sort((a, b) => b[1] - a[1]);
	console.info('REFERENCE_LETTERS', JSON.stringify({ font: widths.font, widest: byWidth.slice(0, 4), narrowest: byWidth.slice(-2) }));
	info.annotations.push({ type: 'reference-letters', description: `six of each letter in ${widths.font}: widest ${JSON.stringify(byWidth.slice(0, 4))}, narrowest ${JSON.stringify(byWidth.slice(-2))}` });
	expect(byWidth[0][0], 'W is the widest letter a reference can carry').toBe('W');
	// The hidden line lies under the reference, not over it: a pointer on the reference's letters meets the reference, so it can be selected to quote.
	// Read once the line has its height: until its first frame is drawn it is clipped to nothing, with reduced motion too.
	const met = await page.locator('.act-failure-in > .reference .shown').evaluate(async (shown) => {
		await Promise.all(shown.closest('.act-failure-row')!.getAnimations({ subtree: true }).map((animation) => animation.finished));
		const letters = document.createRange();
		letters.selectNodeContents(shown);
		const box = letters.getBoundingClientRect();
		return document.elementFromPoint((box.left + box.right) / 2, (box.top + box.bottom) / 2) === shown;
	});
	expect(met, 'a pointer on the reference meets the reference').toBe(true);
});

// A failed press renames its close Try again, the widest label. Near the pane width where the two closes stop
// fitting on one row, that must not move either of them: both share a row, or both are stacked, at rest and after.
// The widths sit either side of that point (stacked up to 900, one row from 904), plus 884, where a failed Done
// used to push Won’t do onto another row. The resting frame is a case of its own, so that a press case reaches
// its own checks on a checkout that is not clean (the fail-first run against the product files before the fix).
const wrapWidths = [884, 896, 898, 900, 902, 904, 906, 908];
for (const width of wrapWidths) {
	test(`@surface:attention the band at rest at the wrap width (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
		await serve(page);
		await open(page, false);
		await page.waitForTimeout(400);
		const rest = await tapAreas(page);
		const [frame] = await bandFrames(page, null);
		console.info('REST_WIDTH', JSON.stringify({ width, sameRow: rest.sameRow, gap: rest.gap, closes: frame.closes }));
		info.annotations.push({ type: 'rest-width', description: `${width}: ${rest.sameRow ? 'one row' : 'stacked'} at rest, ${frame.closes}` });
		expectApart(rest, `at rest at ${width}`);
		await capture(page, info, `task-band-rest-${width}`);
	});
}
for (const width of wrapWidths) for (const pressed of ['Won’t do', 'Done']) {
	test(`@surface:attention a failed ${pressed} leaves both closes in place at the wrap width (${width})`, async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.setViewportSize({ width, height: 900 });
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'no-preference' });
		const state = await serve(page);
		state.fail = true;
		await open(page, false);
		await page.waitForTimeout(400);
		const rest = await tapAreas(page);
		const frames = await bandFrames(page, pressed);
		await expect(close(page, 'Try again')).toBeVisible();
		await page.waitForTimeout(400);
		const [settled] = await bandFrames(page, null);
		const failed = await tapAreas(page);
		const where = places([...frames, settled]);
		const pane = await page.locator('.rb-dock').evaluate((dock) => Math.round(dock.getBoundingClientRect().width * 100) / 100);
		console.info('WRAP_WIDTH', JSON.stringify({ width, pane, pressed, sameRowAtRest: rest.sameRow, sameRowFailed: failed.sameRow, gapAtRest: rest.gap, gapFailed: failed.gap, frames: frames.length, where }));
		info.annotations.push({ type: 'wrap-width', description: `${width} (band ${pane}), failed ${pressed}: ${rest.sameRow ? 'one row' : 'stacked'} at rest, ${failed.sameRow ? 'one row' : 'stacked'} after; ${frames.length} frames, closes ${JSON.stringify(where)}` });
		expect(failed.sameRow, 'the closes share a row after the failure exactly when they did at rest').toBe(rest.sameRow);
		expect(where, 'neither close moves sideways, changes size or changes row on any frame').toHaveLength(1);
		expectApart(failed, `after a failed ${pressed} at ${width}`);
		await capture(page, info, `task-band-failed-${pressed === 'Done' ? 'done' : 'wont-do'}-${width}`);
	});
}

test.describe('on a touch screen', () => {
	test.use({ hasTouch: true });

	// Each close keeps the width of Try again, so the two share a row once the pane is about 304 px wide (a 904 px
	// window with the list beside it). 925 and 884 sit well clear of that point on either side; 900 is a few px
	// short of it and is captured without a pin on its row. Stacked tap areas only must not overlap.
	for (const width of [1440, 925, 900, 884, 769, 393]) {
		test(`@surface:attention the two closes sit a target apart on touch (${width})`, async ({ page }, info) => {
			test.skip(info.project.name !== 'chromium-desktop');
			await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
			await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
			await serve(page);
			await open(page, width === 393);
			const measured = await tapAreas(page);
			console.info('TAP_AREAS', JSON.stringify({ width, ...measured }));
			info.annotations.push({ type: 'tap-areas', description: `${width}: ${JSON.stringify(measured)}` });
			for (const area of measured.areas) {
				expect(area.width, `${area.name} is at least 44 px wide`).toBeGreaterThanOrEqual(44);
				expect(area.height, `${area.name} is at least 44 px tall`).toBeGreaterThanOrEqual(44);
			}
			if (width !== 900) expect(measured.sameRow, 'the two closes share a row except in the narrow panes').toBe(width === 1440 || width === 925 || width === 393);
			expectApart(measured, `touch ${width}`);
			await capture(page, info, `task-band-touch-${width}`);
		});
	}
});

test.describe('on a phone', () => {
	test.use({ isMobile: true, hasTouch: true, viewport: { width: 393, height: 852 }, deviceScaleFactor: 1 });

	test('@surface:attention keyboard focus lands on the next task’s heading after Won’t do (393)', async ({ page }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await serve(page);
		await open(page, true);
		for (let press = 0; press < 60 && !(await close(page, 'Won’t do').evaluate((button) => button === document.activeElement)); press += 1) {
			await page.keyboard.press('Tab');
		}
		await expect(close(page, 'Won’t do')).toBeFocused();
		await page.keyboard.press('Enter');
		const heading = page.getByRole('heading', { name: titles[1] });
		await expect(heading).toBeVisible();
		await expect(heading).toBeFocused();
		const ring = await heading.evaluate((node) => ({ visible: node.matches(':focus-visible'), outline: getComputedStyle(node).outline }));
		console.info('PHONE_FOCUS_LANDING', JSON.stringify(ring));
		info.annotations.push({ type: 'focus-landing', description: `393 keyboard Won’t do lands on h1 "${titles[1]}" ${JSON.stringify(ring)}` });
		expect(ring.visible).toBe(true);
		await capture(page, info, 'task-focus-after-close-393');
	});

	test('@surface:attention the band beside a browser keeps both closes, steps folded and open (393)', async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		const thread = await createThread(request, 'Trail permit renewal');
		const item = {
			...tasks[0], title: 'Choose the permit date',
			detail: { ...tasks[0].detail, browser_thread_id: thread, description: '1. Open the renewal page.\n2. Pick the day your permit should start.\n3. Save the confirmation.' },
		};
		await serve(page, [item]);
		await open(page, true);
		const steps = page.locator('button.rb-dock-ask.collapsible');
		await expect(steps).toHaveAttribute('aria-expanded', 'false');
		expect((await page.locator('.rb-actions button').allTextContents()).map((text) => text.trim())).toEqual(['Won’t do', 'Done']);
		const measured = await tapAreas(page);
		console.info('TAP_AREAS', JSON.stringify({ width: '393 browser task', ...measured }));
		expectApart(measured, 'beside a browser');
		await capture(page, info, 'task-band-browser-folded-393');
		await steps.tap();
		await expect(steps).toHaveAttribute('aria-expanded', 'true');
		await expect(page.getByText('Pick the day your permit should start.', { exact: true })).toBeVisible();
		await capture(page, info, 'task-band-browser-open-393');
	});
});
