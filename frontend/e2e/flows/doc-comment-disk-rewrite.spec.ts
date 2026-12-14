import fs from 'node:fs';
import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createComment, seedLiveDocument } from '../support/liveDocument';
import { storedComments } from '../support/liveCommentProof';

test.use({ seedPerTest: true });

/**
 * A write outside the file tools (a shell command, an editor) replaces the sentence a comment is on with a different
 * sentence that shares a few words and letters. The comment must read as text gone (orphaned); it must never move onto
 * the neighbouring words. This is the control with the page closed (no live session at all), where a stored comment is
 * re-anchored against the new file; the same write with the page open is not covered here.
 */

const QUOTE = 'The lamp is yours now.';
const bodyOf = (stamp: string) => `# Disk ${stamp}\n\nlead ${stamp}\n\nRow one stays. ${QUOTE} When the day ends, the lamp goes out.\n\ntail ${stamp}\n`;
const rewrittenOf = (stamp: string) => bodyOf(stamp).replace(`stays. ${QUOTE}`, 'stays, and you now hold the lamp.');

test.beforeEach(({}, info) => { test.skip(info.project.name !== 'chromium-desktop', 'Server behavior; one layout is enough.'); });

test('@surface:live-document a sentence reworded away by a write outside the file tools reads as text gone, page closed (no live session)', async ({ request }) => {
	test.setTimeout(120_000);
	const stamp = `${Date.now()}`;
	const document = await seedLiveDocument(request, `disk-closed-${stamp}`, bodyOf(stamp));
	await createComment(request, document, QUOTE, `comment ${stamp}`);
	fs.writeFileSync(document.docPath, rewrittenOf(stamp));
	await expect.poll(async () => (await storedComments(request, document)).length).toBe(1);
	await new Promise(resolve => setTimeout(resolve, 3_000));
	const [comment] = await storedComments(request, document);
	expect(comment.orphaned === true, `stored ${JSON.stringify(comment)}`).toBe(true);
});
