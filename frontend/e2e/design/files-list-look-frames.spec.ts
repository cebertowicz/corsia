import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '../support/test';
import type { Locator, Page } from '@playwright/test';
import { LONG_PRESS_MS } from '../../src/lib/components/ui/rowMenu.svelte';
import { createSession, loginByUrl, sidebarThread, TEST_TOKEN } from '../support/corsia';

// LOOK ONLY, MOCKED LIST. This spec exists to draw the Files list for design review
// with several different leave dates on screen at once, which a machine cannot produce
// honestly in one run: an entry's time is the newest of its inode's change, status-change
// and creation times, so every entry a run writes today leaves on the same day. The
// behaviour proof is `files-list-leave-dates.spec.ts`, on the live server with no mocked
// payload. Nothing here is evidence about dates the backend would have chosen; the pane
// payload is answered by `page.route` with the shape `src/lib/api/artifactPane.ts`
// declares, so what these frames do show is the row, the column width, the wrapping and
// the order when the days differ.
//
// Inside the repository-copy group its two children are drawn as the product draws them:
// kept, showing the time they changed, no leave date — a registered repository and its
// working copies sit outside every work area cleanup runs over.
const DAY = 86_400_000;
const tok = encodeURIComponent(TEST_TOKEN);
const framesOut = process.env.KEEP_LOOK_OUT
	?? (process.env.KEEP_FRAMES_OUT ? path.join(process.env.KEEP_FRAMES_OUT, 'look-only-mocked-list') : '');
const iso = (offsetDays: number) => new Date(Date.now() + offsetDays * DAY).toISOString();
/** The day a mocked date names, read the way the row reads it: in this machine's calendar. */
const localDay = (daysFromNow: number) =>
	new Date(Date.now() + daysFromNow * DAY).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

interface RowOptions { changedDaysAgo: number; kept?: boolean; leavesInDays?: number | null; pinned?: boolean; type?: string }

function row(id: string, name: string, opts: RowOptions) {
	const leaves = opts.leavesInDays === undefined ? 7 - opts.changedDaysAgo : opts.leavesInDays;
	return {
		kind: 'artifact', id, integration: 'workspace', type: opts.type ?? 'document',
		external_id: name, title: null, name, path: `/workspace/${name}`,
		retention: leaves === null ? 'durable' : 'ephemeral', surfacing: 'visible',
		pinned: !!opts.pinned, pin_eligible: true, retirement_exempt: false, state: 'active',
		updated_at: iso(-opts.changedDaysAgo),
		kept: opts.kept ?? false,
		leave_date: leaves === null ? null : iso(leaves),
		description: null, metadata: {},
		presentation: { label: opts.type === 'sheet' ? 'Spreadsheet' : 'Document', icon: 'file-text', capability: 'leaf-package' },
		action: { capability: 'leaf-package', disabled: false, disabled_reason: null },
	};
}

function removedRow(id: string, name: string, leftDaysAgo: number) {
	return {
		kind: 'removed', id: `/workspace/${name}|${iso(-leftDaysAgo)}`, name, path: `/workspace/${name}`,
		is_folder: false, removed_at: iso(-leftDaysAgo),
	};
}

/**
 * The approved arrangement, restated for the mocked list so a look-only frame cannot draw a
 * list the server would not send: pinned rows first, then rows with no leave date by last
 * change, then rows that leave with the latest date first, and the `Deleted` group last. A
 * group is placed by the row that leads it. This mirrors `backend/registry/pane_layout.py`,
 * whose real behaviour `flows/files-list-leave-dates.spec.ts` proves on a live backend, and
 * both states of this list go through it, so keeping a row cannot leave it in its old place.
 */
function arrange(nodes: Record<string, any>[]): Record<string, any>[] {
	const lead = (node: Record<string, any>) => (node.kind === 'worktree-group' ? node.children[0] : node);
	const tier = (row: Record<string, any>) => (row.pinned ? 0 : row.leave_date ? 2 : 1);
	// Times are compared as numbers, never as strings: this list is ordered across a calendar
	// year boundary on purpose, and a comparison that reads text is one format change away
	// from disagreeing with a calendar.
	const time = (value: unknown) => {
		const ms = typeof value === 'string' ? Date.parse(value) : Number.NaN;
		return Number.isNaN(ms) ? Number.NEGATIVE_INFINITY : ms;
	};
	const recency = (row: Record<string, any>) =>
		(!row.pinned && row.leave_date ? time(row.leave_date) : time(row.updated_at));
	// Two passes, as the backend does: the second pass is stable, so each tier keeps the recency
	// order the first pass gave it.
	const orderRows = (rows: Record<string, any>[], of = (row: Record<string, any>) => row) => {
		rows.sort((x, y) => recency(of(y)) - recency(of(x)));
		rows.sort((a, b) => tier(of(a)) - tier(of(b)));
	};
	for (const node of nodes) if (node.kind === 'worktree-group') orderRows(node.children);
	const removed = nodes.filter((n) => n.kind === 'worktree-group' && n.key === 'deleted');
	const listed = nodes.filter((n) => !(n.kind === 'worktree-group' && n.key === 'deleted'));
	orderRows(listed, lead);
	return [...listed, ...removed];
}

/** `keptInstead` is the list after the person keeps the pricing comparison. */
function payload(keptInstead = false) {
	return {
		nodes: arrange([
			row('k1', 'launch-checklist.md', { changedDaysAgo: 0.1, kept: true, leavesInDays: null, pinned: true }),
			{
				kind: 'worktree-group', key: 'wt-onboarding', label: 'onboarding-copy · onboarding-copy',
				branch: 'onboarding-copy', file_count: 2, attention: false,
				children: [
					row('g1', 'welcome-email.md', { changedDaysAgo: 2 / 24, kept: true, leavesInDays: null }),
					row('g2', 'faq.md', { changedDaysAgo: 0.5, kept: true, leavesInDays: null }),
				],
			},
			row('k2', 'q4-budget.csv', { changedDaysAgo: 2, kept: true, leavesInDays: null }),
			// Deliberately out of product range: no real entry of this session's waits a year, and
			// an unkept entry leaves 7 days after it last changed. It is here because the leave day
			// falls in the next calendar year, so the list is ordered across a year boundary in
			// front of the camera and the assertion below compares the drawn order against parsed
			// times. FK5's window and FK1's 7 days are the unit tests' with a fixed clock.
			row('l0', 'multi-year-roadmap.md', { changedDaysAgo: 40, kept: false, leavesInDays: 400 }),
			// Kept 80 days ago and unchanged since: inside its last 14, so the date shows again (FK5).
			row('l1', 'vendor-contacts.md', { changedDaysAgo: 80, kept: true, leavesInDays: 10 }),
			keptInstead
				? row('t1', 'pricing-comparison.md', { changedDaysAgo: 1, kept: true, leavesInDays: null })
				: row('t1', 'pricing-comparison.md', { changedDaysAgo: 1 }),
			row('t2', 'customer-interview-notes-november-round-two.md', { changedDaysAgo: 3 }),
			row('t3', 'draft-press-release.md', { changedDaysAgo: 6 }),
			{
				kind: 'worktree-group', key: 'deleted', label: 'Deleted', branch: '', file_count: 3, attention: false,
				children: [
					removedRow('d1', 'scratch-numbers.csv', 9),
					removedRow('d2', 'old-agenda.md', 12),
					removedRow('d3', 'supplier-list-2025.md', 21),
				],
			},
		]),
		needs_attention: [],
	};
}

async function openRowMenu(page: Page, target: Locator): Promise<void> {
	if ((page.viewportSize()?.width ?? 0) > 768) {
		await target.click({ button: 'right' });
		return;
	}
	const box = (await target.boundingBox())!;
	const point = { clientX: box.x + box.width / 2, clientY: box.y + box.height / 2 };
	await target.dispatchEvent('pointerdown', { pointerType: 'touch', pointerId: 1, ...point });
	await page.waitForTimeout(LONG_PRESS_MS + 50);
	await target.dispatchEvent('pointerup', { pointerType: 'touch', pointerId: 1, ...point });
}

/**
 * This session's Files list, opened the way a person opens it: sign in, find the chat in
 * the rail, open the pane. On a phone the rail is closed at first and the pane starts shut.
 * Re-run after a reload, which lands back on the landing rather than on this chat.
 */
async function openSessionList(page: Page, title: string, width: number): Promise<void> {
	await loginByUrl(page);
	if (width <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await sidebarThread(page, title).click();
	const paneWidth = async () => (await page.locator('aside.pane').boundingBox())?.width ?? 0;
	if (await paneWidth() < 40) await page.getByRole('button', { name: 'Toggle panel' }).click();
	await expect.poll(paneWidth).toBeGreaterThan(200);
	// The dev build stamp is not part of the list, and a reload drops an injected style, so it
	// is hidden on every open instead of once at the start.
	await page.addStyleTag({ content: '.version-overlay { display: none !important; }' });
	// The frames show the repository group open in every moment, and a reload closes
	// it again, so opening it belongs with opening the list.
	const group = page.getByRole('button', { name: /onboarding-copy/ });
	if (await group.getAttribute('aria-expanded') !== 'true') await group.click();
	await expect(group).toHaveAttribute('aria-expanded', 'true');
}

/**
 * What every frame must show, checked on the page against the list it was drawn from: the
 * pinned row first, then the rows that stay, then the rows that leave in leave-time order
 * (compared as times, so a leave day in another calendar year cannot slip), the repository
 * group open, the `Deleted` group last, no leave date on a working copy, and no dev build
 * stamp in the picture. This file draws 30 frames, so the rule runs at every shot instead of
 * being left to the fixture.
 */
async function assertDrawnAsListed(
	page: Page,
	served: Record<string, any>[],
	deletedOpen = false,
): Promise<void> {
	const drawn = await page.evaluate(() => {
		const groups = [...document.querySelectorAll('.group-row')].map((group) => ({
			label: group.querySelector('.group-label')?.textContent ?? '',
			expanded: group.getAttribute('aria-expanded'),
		}));
		const rows = [...document.querySelectorAll('.row-outer')].map((row) => ({
			name: row.querySelector('.name')?.textContent ?? '',
			meta: row.querySelector('.meta')?.textContent ?? '',
			// A row cleanup removed is greyed and opens nothing: that is how its rows read.
			removed: !!row.querySelector('.row.disabled'),
			inGroup: !!row.closest('.group-children'),
		}));
		const stamp = [...document.querySelectorAll<HTMLElement>('.version-overlay')]
			.some((node) => node.offsetParent !== null);
		return { groups, rows, stamp };
	});
	// The order rule read on the list itself. A group is placed as one block by the row that
	// leads it, so a group's children are not compared against rows outside their group.
	const listed = drawn.rows.filter((row) => !row.removed && !row.inGroup);
	const misplaced = listed.findIndex((row, index) => row.meta.startsWith('Leaves')
		&& listed.slice(index + 1).some((later) => !later.meta.startsWith('Leaves')));
	expect(misplaced, `a row that leaves sits above one that stays: ${listed
		.map((row) => `${row.name}|${row.meta}`).join(' , ')}`).toBe(-1);
	expect(listed.at(0)?.name, 'the pinned row does not lead the list').toBe('launch-checklist.md');
	// The rows that leave, in the order the picture shows them, against the times in the list
	// they were drawn from. Text order would put this year's December after next January.
	const shown = listed.filter((row) => row.meta.startsWith('Leaves')).map((row) => row.name);
	const expected = served
		.filter((node) => node.kind === 'artifact' && node.leave_date)
		.sort((a, b) => Date.parse(b.leave_date) - Date.parse(a.leave_date))
		.map((node) => node.name);
	expect(shown, 'the rows that leave are not in leave-time order').toEqual(expected);
	// A registered repository's working copy is never cleaned, so no row in the group shows one.
	expect(drawn.rows.filter((row) => row.inGroup && row.meta.startsWith('Leaves'))
		.map((row) => `${row.name}|${row.meta}`), 'a working copy shows a leave date').toEqual([]);
	expect(drawn.groups.at(-1)?.label).toContain('Deleted');
	expect(drawn.groups.at(-1)?.expanded).toBe(deletedOpen ? 'true' : 'false');
	expect(drawn.groups.find((group) => group.label.includes('onboarding-copy'))?.expanded,
		'the repository group is drawn open, as the reviewed frames show it').toBe('true');
	expect(drawn.stamp, 'the dev build stamp stays out of the frame').toBe(false);
}

for (const scheme of ['light', 'dark'] as const) {
	test.describe(`files list look frames ${scheme} (mocked list)`, () => {
		test.use({ colorScheme: scheme });
		for (const [w, h] of [[1440, 900], [393, 852], [320, 568]] as const) {
			test(`look-only frames at ${w} ${scheme}`, async ({ page, request }, info) => {
				test.skip(info.project.name !== 'chromium-desktop' || !framesOut);
				test.setTimeout(120_000);
				fs.mkdirSync(framesOut, { recursive: true });

				// The pane's own read is answered here and nowhere else; the rest of the app is live.
				let answer = payload();
				// Each test names its own chat: several tests in this file draw the same list, so a
				// shared title would let a click land on another one's pane.
				const sessionTitle = `Look prep ${w} ${scheme}`;
				const sessionId = await createSession(request, sessionTitle);
				await page.route(`**/api/threads/${sessionId}/artifacts**`, (route) => route.fulfill({ json: answer }));

				await page.setViewportSize({ width: w, height: h });
				await openSessionList(page, sessionTitle, w);
				const shot = async (name: string, deletedOpen = false) => {
					await assertDrawnAsListed(page, answer.nodes, deletedOpen);
					const file = path.join(framesOut, `${name}-${w}-${scheme}.png`);
					return w > 768
						? page.locator('aside.pane').screenshot({ path: file, animations: 'disabled' })
						: page.screenshot({ path: file, animations: 'disabled' });
				};
				const rowOf = (name: string) => page.locator('.row-outer').filter({ hasText: name });

				// Four different days in one column, and the rows that stay showing change times.
				await expect(rowOf('vendor-contacts.md').locator('.meta')).toHaveText(`Leaves ${localDay(10)}`);
				await expect(rowOf('pricing-comparison.md').locator('.meta')).toHaveText(`Leaves ${localDay(6)}`);
				await expect(rowOf('customer-interview-notes-november-round-two.md').locator('.meta'))
					.toHaveText(`Leaves ${localDay(4)}`);
				await expect(rowOf('draft-press-release.md').locator('.meta')).toHaveText(`Leaves ${localDay(1)}`);
				await expect(rowOf('welcome-email.md').locator('.meta')).toHaveText(/ago|just now/);
				await expect(rowOf('faq.md').locator('.meta')).toHaveText(/ago/);
				await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
				await page.mouse.move(0, 0);
				await shot('a-rest');

				await openRowMenu(page, rowOf('pricing-comparison.md'));
				await expect(page.getByRole('menuitem', { name: 'Keep' })).toBeVisible();
				await shot('b-menu');
				await page.keyboard.press('Escape');

				// The same list with that row kept: no date, and its place among the rows that stay.
				// The pane re-reads on a fresh open, because a reload lands on the landing, not here.
				answer = payload(true);
				await page.reload();
				await openSessionList(page, sessionTitle, w);
				await expect(rowOf('pricing-comparison.md').locator('.meta')).not.toHaveText(/Leaves/);
				await page.mouse.move(0, 0);
				await shot('c-kept');

				await openRowMenu(page, rowOf('q4-budget.csv'));
				await expect(page.getByRole('menuitem', { name: 'Keep' })).toHaveCount(0);
				await shot('d-menu-kept');
				await page.keyboard.press('Escape');

				await page.getByRole('button', { name: /Deleted/ }).click();
				await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
				await page.mouse.move(0, 0);
				const deleted = page.locator('.group-children').last();
				await expect(deleted.locator('.row.disabled .name')).toHaveText([
					'scratch-numbers.csv', 'old-agenda.md', 'supplier-list-2025.md',
				]);
				await deleted.locator('.row-outer').last().scrollIntoViewIfNeeded();
				await shot('e-deleted', true);
			});
		}
	});
}
