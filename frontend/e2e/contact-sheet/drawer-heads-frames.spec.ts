/**
 * Captures the Host-access drawer-heads repair's before/after frame sets (phase 2a of the
 * drawer-heads repair): the brief's six sets at 393x852 and 320x568, light theme only, into
 * DRAWER_HEADS_FRAMES_OUT. DRAWER_HEADS_PHASE says which side of the repair is being captured:
 * "after" includes the long-agent-name set (the repair's own addition) and checks the repaired
 * head; "before" checks the base's old head. The phase is passed into the openers; the module
 * never reads the environment itself.
 *
 * Why this spec and not scripts/contact-sheet: the generic runner pins height 900, shoots light
 * and dark, and its captureWidths has no 320px boundary, so it cannot produce these frames. This
 * spec drives the same fixtures (host-access-drawer-heads.ts) through scripts/e2e-local with the
 * same disposable-mock environment scripts/contact-sheet sets up — the pattern
 * script-chat-fit.spec.ts already uses to drive a contact-sheet module's seed.
 */
import fs from 'node:fs';
import path from 'node:path';
import { type APIRequestContext, type Page } from '@playwright/test';
import { expect, test } from '../support/test';
import { isolatedDb, setDebugVersionOverlay } from '../support/heldComments';
import { createSession } from '../support/corsia';
import {
	SETS,
	type Phase,
	expectNoResidue,
	openActivityFill,
	openActiveFromChip,
	openChatFill,
	resplaceSheetTop,
	settlePage,
	settleWrappedOwner,
} from './host-access-drawer-heads';

const out = process.env.DRAWER_HEADS_FRAMES_OUT;
const phaseRaw = process.env.DRAWER_HEADS_PHASE;

test.use({ seedPerTest: true, colorScheme: 'light' });

// Frame evidence is captured on demand through launch-frames.sh, never by a suite run: the
// wrapper sets both variables, and a run without them skips every test in this file.
test.skip(!out || !phaseRaw, 'Run through launch-frames.sh (sets DRAWER_HEADS_FRAMES_OUT and DRAWER_HEADS_PHASE)');

// The wrapper sets exactly "after" or "before"; narrow once so the openers get a Phase. An unset
// value skips everything above; a wrong one is rejected in the test body below.
const phase: Phase = phaseRaw === 'before' ? 'before' : 'after';

const VIEWPORTS = {
	wide: { width: 393, height: 852 },
	narrow: { width: 320, height: 568 },
} as const;

/** One frame: the file it writes, the viewport it is taken at, and how the screen is opened. */
type Job = {
	name: string;
	viewport: keyof typeof VIEWPORTS;
	run: (page: Page, request: APIRequestContext, threads: Record<string, string>) => Promise<void>;
};

const jobs: Job[] = [
	{ name: '01-fill-login-393x852', viewport: 'wide', run: async (page, request, threads) => { await openChatFill(page, request, SETS.fillLogin, phase, threads[SETS.fillLogin.threadTitle]); } },
	{ name: '01-fill-login-320x568', viewport: 'narrow', run: async (page, request, threads) => { await openChatFill(page, request, SETS.fillLogin, phase, threads[SETS.fillLogin.threadTitle]); } },
	{ name: '02-fill-item-393x852', viewport: 'wide', run: async (page, request, threads) => { await openChatFill(page, request, SETS.fillItem, phase, threads[SETS.fillItem.threadTitle]); } },
	{ name: '02-fill-item-320x568', viewport: 'narrow', run: async (page, request, threads) => { await openChatFill(page, request, SETS.fillItem, phase, threads[SETS.fillItem.threadTitle]); } },
	{ name: '03-active-login-393x852', viewport: 'wide', run: async (page, request, threads) => { await openActiveFromChip(page, request, SETS.activeLogin, phase, threads[SETS.activeLogin.threadTitle]); } },
	{ name: '03-active-login-320x568', viewport: 'narrow', run: async (page, request, threads) => { await openActiveFromChip(page, request, SETS.activeLogin, phase, threads[SETS.activeLogin.threadTitle]); } },
	{ name: '04-active-lease-393x852', viewport: 'wide', run: async (page, request, threads) => { await openActiveFromChip(page, request, SETS.activeLease, phase, threads[SETS.activeLease.threadTitle]); } },
	{ name: '04-active-lease-320x568', viewport: 'narrow', run: async (page, request, threads) => { await openActiveFromChip(page, request, SETS.activeLease, phase, threads[SETS.activeLease.threadTitle]); } },
];
// The long-agent-name set runs on both sides, at the width where a long name is tightest: the
// frame is what each head does with a name that does not fit, so the base side needs it too.
jobs.push({
	name: '05-fill-long-320x568',
	viewport: 'narrow',
	run: async (page, request) => {
		await openChatFill(page, request, SETS.fillLongName, phase);
		await settlePage(page);
		// Only the repaired head wraps the name and so changes the sheet's layout after the slide-in;
		// the base's head is nowrap and ellipsized, so there is no reflow there to wait for.
		if (phase === 'after') {
			await settleWrappedOwner(page, '.lease-owner');
			await resplaceSheetTop(page);
		}
		await settlePage(page);
	},
});
jobs.push({
	name: '06-activity-fill-393x852',
	viewport: 'wide',
	run: async (page, request) => { await openActivityFill(page, request, SETS.activityFill); },
});

test('host-access drawer heads frames', async ({ page, request }, info) => {
	test.skip(info.project.name !== 'chromium-desktop');
	test.setTimeout(300_000);
	if (!out || !path.isAbsolute(out)) {
		throw new Error('Set DRAWER_HEADS_FRAMES_OUT to an absolute disposable directory');
	}
	if (phaseRaw !== 'after' && phaseRaw !== 'before') {
		throw new Error('Set DRAWER_HEADS_PHASE to "after" or "before"');
	}
	fs.mkdirSync(out, { recursive: true });

	// The runner's parity steps: no version overlay, the mock model never shows its test name,
	// and the disposable account's name never reaches a frame.
	await setDebugVersionOverlay(request, false);
	isolatedDb([
		'cursor = connection.execute("UPDATE models SET display_name=? WHERE id=?", ("Claude Sonnet 5.5", "mock-test-model"))',
		'assert cursor.rowcount == 1',
	]);
	await page.context().routeWebSocket('**/ws', (socket) => {
		const server = socket.connectToServer();
		server.onMessage((message) => {
			if (typeof message !== 'string') return socket.send(message);
			const payload = JSON.parse(message);
			if (payload.type === 'auth_ok' && payload.user) payload.user.name = 'Jordan';
			socket.send(JSON.stringify(payload));
		});
	});

	// Fix B: create each two-viewport fixture's thread once, before the loop, and reuse it across
	// both of its jobs. The sidebar then holds exactly one row per fixture title, so the opener's
	// .thread-item filter matches a single row instead of two.
	const threads: Record<string, string> = {};
	for (const set of [SETS.fillLogin, SETS.fillItem, SETS.activeLogin, SETS.activeLease]) {
		threads[set.threadTitle] = await createSession(request, set.threadTitle);
	}

	const context = page.context();
	for (const job of jobs) {
		const shotPage = await context.newPage();
		try {
			await shotPage.setViewportSize(VIEWPORTS[job.viewport]);
			await job.run(shotPage, request, threads);
			await expect(shotPage.locator('html')).toHaveAttribute('data-theme', 'light');
			await settlePage(shotPage);
			await expectNoResidue(shotPage);
			await shotPage.screenshot({ path: path.join(out, `${job.name}.png`), animations: 'disabled' });
		} finally {
			await shotPage.close();
		}
	}
});