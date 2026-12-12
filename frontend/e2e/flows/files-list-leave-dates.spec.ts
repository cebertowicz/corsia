import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { test, expect } from '../support/test';
import type { APIRequestContext, Locator, Page } from '@playwright/test';
import { LONG_PRESS_MS } from '../../src/lib/components/ui/rowMenu.svelte';
import { createSession, loginByUrl, sidebarThread, TEST_TOKEN } from '../support/corsia';
import { isolatedDb } from '../support/heldComments';
import { createProject } from '../support/measurement-fixture';

// The Files list half of the approved keep-and-cleanup design
// (`shared/documents/DRAFT-file-keep-and-cleanup.md`, rules 5 and 6), on a seeded
// instance: every row here comes from a real pane read over files written on disk
// and marked kept through the same routes the app uses. Nothing of the pane's
// payload is mocked.
//
// The keep clock is the install's own: a temporary entry leaves 7 days after it
// last changed, a kept one 90 days after it last changed or was kept — shown only
// inside its last 14 — and nothing leaves before the rollout floor. The run moves
// the rollout date back 60 days, the state of any install past its rollout day.
//
// Each row's own label and place go on the row as its last change, next to the file on
// disk. The keep clock is not written by hand at all: it comes from the file's inode,
// and a file's entry time is max(mtime, ctime, birthtime), so an entry a run wrote
// minutes ago leaves on the same day as every other entry it wrote. That is what a
// seeded install shows, and the per-file arithmetic is the unit tests' with a fixed clock.
const DAY = 86_400_000;
const tok = encodeURIComponent(TEST_TOKEN);
const out = process.env.KEEP_FRAMES_OUT;

const daysAgo = (days: number) => new Date(Date.now() - days * DAY);
const isoDaysFromNow = (days: number) => new Date(Date.now() + days * DAY).toISOString();
/** The day a row names, read the way the row reads it: in this machine's calendar. */
const localDay = (daysFromNow: number) =>
	new Date(Date.now() + daysFromNow * DAY).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

function workspaceRoot(): string {
	const root = process.env.CORSIA_E2E_WORKSPACE
		?? path.resolve(__dirname, '..', '..', '..', '.qa', 'e2e-workspace');
	fs.mkdirSync(root, { recursive: true });
	return fs.realpathSync(root);
}

function writeFile(file: string, changed: Date): string {
	fs.mkdirSync(path.dirname(file), { recursive: true });
	fs.writeFileSync(file, `${path.basename(file)} seeded by the keep-and-cleanup spec\n`);
	fs.utimesSync(file, changed, changed);
	return file;
}

/** A file in the session's own working folder — an agent work area, so it is temporary. */
function workingFile(sessionId: string, name: string, changedDaysAgo: number): string {
	return writeFile(path.join(workspaceRoot(), '.threads', sessionId, 'working', name), daysAgo(changedDaysAgo));
}

async function register(request: APIRequestContext, file: string, sessionId: string): Promise<string> {
	const response = await request.post(`/api/files/register?token=${tok}`, {
		data: { path: file, project_id: null, thread_id: sessionId },
	});
	expect(response.ok(), `${file}: ${await response.text()}`).toBeTruthy();
	return (await response.json()).artifact.id as string;
}

/** One entry cleanup removed, recorded the way the nightly job records it. */
function seedRemoval(sessionId: string, file: string, leftDaysAgo: number): void {
	isolatedDb([
		"connection.execute('INSERT INTO file_removals(path,removed_at,owner_thread_id,is_folder,artifact_id)"
			+ " VALUES (?,?,?,0,NULL)', (sys.argv[2], sys.argv[3], sys.argv[4]))",
		"connection.execute('INSERT INTO file_removal_panes(removal_id,thread_id)"
			+ " SELECT id,? FROM file_removals WHERE path=?', (sys.argv[4], sys.argv[2]))",
	], file, isoDaysFromNow(-leftDaysAgo), sessionId);
}

/** A real repository with a real linked worktree, so the list shows a genuine group. */
async function seedWorktreeGroup(request: APIRequestContext, sessionId: string) {
	const name = `keep-pr-${sessionId.slice(0, 8)}`;
	const project = await createProject(request, name);
	const repo = path.join(fs.realpathSync(project.path), 'widget');
	writeFile(path.join(repo, 'src', 'widget.py'), new Date());
	const git = (...args: string[]) => execFileSync('git', ['-C', repo, ...args], {
		encoding: 'utf8',
		// A worker's shell hands git `user.name=` and `user.email=` as empty command-line
		// values with `useConfigOnly=true`, which outranks the repository's own config and
		// leaves a commit with no author. The identity goes in the environment, where a
		// commit reads it regardless of what the shell injected.
		env: {
			...process.env,
			GIT_AUTHOR_NAME: 'E2E', GIT_AUTHOR_EMAIL: 'e2e@corsia.test',
			GIT_COMMITTER_NAME: 'E2E', GIT_COMMITTER_EMAIL: 'e2e@corsia.test',
		},
	});
	git('init', '-q', '.');
	git('add', '-A');
	git('commit', '-q', '-m', 'widget');
	git('worktree', 'add', '-q', '-b', 'onboarding-copy', '.worktrees/onboarding-copy');
	const linked = await request.post(`/api/projects/${project.id}/repos?token=${tok}`, {
		data: { mode: 'link', path: repo },
	});
	expect(linked.ok(), await linked.text()).toBeTruthy();
	const worktree = path.join(repo, '.worktrees', 'onboarding-copy');
	const rows: Record<string, { id: string; path: string; changed: Date }> = {};
	for (const [file, hours] of [['welcome-email.md', 2], ['faq.md', 12]] as const) {
		const written = new Date(Date.now() - hours * 3_600_000);
		const seedFile = writeFile(path.join(worktree, file), written);
		rows[file] = { id: await register(request, seedFile, sessionId), path: seedFile, changed: written };
	}
	return { projectId: project.id, repo, rows };
}

/** The project and the repository claim go back with the folders the test made. */
function removeWorktreeGroup(group: { projectId: string; repo: string }): void {
	isolatedDb([
		"connection.execute('DELETE FROM project_repo_policies WHERE project_id=?', (sys.argv[2],))",
		"connection.execute('DELETE FROM projects WHERE id=?', (sys.argv[2],))",
	], group.projectId);
	fs.rmSync(path.dirname(group.repo), { recursive: true, force: true });
}

/**
 * The row's own last change, which is what the list reads for a row's label and its
 * place among the rows that stay. The keep clock is not written here: it comes from the
 * file's inode and from the keep marks the app's own routes saved.
 */
function stampChangeTimes(files: { path: string; changed: Date }[]): void {
	for (const file of files) {
		isolatedDb([
			"connection.execute('UPDATE artifact_identities SET updated_at=? WHERE path=?', (sys.argv[2], sys.argv[3]))",
			"connection.execute('UPDATE artifact_registrations SET updated_at=?"
				+ " WHERE artifact_id=(SELECT id FROM artifact_identities WHERE path=?)', (sys.argv[2], sys.argv[3]))",
		], file.changed.toISOString(), file.path);
	}
}

/** Open a row's menu the way a person does on this width: right-click, or press and hold. */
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

const STAYS = [['launch-checklist.md', 2 / 24], ['q4-budget.csv', 2]] as const;
/** name and days since it changed. Every one of them shows the same leave day, and that
 * is what a seeded install really shows: an entry's clock starts from the newest of its
 * inode's change, status-change and creation times, and a file this run wrote a minute
 * ago cannot have any of the three earlier than that. Which day a file that aged over
 * weeks shows is arithmetic the unit tests fix the clock for. */
const TEMPORARY = [['pricing-comparison.md', 1], ['customer-interview-notes-november-round-two.md', 3],
	['draft-press-release.md', 6]] as const;
/** The day today's temporary entries name: the rollout floor, 60 days past, has passed. */
const LEAVE_DAY = localDay(7);

for (const scheme of ['light', 'dark'] as const) {
	test.describe(`files list leave dates ${scheme}`, () => {
		test.use({ colorScheme: scheme });
		for (const [w, h] of [[1440, 900], [393, 852], [320, 568]] as const) {
			test(`list, menu, kept and deleted at ${w} ${scheme}`, async ({ page, request }, info) => {
				test.skip(info.project.name !== 'chromium-desktop');
				test.setTimeout(180_000);
				if (out) fs.mkdirSync(out, { recursive: true });

				isolatedDb(["connection.execute('UPDATE file_cleanup_rollout SET rolled_out_at=?', (sys.argv[2],))"],
					isoDaysFromNow(-60));

				// Each test names its own chat: several tests in this file seed a list, so a shared
				// title would let a click land on another one's rows.
				const sessionTitle = `Launch prep ${w} ${scheme}`;
				const sessionId = await createSession(request, sessionTitle);
				const workspace = workspaceRoot();
				const group = await seedWorktreeGroup(request, sessionId);
				const ids: Record<string, string> = {};
				const seeded: { path: string; changed: Date }[] = [];
				for (const row of Object.values(group.rows)) {
					ids[path.basename(row.path)] = row.id;
					// A working copy is outside every work area cleanup runs over, so it has no entry
					// and no date to show.
					seeded.push({ path: row.path, changed: row.changed });
				}
				for (const [name, days] of STAYS) {
					const file = workingFile(sessionId, name, days);
					ids[name] = await register(request, file, sessionId);
					seeded.push({ path: file, changed: daysAgo(days) });
				}
				for (const [name, days] of TEMPORARY) {
					const file = workingFile(sessionId, name, days);
					ids[name] = await register(request, file, sessionId);
					seeded.push({ path: file, changed: daysAgo(days) });
				}
				// Vendor contacts changed 80 days ago and is kept, so it sits among the rows that
				// stay and shows how long ago it changed. Its 90 days run from the file's own time,
				// which this run wrote, so no date is due yet: a kept row stays quiet until the
				// date is inside its last 14 days (FK5), which the unit tests fix the clock for.
				const vendor = workingFile(sessionId, 'vendor-contacts.md', 80);
				ids['vendor-contacts.md'] = await register(request, vendor, sessionId);
				seeded.push({ path: vendor, changed: daysAgo(80) });

				// Keeping and pinning go through the app's own routes, so the rows it writes are the
				// rows this list reads back.
				for (const name of ['launch-checklist.md', 'q4-budget.csv', 'welcome-email.md', 'faq.md',
					'vendor-contacts.md']) {
					const kept = await request.patch(`/api/artifacts/${ids[name]}/keep?token=${tok}`, {
						data: { thread_id: sessionId },
					});
					expect(kept.ok(), `keep ${name}: ${await kept.text()}`).toBeTruthy();
				}
				const pinned = await request.patch(`/api/artifacts/${ids['launch-checklist.md']}/pinned?token=${tok}`, {
					data: { thread_id: sessionId, pinned: true },
				});
				expect(pinned.ok(), await pinned.text()).toBeTruthy();

				stampChangeTimes(seeded);

				for (const [file, left] of [['scratch-numbers.csv', 9], ['old-agenda.md', 12],
					['supplier-list-2025.md', 21]] as const) {
					seedRemoval(sessionId, path.join(workspace, '.threads', sessionId, 'working', file), left);
				}

				await page.setViewportSize({ width: w, height: h });
				await loginByUrl(page);
				if (w <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
				await sidebarThread(page, sessionTitle).click();
				// On a phone the pane starts closed, so it is opened the way a person opens it.
				const paneWidth = async () => (await page.locator('aside.pane').boundingBox())?.width ?? 0;
				if (await paneWidth() < 40) await page.getByRole('button', { name: 'Toggle panel' }).click();
				await expect.poll(paneWidth).toBeGreaterThan(200);
				await page.addStyleTag({ content: '.version-overlay { display: none !important; }' });

				const shot = (name: string) => {
					if (!out) return;
					const file = path.join(out, `${name}-${w}-${scheme}.png`);
					return w > 768
						? page.locator('aside.pane').screenshot({ path: file, animations: 'disabled' })
						: page.screenshot({ path: file, animations: 'disabled' });
				};
				const rowOf = (name: string) => page.locator('.row-outer').filter({ hasText: name });

				// --- the list at rest -------------------------------------------------------------
				await expect(rowOf('launch-checklist.md').locator('.meta')).toHaveText(/ago|just now/);
				await page.getByRole('button', { name: /onboarding-copy/ }).click();
				await expect(rowOf('faq.md').locator('.meta')).toHaveText(/ago/);
				await expect(rowOf('welcome-email.md').locator('.meta')).toHaveText(/ago/);

				// Pinned first, then what stays by last change, then what leaves; the group is
				// placed by the row that leads it. The three rows that leave share one day here,
				// and the order says nothing about rows that leave on the same day, so their set is
				// asserted rather than their order.
				const order = await page.locator('.row-outer .name').allTextContents();
				expect(order.slice(0, 5)).toEqual([
					'launch-checklist.md', 'welcome-email.md', 'faq.md', 'q4-budget.csv', 'vendor-contacts.md',
				]);
				expect(order.slice(5).sort()).toEqual([
					'customer-interview-notes-november-round-two.md', 'draft-press-release.md',
					'pricing-comparison.md',
				].sort());
				await expect(page.locator('.group-row .group-label')).toHaveText(['onboarding-copy · onboarding-copy', 'Deleted']);
				await expect(page.locator('.group-row').last()).toHaveAttribute('aria-expanded', 'false');
				await expect(page.locator('.group-row').last().locator('.group-count')).toHaveText('3');

				await expect(rowOf('pricing-comparison.md').locator('.meta')).toHaveText(`Leaves ${LEAVE_DAY}`);
				await expect(rowOf('customer-interview-notes-november-round-two.md').locator('.meta'))
					.toHaveText(`Leaves ${LEAVE_DAY}`);
				await expect(rowOf('draft-press-release.md').locator('.meta')).toHaveText(`Leaves ${LEAVE_DAY}`);
				// Kept 80 days ago, but the file it points at was written by this run, so its 90 days
				// run from now: a row keeps its quiet look until the date is genuinely close.
				await expect(rowOf('vendor-contacts.md').locator('.meta')).toHaveText(/ago/);
				await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
				await page.mouse.move(0, 0);
				await shot('a-rest');

				// --- the row menu: Keep first, and only where there is a date to remove ----------
				const temporary = rowOf('pricing-comparison.md');
				await openRowMenu(page, temporary);
				await expect(page.getByRole('menuitem', { name: 'Keep' })).toBeVisible();
				await expect(page.getByRole('menuitem', { name: 'Pin to pane' })).toBeVisible();
				await expect(page.getByRole('menuitem', { name: 'Remove from pane' })).toBeVisible();
				await shot('b-menu');

				// --- after Keep: the date is gone, and the row takes its place among what stays ---
				await page.getByRole('menuitem', { name: 'Keep' }).click();
				await expect(temporary.locator('.meta')).not.toHaveText(/Leaves/);
				await page.mouse.move(0, 0);
				await shot('c-kept');

				await openRowMenu(page, rowOf('q4-budget.csv'));
				await expect(page.getByRole('menuitem', { name: 'Keep' })).toHaveCount(0);
				await expect(page.getByRole('menuitem', { name: 'Pin to pane' })).toBeVisible();
				await shot('d-menu-kept');
				await page.keyboard.press('Escape');

				// --- Deleted: what left, and the day it left -------------------------------------
				await page.getByRole('button', { name: /Deleted/ }).click();
				await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur());
				await page.mouse.move(0, 0);
				const deleted = page.locator('.group-children').last();
				await expect(deleted.locator('.row.disabled .name')).toHaveText([
					'scratch-numbers.csv', 'old-agenda.md', 'supplier-list-2025.md',
				]);
				await expect(deleted.locator('.row.disabled')).toHaveCount(3);
				await expect(deleted.locator('button.row.openable')).toHaveCount(0);
				await expect(deleted.locator('.sr-only').first()).toHaveText(`Deleted ${localDay(-9)}`);
				await expect(deleted.locator('.row').first().locator('.meta')).toHaveText(localDay(-9));
				await deleted.locator('.row-outer').last().scrollIntoViewIfNeeded();
				await shot('e-deleted');

				removeWorktreeGroup(group);
			});
		}
	});
}
