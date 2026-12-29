import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { openSuggestionDocument, type SeededReviewItem } from '../support/docSuggestions';
import { editorText, watchLiveFrames } from '../support/liveDocument';
import { openComments, showAllThreads } from '../support/commentDrawer';
import { isolatedDb } from '../support/heldComments';
import { raiseAsk } from '../support/reviewAsk';
import { settled } from '../support/reviewFixtures';

/**
 * Accepts the isolated database refuses to save, by a trigger. When the decision is refused, the text is already in the
 * document: Accept pressed again on the unchanged document never puts it in twice, and finishes once the database takes
 * the decision. When the mark before the write is refused, the document is untouched and the next Accept works.
 */
const BODY = [
	'---\nname: failed-accept\ndescription: A disposable guide.\n---',
	'# Guide',
	'The list starts here.',
	'The old gate stays shut.',
	'A closing paragraph.',
].join('\n\n') + '\n';
const ITEMS: SeededReviewItem[] = [
	{ quote: 'The list starts here.', replacement: '\nAn inserted entry arrives.', body: 'Add an entry.', insert_after: true },
	{ quote: 'The old gate', replacement: 'The old gate and the new lock', body: 'Name the lock.' },
];
const KINDS = [
	{ kind: 'insertion', index: 0, marker: 'An inserted entry arrives.' },
	{ kind: 'replacement', index: 1, marker: 'and the new lock' },
];
const count = (text: string, part: string) => text.split(part).length - 1;

const REFUSED = {
	decision: "BEFORE UPDATE OF decision ON doc_comments WHEN NEW.decision='accepted'",
	mark: 'BEFORE INSERT ON doc_suggestion_history',
};

function refuse(what: keyof typeof REFUSED): void {
	isolatedDb(['connection.execute(sys.argv[2])'],
		`CREATE TRIGGER e2e_refuse_accept ${REFUSED[what]} BEGIN SELECT RAISE(ABORT,'e2e refused the ${what}'); END`);
}
const allow = () => isolatedDb(['connection.execute(sys.argv[2])'], 'DROP TRIGGER IF EXISTS e2e_refuse_accept');

for (const editing of ['live', 'plain'] as const) {
	for (const { kind, index, marker } of KINDS) {
		test(`@flow:document-suggestions an accepted ${kind} whose decision was not saved is finished by the next Accept (${editing})`, async ({ page, request }, info) => {
			test.setTimeout(120_000);
			await page.setViewportSize(info.project.name.includes('mobile') ? { width: 393, height: 852 } : { width: 1440, height: 960 });
			const frames = watchLiveFrames(page);
			const doc = await openSuggestionDocument(page, request, BODY, ITEMS, {
				splitWidth: 900,
				// A skill's file is never opened for live editing.
				...(editing === 'plain' ? { placeAt: (owner: string, workspace: string) => {
					execFileSync('git', ['init', '-q', workspace]);
					fs.mkdirSync(path.join(workspace, 'skills', `failed-accept-${owner}`), { recursive: true });
					return `skills/failed-accept-${owner}/SKILL.md`;
				} } : {}),
			});
			await expect.poll(() => editorText(page), { timeout: 20_000 }).toContain('The old gate');
			if (editing === 'live') await expect.poll(() => frames.opened.has(doc.artifactId), { timeout: 20_000 }).toBe(true);
			expect(frames.opened.has(doc.artifactId), 'the case runs on the editing path it names').toBe(editing === 'live');
			const id = doc.ids[index];
			const shot = async (name: string) => {
				await settled(page);
				await page.screenshot({ path: path.join(process.env.UPLOAD_OUT ?? info.outputDir, `${kind}-${editing}-${name}.png`), scale: 'css' });
			};
			const press = async () => {
				await openComments(page);
				await showAllThreads(doc.drawer);
				const answered = page.waitForResponse((response) => response.request().method() !== 'GET' && response.url().includes(id));
				await doc.accept(id).click();
				return (await answered).status();
			};
			const once = async (when: string) => {
				await expect.poll(async () => count(await editorText(page), marker), { message: `on the page ${when}` }).toBe(1);
				expect(count(fs.readFileSync(doc.docPath, 'utf8'), marker), `in the file ${when}`).toBe(1);
			};
			try {
				if (index === 0) {
					const before = fs.readFileSync(doc.docPath, 'utf8');
					refuse('mark');
					expect(await press()).toBe(500);
					await expect(page.getByText('Something went wrong in CORSIA. Try again.').first()).toBeVisible();
					await shot('0-mark-refused');
					expect(fs.readFileSync(doc.docPath, 'utf8'), 'the file is untouched').toBe(before);
					allow();
				}
				refuse('decision');
				for (const [name, when] of [['1-refused', 'after the first refusal'], ['2-refused-again', 'after the second']]) {
					expect(await press()).toBe(409);
					await shot(`${name}-as-answered`);
					await openComments(page);
					await shot(name);
					await once(when);
				}
				allow();
				expect(await press()).toBe(200);
				await expect(doc.row(id), 'its card leaves the open comments').toHaveCount(0);
				await once('once accepted');
				await shot('3-accepted');
			} finally {
				allow();
			}
		});
	}
}

test('@flow:document-suggestions an Approve whose decisions were not saved is finished by the next Approve', async ({ page, request }, info) => {
	test.setTimeout(120_000);
	await page.setViewportSize(info.project.name.includes('mobile') ? { width: 393, height: 852 } : { width: 1440, height: 960 });
	const doc = await openSuggestionDocument(page, request, BODY, ITEMS, {
		splitWidth: 900,
		beforeOpen: async ({ ownerId, artifactId }) => raiseAsk(ownerId, artifactId, 'Please review the two suggestions.'),
	});
	const approve = page.getByRole('region', { name: 'Review request' }).getByRole('button', { name: 'Approve', exact: true });
	await expect(approve).toBeVisible({ timeout: 20_000 });
	const shot = async (name: string) => {
		await settled(page);
		await page.screenshot({ path: path.join(process.env.UPLOAD_OUT ?? info.outputDir, `approve-${name}.png`), scale: 'css' });
	};
	const once = async () => {
		for (const { marker } of KINDS) {
			await expect.poll(async () => count(await editorText(page), marker)).toBe(1);
			expect(count(fs.readFileSync(doc.docPath, 'utf8'), marker)).toBe(1);
		}
	};
	try {
		refuse('decision');
		await approve.click();
		await expect(page.getByText('Couldn’t accept the suggestions. Try again.').first()).toBeVisible();
		await shot('1-refused');
		await once();
		allow();
		await approve.click();
		await expect(approve).toHaveCount(0);
		await once();
		await shot('2-approved');
	} finally {
		allow();
	}
});
