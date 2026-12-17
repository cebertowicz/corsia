import fs from 'node:fs';
import path from 'node:path';
import { expectCommentsShown, openComments, showAllThreads } from '../support/commentDrawer';
import { test } from '../support/test';
import { expect } from '@playwright/test';
import { createSession, loginByUrl, saveEvidenceScreenshot, TEST_TOKEN, waitForModelListLoaded } from '../support/corsia';
import { chooseThread, setEvidenceViewport } from '../support/docSuggestions';

// A workspace context file follows its owner like any document: the person accepts or rejects an agent's
// suggestions on it and can type in it.
test('@flow:context-file-suggestions the person accepts and rejects an agent\'s suggestions on a workspace context file', async ({ page, request }, testInfo) => {
	test.setTimeout(90_000);
	await setEvidenceViewport(page, testInfo);
	const stamp = Date.now();
	const params = { token: TEST_TOKEN };
	const viewerTitle = `context-viewer-${stamp}`;
	const viewerId = await createSession(request, viewerTitle);
	const reviewerId = await createSession(request, `Context Reviewer ${stamp}`);
	const tree = await request.get('/api/files/tree', { params });
	expect(tree.ok()).toBeTruthy();
	const workspace = (await tree.json()).roots.find((root: { kind: string }) => root.kind === 'workspace')?.path as string;
	const name = `e2e-notes-${testInfo.project.name}-${stamp}.md`;
	const docPath = path.join(workspace, 'context', name);
	const text = '# Team notes\n\nReplies stay short.\n\nDates use the ISO format.\n';
	fs.mkdirSync(path.dirname(docPath), { recursive: true });
	fs.writeFileSync(docPath, text);
	try {
		const ids: string[] = [];
		let artifactId = '';
		for (const [quote, replacement] of [['stay short', 'stay short and plain'], ['ISO format', 'local format']]) {
			const created = await request.post('/api/delegation/docs/comments', {
				params, data: { doc_path: docPath, quote, replacement, body: 'Suggested wording.', as_session_id: reviewerId },
			});
			expect(created.ok(), await created.text()).toBeTruthy();
			const result = await created.json();
			const comment = result.comment ?? result;
			ids.push(comment.id); artifactId = comment.artifact_id;
		}
		const [keep, drop] = ids;

		await page.addInitScript(({ viewerId, docPath, name, artifactId }) => {
			localStorage.setItem('corsia_theme', 'auto');
			localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({ threads: { [viewerId]: {
				tabs: [{ instanceId: 'context-tab', artifactId, path: docPath, title: name, loadedRevision: null, latestRevision: null, status: 'loading' }],
				activeTabId: 'context-tab', visible: true, activeSurface: 'artifact',
			} }, splitWidth: 540 }));
		}, { viewerId, docPath, name, artifactId });
		await loginByUrl(page);
		await chooseThread(page, viewerTitle);
		await waitForModelListLoaded(page);
		const editor = page.locator('.cm-content');
		await expect(editor).toContainText('Replies stay short.');

		const drawer = page.getByRole('region', { name: 'Document comments', exact: true });
		const row = (id: string) => drawer.locator(`[data-comment-id="${id}"]`);
		await openComments(page, /^2 comments\b/);
		await expectCommentsShown(drawer);
		await showAllThreads(drawer);
		const accept = row(keep).getByRole('button', { name: /^Accept(:|$)/ });
		const reject = row(drop).getByRole('button', { name: /^Reject(:|$)/ });
		await expect(accept).toBeEnabled();
		await expect(reject).toBeEnabled();
		await expect(drawer.getByRole('button', { name: 'Accept suggestions', exact: true })).toBeEnabled();
		await saveEvidenceScreenshot(page, testInfo, 'context-file-suggestions-offered', { fullPage: false });

		await accept.click();
		await expect.poll(() => fs.readFileSync(docPath, 'utf8')).toContain('Replies stay short and plain.');
		await expect(editor).toContainText('Replies stay short and plain.');
		await reject.click();
		await expect.poll(async () => {
			const listed = await request.get(`/api/artifacts/${artifactId}/comments`, { params });
			return (await listed.json()).comments.find((comment: { id: string }) => comment.id === drop)?.decision;
		}).toBe('rejected');
		expect(fs.readFileSync(docPath, 'utf8')).toContain('Dates use the ISO format.');
		await saveEvidenceScreenshot(page, testInfo, 'context-file-suggestions-decided', { fullPage: false });
	} finally {
		fs.rmSync(docPath, { force: true });
	}
});
