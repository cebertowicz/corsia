import { inResolved, replyField, resolvedEntry, resolvedList, showAllThreads, openComments } from '../support/commentDrawer';
import { test } from '../support/test';
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { TEST_TOKEN } from '../support/corsia';
import { createComment, documentCount, renderedCount, seedLiveDocument, serverText, typeAtDocumentEnd, type LiveDocument } from '../support/liveDocument';
import {
	agentComment, holdPositionsAnswer, holdRequest, layouts, markTexts, openLivePair, recordMarkTexts, reviewerThread, suggest, textDigest, watchPlacementReports,
} from '../support/liveConcurrency';
import { enterDocumentEdit } from '../support/documentReading';

/**
 * Design 4.2 acceptance on the real editor, marks and cards: concurrent typing, overlapping suggestions,
 * a positions answer outlived by a local edit, and a reply open while Accept is in flight. The document,
 * comments, suggestions and placement owners stay real; the only controls delay real traffic: one decision
 * request held before it reaches the server, or one real positions answer held, unmodified, on its way back.
 */

async function expectConverged(pages: Page[], document: LiveDocument, request: Parameters<typeof serverText>[0], once: string[], absent: string[] = []): Promise<void> {
	for (const page of pages) {
		for (const text of once) await expect.poll(() => renderedCount(page, text), { message: `${text} renders once` }).toBe(1);
		for (const text of absent) await expect.poll(() => renderedCount(page, text), { message: `${text} is gone` }).toBe(0);
		for (const text of absent) await expect.poll(() => documentCount(page, text), { message: `${text} is gone from the document, not only from view` }).toBe(0);
	}
	await expect.poll(async () => {
		const file = await serverText(request, document);
		return [...once.map(text => file.split(text).length - 1), ...absent.map(text => file.split(text).length - 1)];
	}, { timeout: 20_000, message: 'the file holds the converged text' }).toEqual([...once.map(() => 1), ...absent.map(() => 0)]);
}

async function personSuggestion(request: APIRequestContext, document: LiveDocument, quote: string, replacement: string, body: string) {
	const from = document.body.indexOf(quote);
	expect(from).toBeGreaterThanOrEqual(0);
	const response = await request.post(`/api/artifacts/${document.artifactId}/comments`, {
		params: { token: TEST_TOKEN },
		data: { body, anchor_text: quote, replacement, from_off: from, to_off: from + quote.length, delivery_policy: 'immediate' },
	});
	expect(response.ok(), await response.text()).toBeTruthy();
	return (await response.json()).comment as { id: string; author: string };
}

async function expectOverlapRefusal(request: APIRequestContext, document: LiveDocument, reviewerId: string, existingId: string) {
	const response = await request.post('/api/delegation/docs/comments', {
		params: { token: TEST_TOKEN },
		data: { artifact_id: document.artifactId, quote: 'brown fox jumps', replacement: 'brown dog jumps', body: 'Overlapping', as_session_id: reviewerId },
	});
	expect(response.status()).toBe(409);
	expect((await response.json()).detail).toContain(`This overlaps an open suggestion (${existingId})`);
}

function drawerRow(page: Page, id: string): Locator {
	return page.getByRole('region', { name: 'Document comments', exact: true }).locator(`[data-comment-id="${id}"]`);
}

for (const [width, height, project] of layouts) {
	test(`@surface:live-document typing keeps its place while a remote edit and a comment load arrive at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		let typed = ` typed while others work ${stamp}`;
		const remote = `remote ${stamp}`;
		const quote = `late quote ${stamp}`;
		const document = await seedLiveDocument(request, `typing-${stamp}`, `# Typing ${stamp}\n\nalpha line ${stamp}\n\n${quote}\n\nomega line ${stamp}\n`);
		const pair = await openLivePair(browser, document, width, height);
		try {
			const { reader, writer } = pair;
			const reports = watchPlacementReports(reader);
			const editor = reader.locator('.cm-content');
			await expect(reader.locator('.cm-comment-anchor')).toHaveCount(0);
			// A touch opening is Reading; press Edit before either page types or selects by key.
			await enterDocumentEdit(reader);
			await enterDocumentEdit(writer);
			await editor.locator('.cm-line').filter({ hasText: `alpha line ${stamp}` }).click();
			await reader.keyboard.press('End');
			const inputCount = await editor.evaluateHandle((element) => {
				let count = 0;
				// CodeMirror handles beforeinput itself on mobile, so observe it before the editor handles it.
				document.addEventListener('beforeinput', (event) => {
					if (event.target instanceof Node && element.contains(event.target)) count += 1;
				}, true);
				return () => count;
			});
			await reader.keyboard.type(typed);
			async function typeWhile(label: string, remoteAction: () => Promise<void>) {
				const before = await inputCount.evaluate((count) => count());
				let finished = false;
				await Promise.all([
					remoteAction().finally(() => { finished = true; }),
					(async () => {
						for (let step = 0; !finished && step < 1000; step++) {
							await reader.keyboard.type(' work');
							typed += ' work';
						}
						expect(finished, `${label} arrived while typing`).toBe(true);
					})(),
				]);
				expect(await inputCount.evaluate((count) => count()), `local input while ${label}`).toBeGreaterThan(before);
			}
			await typeWhile('the remote edit arrives', async () => {
				await typeAtDocumentEnd(writer, remote);
				await expect(editor).toContainText(remote);
			});
			await typeWhile('the comment loads', async () => {
				// Create from the other reader's live selection, not offsets in the original seed text.
				await writer.locator('.cm-line').filter({ hasText: quote }).click();
				await writer.keyboard.press('Home');
				await writer.keyboard.press('Shift+End');
				await writer.locator('.sel-comment').click();
				await writer.getByPlaceholder('Comment, or @ to tag an agent').fill(`Late ${stamp}`);
				await writer.getByRole('button', { name: 'Comment', exact: true }).last().click();
				await expect(reader.getByRole('button', { name: /^1 comment\b/ })).toBeVisible();
			});

			// The caret never moved: the next key lands right after the typed text, and focus stayed in the editor.
			await reader.keyboard.type('!');
			await expect(editor.locator('.cm-line').filter({ hasText: `alpha line ${stamp}${typed}!` })).toHaveCount(1);
			await expect(editor).toBeFocused();
			await expectConverged([reader, writer], document, request, [`${typed}!`, remote]);
			// The comment load raced the typing and the remote edit; its mark lands on the quote alone.
			await expect.poll(() => markTexts(reader)).toEqual([quote]);
			await expect.poll(() => markTexts(writer)).toEqual([quote]);
			await expect(reader.getByText('Couldn’t find its place')).toHaveCount(0);
			expect(reports(), 'a clean tab never reports a placement mismatch').toEqual([]);
			await reader.screenshot({ path: testInfo.outputPath(`live-typing-comment-load-${width}.png`) });
		} finally {
			await pair.close();
		}
	});

	test(`@surface:live-document a positions answer outlived by a local edit is never applied to the changed text at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		const quote = `held quote ${stamp}`;
		const shift = `shifted ${stamp} `;
		const document = await seedLiveDocument(request, `stale-${stamp}`, `# Stale ${stamp}\n\nlead line ${stamp}\n\n${quote}\n`);
		const agent = await reviewerThread(request, stamp);
		let hold!: Awaited<ReturnType<typeof holdPositionsAnswer>>;
		const pair = await openLivePair(browser, document, width, height, async context => { hold = await holdPositionsAnswer(context); });
		try {
			const { reader, writer } = pair;
			const reports = watchPlacementReports(reader);
			const shown = await recordMarkTexts(reader);
			const before = await serverText(request, document);
			hold.arm();
			await agentComment(request, document, agent.id, quote, `Held ${stamp}`);
			await expect.poll(() => hold.held()?.seq ?? null, { timeout: 20_000, message: 'the real answer to the comment load is held' }).not.toBeNull();
			const answer = hold.held()!;
			expect(answer.store_id).toBeTruthy();
			expect(hold.asks(), 'it answers an ask this page sent').toContain(answer.seq);
			expect(answer.digest, 'the held answer describes the text before the edit').toBe(await textDigest(before));
			expect(await markTexts(reader)).toEqual([]);

			// While the answer is held, the reader changes the real text ahead of the quote, shifting every offset.
			const editor = reader.locator('.cm-content');
			// A touch opening is Reading; press Edit before the reader types.
			await enterDocumentEdit(reader);
			await editor.locator('.cm-line').filter({ hasText: `lead line ${stamp}` }).click();
			await reader.keyboard.press('Home');
			await reader.keyboard.type(shift);
			await expect(editor.locator('.cm-line').filter({ hasText: `${shift}lead line ${stamp}` })).toHaveCount(1);
			await expect.poll(() => serverText(request, document), { timeout: 20_000 }).toContain(`${shift}lead line`);
			expect(await textDigest(await serverText(request, document)), 'the real text no longer matches the held answer').not.toBe(answer.digest);
			expect(await markTexts(reader)).toEqual([]);

			const asked = hold.asks().length;
			hold.release();
			await expect.poll(() => hold.asks().slice(asked).filter(seq => seq > answer.seq!).length, {
				timeout: 20_000, message: 'the page asks again instead of using the outlived answer' }).toBeGreaterThan(0);
			await expect.poll(() => markTexts(reader), { timeout: 20_000 }).toEqual([quote]);
			const everShown = await shown();
			expect(everShown.length).toBeGreaterThan(0);
			expect(everShown.filter(text => !text || !quote.includes(text)), 'no mark was ever drawn on other text').toEqual([]);
			expect(reports(), 'a tab with local edits never reports a placement mismatch').toEqual([]);
			await expectConverged([reader, writer], document, request, [`${shift}lead line ${stamp}`, quote]);
			await expect.poll(() => markTexts(writer)).toEqual([quote]);
			await reader.screenshot({ path: testInfo.outputPath(`live-outlived-positions-${width}.png`) });
		} finally {
			await pair.close();
		}
	});

	test(`@surface:live-document overlapping suggestions accept and reject without duplicate text at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		const sentence = `The quick brown fox jumps ${stamp}.`;
		const document = await seedLiveDocument(request, `overlap-${stamp}`, `# Overlap ${stamp}\n\n${sentence}\n\nwriter line ${stamp}\n`);
		const reviewer = await reviewerThread(request, stamp);
		const red = await personSuggestion(request, document, 'quick brown fox', 'quick red fox', `Red ${stamp}`);
		await expectOverlapRefusal(request, document, reviewer.id, red.id);
		const dog = await personSuggestion(request, document, 'brown fox jumps', 'brown dog jumps', `Dog ${stamp}`);
		const pair = await openLivePair(browser, document, width, height);
		try {
			const { reader, writer } = pair;
			const remote = `remote ${stamp}`;
			await typeAtDocumentEnd(writer, remote);
			await expect(reader.locator('.cm-content')).toContainText(remote);
			await openComments(reader, /^2 comments\b/);
			await showAllThreads(reader.getByRole('region', { name: 'Document comments', exact: true }));
			await drawerRow(reader, red.id).getByRole('button', { name: /^Accept(:|$)/ }).click();
			// A decided suggestion leaves the open cards for the Resolved list.
			await inResolved(reader.getByRole('region', { name: 'Document comments', exact: true }), () => expect(resolvedList(reader).locator(`[data-comment-id="${red.id}"]`).getByRole('region', { name: /^accepted suggestion by / })).toBeVisible());
			// The accepted replacement removed the overlapping suggestion's quote, so it can no longer be accepted.
			await expect(drawerRow(reader, dog.id)).toContainText("The text doesn't match this suggestion.");
			await expect(drawerRow(reader, dog.id).getByRole('button', { name: /^Accept(:|$)/ })).toBeDisabled();
			await drawerRow(reader, dog.id).getByRole('button', { name: /^Reject(:|$)/ }).click();
			await inResolved(reader.getByRole('region', { name: 'Document comments', exact: true }), () => expect(resolvedList(reader).locator(`[data-comment-id="${dog.id}"]`).getByRole('region', { name: /^rejected suggestion by / })).toBeVisible());
			await expectConverged([reader, writer], document, request, [`The quick red fox jumps ${stamp}.`, remote], ['brown', 'dog jumps']);
			await reader.screenshot({ path: testInfo.outputPath(`live-overlap-decided-${width}.png`) });
		} finally {
			await pair.close();
		}
	});

	test(`@surface:live-document accept-all over overlapping suggestions applies one and skips the other at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		const document = await seedLiveDocument(request, `overlap-all-${stamp}`, `# Overlap all ${stamp}\n\nThe quick brown fox jumps ${stamp}.\n`);
		const reviewer = await reviewerThread(request, stamp);
		const red = await personSuggestion(request, document, 'quick brown fox', 'quick red fox', `Red ${stamp}`);
		await expectOverlapRefusal(request, document, reviewer.id, red.id);
		const dog = await personSuggestion(request, document, 'brown fox jumps', 'brown dog jumps', `Dog ${stamp}`);
		const pair = await openLivePair(browser, document, width, height);
		try {
			const { reader, writer } = pair;
			await openComments(reader, /^2 comments\b/);
			const drawer = reader.getByRole('region', { name: 'Document comments', exact: true });
			await showAllThreads(drawer);
			await drawer.getByRole('button', { name: 'Accept suggestions', exact: true }).click();
			// The skipped note belongs to this opening of the list; on a phone, reaching "Resolved" closes the sheet, which clears it.
			await expect(drawer.getByText('1 skipped', { exact: true })).toBeVisible();
			await inResolved(drawer, () => expect(resolvedList(reader).locator(`[data-comment-id="${red.id}"]`).getByRole('region', { name: /^accepted suggestion by / })).toBeVisible());
			await expect(drawerRow(reader, dog.id).getByRole('region', { name: /^accepted suggestion by / })).toHaveCount(0);
			await expectConverged([reader, writer], document, request, [`The quick red fox jumps ${stamp}.`], ['brown', 'dog jumps']);
		} finally {
			await pair.close();
		}
	});

	test(`@surface:live-document a reply draft keeps its value, focus and selection while Accept is in flight during a remote edit at ${width}`, async ({ browser, request }, testInfo) => {
		test.skip(testInfo.project.name !== project, 'Run each layout in its matching browser mode.');
		test.setTimeout(120_000);
		const stamp = `${width}-${Date.now()}`;
		const document = await seedLiveDocument(request, `reply-accept-${stamp}`, `# Reply ${stamp}\n\nThe loose line ${stamp}.\n\nreply anchor ${stamp}\n`);
		const reviewer = await reviewerThread(request, stamp);
		const loose = await suggest(request, document, reviewer.id, 'loose line', 'tight line', `Tighten ${stamp}`);
		await createComment(request, document, `reply anchor ${stamp}`, `Reply ${stamp}`);
		const pair = await openLivePair(browser, document, width, height);
		try {
			const { reader, writer } = pair;
			await openComments(reader, /^2 comments\b/);
			const drawer = reader.getByRole('region', { name: 'Document comments', exact: true });
			await showAllThreads(drawer);
			const replyId = await drawer.locator('[data-comment-id]').filter({ hasText: `Reply ${stamp}` }).getAttribute('data-comment-id');
			expect(replyId).toBeTruthy();
			const reply = await replyField(drawerRow(reader, replyId!));
			const replyState = () => reply.evaluate(element => {
				const input = element as HTMLInputElement;
				return { value: input.value, selection: [input.selectionStart, input.selectionEnd], focused: input.ownerDocument.activeElement === input };
			});
			const draft = { value: `draft ${stamp}`, selection: [2, 5], focused: true };

			const held = await holdRequest(reader, `**/api/comments/${loose}/decision**`);
			await drawerRow(reader, loose).getByRole('button', { name: /^Accept(:|$)/ }).click();
			await held.arrived;
			await expect(drawerRow(reader, loose).getByRole('button', { name: /^Accepting(:|$)/ })).toHaveAttribute('aria-busy', 'true');
			await reply.fill(draft.value);
			await reply.evaluate(element => (element as HTMLInputElement).setSelectionRange(2, 5));
			expect(await replyState()).toEqual(draft);

			const remote = `remote ${stamp}`;
			await typeAtDocumentEnd(writer, remote);
			await expect(reader.locator('.cm-content')).toContainText(remote);
			expect(await replyState(), 'a remote edit never takes the reply draft or its focus').toEqual(draft);

			held.release();
			// The decided card moved to the Resolved list; read that from its control, since opening the list would move focus off the draft.
			await expect(resolvedEntry(drawer)).toContainText('Resolved · 1');
			await expect(drawerRow(reader, loose)).toHaveCount(0);
			await expect(reader.locator('.cm-content')).toContainText(`The tight line ${stamp}.`);
			await expect.poll(replyState, { message: 'the settled Accept and its comments load leave the draft alone' }).toEqual(draft);
			await expectConverged([reader, writer], document, request, [`The tight line ${stamp}.`, remote], ['loose line']);
			expect(await replyState()).toEqual(draft);
			await reader.screenshot({ path: testInfo.outputPath(`live-reply-during-accept-${width}.png`) });
		} finally {
			await pair.close();
		}
	});
}
