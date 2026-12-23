import fs from 'node:fs';
import path from 'node:path';
import { test } from '../support/test';
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { TEST_TOKEN } from '../support/corsia';
import { closeResolved, openComments, openResolved, resolvedEntry } from '../support/commentDrawer';
import { isolatedDb } from '../support/imageRegionComments';
import { anchorPassage, comment, deleteSeededThreads, journey, open, seed, settled, shot, type Case, type Doc } from '../support/reviewFixtures';

/**
 * The comments drawer in each state a person can reach, on the real composed canvas: the inline drawer
 * (pane closed), the sheet contained by the document column (default layout and phone), and the phone
 * sheet. Each journey asserts its state and saves a whole-screen frame named rs-<n> for design review.
 */
const FINE_AND_PHONE: readonly Case[] = [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light'], ['393 dark', 'phone', 'dark']];
/** The drawer's states share one database; each case leaves it as it found it, so a late case never runs against earlier cases' threads. */
test.afterEach(({ request }) => deleteSeededThreads(request));
const drawerOf = (page: Page) => page.locator('[data-doc-comments-drawer]');
/** The list is showing its threads. Read from a thread, not the list: the margin column's own box is 0 px tall, its cards placed beside their lines. */
const listShown = (drawer: Locator) => expect(drawer.locator('[data-comment-id]').first()).toBeVisible();
const pill = (page: Page) => page.locator('[data-comments-entry]');
/** A margin card at rest is a short preview that counts its replies; picking it (by its header: its jump button lies under it) shows them. A list row or a sheet shows them already. */
async function showReplies(drawer: Locator) {
	const card = drawer.getByRole('region', { name: /^Comment by / }).first();
	if (await card.evaluate((el) => el.classList.contains('preview'))) await card.locator('.ct-head').click({ position: { x: 14, y: 10 } });
}

async function reply(request: APIRequestContext, doc: Doc, parentId: string, body: string): Promise<string> {
	const created = await request.post(`/api/artifacts/${doc.artifactId}/comments`, { params: { token: TEST_TOKEN }, data: { body, parent_id: parentId, delivery_policy: 'immediate' } });
	expect(created.ok(), await created.text()).toBeTruthy();
	return (await created.json()).comment.id as string;
}
/** A reply written by the document's agent, which is what the server counts as new for the person. */
async function agentReply(request: APIRequestContext, doc: Doc, parentId: string, body: string): Promise<string> {
	const id = await reply(request, doc, parentId, body);
	isolatedDb([
		'changed = connection.execute("UPDATE doc_comments SET author=?, author_kind=\'agent\', author_thread_id=? WHERE id=?", ("Reviewer", sys.argv[2], sys.argv[3])).rowcount',
		'assert changed == 1, changed',
	], doc.threadId, id);
	return id;
}
async function markViewed(request: APIRequestContext, doc: Doc, rootId: string, replyId: string) {
	const viewed = await request.post(`/api/artifacts/${doc.artifactId}/comments/${rootId}/viewed`, { headers: { Authorization: `Bearer ${TEST_TOKEN}` }, data: { seen_reply_id: replyId } });
	expect(viewed.ok(), await viewed.text()).toBeTruthy();
}
async function resolve(request: APIRequestContext, commentId: string) {
	const patched = await request.patch(`/api/comments/${commentId}`, { params: { token: TEST_TOKEN }, data: { resolved: true } });
	expect(patched.ok(), await patched.text()).toBeTruthy();
}
/** A document the files API reports as not writable: a generated System projection file under the workspace's .corsia folder. */
let readOnlyFileCursor = 0;
async function seedReadOnly(request: APIRequestContext, baseTitle: string): Promise<Doc> {
	const doc = await seed(request, baseTitle);
	const roots = await request.get('/api/files/tree', { params: { token: TEST_TOKEN } });
	const workspace = (await roots.json()).roots.find((root: { kind: string }) => root.kind === 'workspace').path as string;
	// The projection's own files: the files API reports every generated System resource under the
	// workspace's .corsia folder as not writable, which is the state this fixture needs.
	const contextDir = path.join(workspace, '.corsia', 'context');
	const projected = fs.readdirSync(contextDir).filter((entry) => entry.endsWith('.md')).sort();
	expect(projected.length, 'the workspace holds a projected System context file').toBeGreaterThan(0);
	// Each case takes the next projected file: registering the same path twice reuses one artifact,
	// and an earlier case's comments would then show in this case's drawer.
	expect(readOnlyFileCursor, 'every read-only case has its own projected file').toBeLessThan(projected.length);
	const name = projected[readOnlyFileCursor++], docPath = path.join(contextDir, name);
	const text = fs.readFileSync(docPath, 'utf8');
	const registered = await request.post('/api/files/register', { params: { token: TEST_TOKEN }, data: { path: docPath, thread_id: doc.threadId } });
	expect(registered.ok(), await registered.text()).toBeTruthy();
	// The fixture's own premise, checked where it is built: the files API must answer that this path is not writable.
	const revision = await request.get(`/api/files/revision?token=${TEST_TOKEN}&path=${encodeURIComponent(docPath)}`);
	expect(revision.ok(), await revision.text()).toBeTruthy();
	expect((await revision.json()).writable, `${docPath} is a System projection file`).toBe(false);
	return { ...doc, name, docPath, text, artifactId: (await registered.json()).artifact.id as string };
}
journey('filters, replies and a jump near the end of the document', FINE_AND_PHONE, async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer states ${mode} ${theme}`);
	const first = await comment(request, doc, 'Ring two should wait.', 2);
	const second = await comment(request, doc, 'Add a rollback line.', 5);
	await comment(request, doc, 'Name the owner of the last ring.', 12);
	await reply(request, doc, first, 'Agreed, ring two waits for the canary.');
	await reply(request, doc, first, 'I will move it after the canary window.');
	await resolve(request, second);
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await listShown(drawer);
	await settled(page);
	if (mode === 'phone') {
		// The sheet's heading carries the count on its Open button, beside the title, with no switch row under it.
		await expect(drawer.locator('.drawer-heading h2')).toHaveText('Comments');
		await expect(drawer.locator('.drawer-heading').getByRole('button', { name: 'Open · 2' })).toHaveAttribute('aria-pressed', 'true');
		await expect(drawer.locator('.drawer-switch')).toHaveCount(1);
		await expect(drawer.locator('.drawer-heading .drawer-switch')).toHaveCount(1);
	}
	await expect(drawer.locator('.ct-reply-count')).toContainText('2 replies');
	await showReplies(drawer);
	await expect(drawer.getByText('Agreed, ring two waits for the canary.')).toBeVisible();
	await shot(page, 'rs-13a-thread-replies-visible', info);
	await settled(page);
	// Visible text passes on a zero-height clipped box: both replies must be rendered at full height, fully inside the viewport.
	for (const text of ['Agreed, ring two waits for the canary.', 'I will move it after the canary window.']) {
		const reply = drawer.getByText(text);
		await expect.poll(async () => (await reply.boundingBox())?.height ?? 0, { message: `reply "${text}" has a rendered height` }).toBeGreaterThan(12);
		await expect(reply).toBeInViewport({ ratio: 1 });
	}
	await shot(page, 'rs-13b-thread-replies-rendered', info);

	// The sheet remains modal over Details; the status switch is inside the comments drawer.
	await expect(resolvedEntry(drawer)).toContainText('Resolved · 1');
	await expect(resolvedEntry(drawer)).toHaveCount(1);
	await expect(drawer.locator('[data-drawer-filter]'), 'a text document has no filter').toHaveCount(0);
	const resolvedRegion = page.getByRole('region', { name: /^Resolved comment by / });
	if (mode === 'phone') {
		const details = page.locator('[data-document-details]');
		const box = (await details.boundingBox())!;
		const tap = () => info.project.use.hasTouch ? page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2) : page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
		await tap();
		await expect(drawer).toBeHidden();
		await tap();
		await expect(details).toHaveAttribute('aria-expanded', 'true');
		await details.click();
		await openComments(page);
		await listShown(drawer);
	}
	await openResolved(drawer);
	await expect(resolvedEntry(drawer)).toHaveAttribute('aria-pressed', 'true');
	await expect(resolvedRegion).toHaveCount(1);
	await shot(page, 'rs-14-resolved-entry-open', info);
	await closeResolved(drawer);
	await expect(page.getByRole('region', { name: /^Resolved comment by / })).toHaveCount(0);
	await expect(drawer.locator('[data-comment-jump]')).toHaveCount(2);

	// A writable open thread shows its reply field in place; a margin card beside the text shows it only once picked.
	const firstCard = drawer.getByRole('region', { name: /^Comment by / }).first();
	const field = firstCard.locator('.ct-input');
	if (!(await field.count())) await firstCard.locator('.ct-head').click({ position: { x: 14, y: 10 } });
	await expect(field).toBeVisible();
	await expect(field).toBeInViewport();
	await shot(page, mode === 'phone' ? 'rs-16-reply-open-touch' : 'rs-16-reply-open-fine-pointer', info);

	// A quote near the end of the document scrolls the document under the drawer and keeps that thread's Reply in view.
	// A margin card is picked by its header (its jump button lies under it); a sheet row by its jump button.
	const last = mode === 'phone' ? drawer.locator('[data-comment-jump]').last() : drawer.getByRole('region', { name: /^Comment by / }).last().locator('.ct-head');
	await last.click(mode === 'phone' ? undefined : { position: { x: 14, y: 10 } });
	await settled(page);
	await expect(page.locator('.cm-content')).toContainText('Step 12:');
	await listShown(drawer);
	// The sheet keeps every writable open thread's reply field; the margin column only the picked card's. The picked thread stays in view.
	await expect.poll(() => drawer.locator('.ct-input').count()).toBe(mode === 'phone' ? 2 : 1);
	// The sheet owns scrolling, so the reply must be fully contained in its scrollport; a margin card is drawn on the
	// document and scrolls with it, so there the document's scrollport holds it. Browser-viewport containment is unrelated
	// once the document has scrolled underneath it.
	const replyField = drawer.locator('.ct-input').last();
	await expect.poll(() => replyField.evaluate((input) => {
		const list = input.closest<HTMLElement>('.cm-scroller') ?? input.closest<HTMLElement>('.drawer-comments')!;
		const replyRect = input.getBoundingClientRect();
		const listRect = list.getBoundingClientRect();
		return replyRect.top >= listRect.top - 1 && replyRect.bottom <= listRect.bottom + 1;
	})).toBe(true);
	await shot(page, 'rs-17-quote-jump-near-document-end', info);
});

journey('a long author name never breaks the row', [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light']], async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer long name ${mode} ${theme}`);
	const id = await comment(request, doc, 'Please confirm the rollback owner before the final ring.', 3);
	isolatedDb([
		'changed = connection.execute("UPDATE doc_comments SET author=?, author_kind=\'agent\', author_thread_id=? WHERE id=?", ("Platform Reliability Release Coordination Agent", sys.argv[2], sys.argv[3])).rowcount',
		'assert changed == 1, changed',
	], doc.threadId, id);
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await expect(drawer.getByRole('region', { name: /^Comment by Platform Reliability/ })).toBeVisible();
	await settled(page);
	const row = drawer.getByRole('region', { name: /^Comment by / }).first();
	const overflow = await row.evaluate((el) => {
		const card = el.getBoundingClientRect();
		const controls = [...el.querySelectorAll<HTMLElement>('.ct-act, .ct-time, [data-comment-time]')];
		return { scrollW: el.scrollWidth, clientW: el.clientWidth, outside: controls.filter((c) => c.getBoundingClientRect().right > card.right + 0.5).length };
	});
	expect(overflow.scrollW, 'no sideways overflow').toBeLessThanOrEqual(overflow.clientW + 1);
	expect(overflow.outside, 'every row control stays inside the card').toBe(0);
	await shot(page, 'rs-18-long-author-name', info);
});

journey('the empty and the resolved-empty drawer', FINE_AND_PHONE, async ({ page, request, info, mode, theme }) => {
	const empty = await seed(request, `Drawer empty ${mode} ${theme}`);
	await open(page, empty, mode, theme);
	await expect(pill(page)).toBeEnabled();
	await openComments(page);
	await expect(drawerOf(page).getByText('No comments yet.')).toBeVisible();
	await settled(page);
	await shot(page, 'rs-19-empty', info);
});

journey('with nothing resolved the drawer shows an empty Resolved view and no filter', [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light']], async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer resolved empty ${mode} ${theme}`);
	await comment(request, doc, 'Ring two should wait.', 2);
	await comment(request, doc, 'Add a rollback line.', 5);
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await expect(drawer.locator('[data-comment-jump]')).toHaveCount(2);
	await expect(resolvedEntry(drawer)).toBeVisible();
	await expect(resolvedEntry(drawer)).toContainText('Resolved · 0');
	await expect(drawer.locator('[data-drawer-filter]')).toHaveCount(0);
	await openResolved(drawer);
	await expect(drawer.getByText('No resolved comments.')).toBeVisible();
	await settled(page);
	await shot(page, 'rs-20-nothing-resolved', info);
});

journey('a read-only document lists comments without writing controls', [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light']], async ({ page, request, info, mode, theme }) => {
	const doc = await seedReadOnly(request, `Drawer read only ${mode} ${theme}`);
	// The comment anchors into a passage that is really in the projection file.
	const first = await comment(request, doc, 'Ring two should wait.', undefined, anchorPassage(doc.text));
	await reply(request, doc, first, 'Agreed, ring two waits for the canary.');
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await expect(drawer.locator('.ct-reply-count')).toContainText('1 reply');
	await showReplies(drawer);
	await expect(drawer.getByText('Agreed, ring two waits for the canary.')).toBeVisible();
	await expect(drawer.locator('.ct-act:visible'), 'no reply, agree or resolve control').toHaveCount(0);
	await expect(drawer.locator('.ct-compose:visible')).toHaveCount(0);
	await settled(page);
	await shot(page, 'rs-21-read-only', info);
});

journey('a failed refresh offers Retry, and Retry reads as Loading', [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light']], async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer loading ${mode} ${theme}`);
	const first = await comment(request, doc, 'Ring two should wait.', 2);
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await listShown(drawer);
	// Refreshes of comments already shown stay quiet; only a failed read followed by Retry reads as Loading.
	let reads: 'pass' | 'fail' | 'hold' = 'pass';
	let release!: () => void;
	const held = new Promise<void>((resolveHold) => { release = resolveHold; });
	await page.route(`**/api/artifacts/${doc.artifactId}/comments*`, async (route) => {
		if (route.request().method() !== 'GET' || reads === 'pass') return route.continue();
		if (reads === 'fail') return route.abort('failed');
		await held;
		return route.continue();
	});
	try {
		reads = 'fail';
		await reply(request, doc, first, 'Agreed, ring two waits for the canary.');
		await expect(drawer.getByText(/Couldn’t load comments/)).toBeVisible({ timeout: 15_000 });
		await settled(page);
		await expect(drawer.getByText("Couldn’t load comments. Check the connection and retry.")).toBeVisible();
		await expect(drawer).not.toContainText('Failed to fetch');
		await shot(page, 'rs-22a-load-failed-retry', info);
		reads = 'hold';
		await drawer.getByRole('button', { name: 'Retry', exact: true }).click();
		await expect(drawer.getByText('Loading comments…')).toBeVisible();
		await settled(page);
		await shot(page, 'rs-22b-loading', info);
	} finally {
		release();
	}
	await expect(drawer.getByText('Loading comments…')).toBeHidden();
	await expect(drawer.locator('.ct-reply-count')).toContainText('1 reply');
});

const NEW_REPLY_CASES: readonly Case[] = [['1440 light pane closed', 'closed', 'light'], ['393 light', 'phone', 'light']];

journey('the server names the new replies, a long thread keeps only them and the latest', NEW_REPLY_CASES, async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer new replies ${mode} ${theme}`);
	const parent = await comment(request, doc, 'Ring two should wait.', 2);
	// The stamp is stubbed so the frame never depends on it; the thread keeps the marks it opened with either way.
	await page.route('**/comments/*/viewed', (route) => route.fulfill({ json: { root_id: parent, new_reply_ids: [] } }));
	if (mode === 'closed') {
		await agentReply(request, doc, parent, 'Agreed, ring two waits for the canary.');
		await agentReply(request, doc, parent, 'I will move it after the canary window.');
		await reply(request, doc, parent, 'Thanks, that works for me.');
	} else {
		const earlier = [];
		// Up to five replies show whole, so the collapse needs a longer thread.
		for (const text of ['First reply.', 'Second reply.', 'Third reply.', 'Fourth reply.', 'Fifth reply.', 'Sixth reply.']) earlier.push(await agentReply(request, doc, parent, text));
		await agentReply(request, doc, parent, 'Newest reply, not seen yet.');
		// Read through the fourth: the fifth, sixth and newest are unread.
		await markViewed(request, doc, parent, earlier[3]);
	}
	await open(page, doc, mode, theme);
	await openComments(page);
	const drawer = drawerOf(page);
	await listShown(drawer);
	await settled(page);
	if (mode === 'closed') {
		// At rest the card carries one New mark for its unread replies; picked, each new reply carries its own.
		await expect(drawer.locator('.ct-new')).toHaveCount(1);
		// Picking the card opens the thread, which stamps it viewed. Once that answer is in and painted, the picked card
		// still marks the replies it opened with.
		const stamped = page.waitForResponse((response) => response.url().includes('/viewed') && response.request().method() === 'POST');
		await showReplies(drawer);
		await stamped;
		await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
		await expect(drawer.locator('.ct-new'), 'both agent replies are new; the person\'s own is not').toHaveCount(2);
		await expect(drawer.getByText('Thanks, that works for me.')).toBeVisible();
		await shot(page, 'rs-23a-new-replies-marked', info);
	} else {
		// The list sums a long thread up: a row counting its replies and the new ones, then every unread reply in full;
		// only read replies sit behind the row.
		await expect(drawer.getByRole('button', { name: '7 replies · 3 new' })).toBeVisible();
		await expect(drawer.locator('.ct-new')).toHaveCount(3);
		for (const text of ['Fifth reply.', 'Sixth reply.', 'Newest reply, not seen yet.']) await expect(drawer.getByText(text)).toBeVisible();
		await expect(drawer.locator('.ct-reply .ct-markdown').getByRole('button', { name: 'Show more' })).toHaveCount(0);
		for (const text of ['First reply.', 'Fourth reply.']) await expect(drawer.getByText(text)).toBeHidden();
		await shot(page, 'rs-23b-earlier-replies-collapsed', info);
	}
});

journey('new replies clear once the thread is opened, and the person\'s own never mark', [['1440 light pane closed', 'closed', 'light']], async ({ page, request, mode, theme }) => {
	const doc = await seed(request, `Drawer seen replies ${mode} ${theme}`);
	const parent = await comment(request, doc, 'Ring two should wait.', 2);
	await agentReply(request, doc, parent, 'Agreed, ring two waits for the canary.');
	await reply(request, doc, parent, 'My own newest reply.');
	await open(page, doc, mode, theme);
	let stamps = 0;
	page.on('request', (req) => { if (req.url().includes('/viewed') && req.method() === 'POST') stamps++; });
	await openComments(page);
	await expect(drawerOf(page).locator('.ct-new')).toHaveCount(1);
	// Showing the thread is not opening it: the reply stays new until the person opens the thread.
	await page.waitForTimeout(1_500);
	expect(stamps).toBe(0);
	await expect(drawerOf(page).locator('.ct-new')).toHaveCount(1);
	const stamped = page.waitForResponse((response) => response.url().includes('/viewed') && response.request().method() === 'POST');
	await drawerOf(page).getByText('Ring two should wait.').click();
	await stamped;
	await open(page, doc, mode, theme);
	await openComments(page);
	await listShown(drawerOf(page));
	await expect(drawerOf(page).locator('.ct-new'), 'no New mark at rest once the replies were seen').toHaveCount(0);
	await showReplies(drawerOf(page));
	await expect(drawerOf(page).getByText('My own newest reply.')).toBeVisible();
	await expect(drawerOf(page).locator('.ct-new')).toHaveCount(0);
});

journey('a reply being typed survives someone else resolving the thread', [['1440 light pane closed', 'closed', 'light']], async ({ page, request, info, mode, theme }) => {
	const doc = await seed(request, `Drawer resolved while replying ${mode} ${theme}`);
	const parent = await comment(request, doc, 'Ring two should wait.', 2);
	await open(page, doc, mode, theme);
	// Collapsing the plan pane widens the document over its width transition; the comments surface changes between the sheet and the margin column when it ends, so open it after.
	await settled(page);
	await openComments(page);
	const drawer = drawerOf(page);
	await listShown(drawer);
	// A margin card shows its reply field only once picked, and whether the pill click or the column opening on load got there first varies, so pick the card by its header.
	const card = drawer.getByRole('region', { name: /^Comment by / }).first();
	await expect(card).toBeVisible();
	const field = card.locator('.ct-input');
	if (!(await field.count())) await card.locator('.ct-head').click({ position: { x: 14, y: 10 } });
	await expect(field).toBeVisible();
	// The picked card is still settling as it opens; type once it has, and see the text held before anyone resolves the thread.
	await settled(page);
	await field.fill('Half a reply that must not vanish.');
	await expect(field).toHaveValue('Half a reply that must not vanish.');
	await resolve(request, parent);
	await expect(drawer.locator('[data-resolved-note]')).toBeVisible();
	await expect(field).toHaveValue('Half a reply that must not vanish.');
	await settled(page);
	await shot(page, 'rs-24-resolved-while-replying', info);
});
