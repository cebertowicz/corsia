import path from 'node:path';
import { expect } from '@playwright/test';
import { test } from '../support/test';
import { TEST_SESSION_TOKEN, TEST_TOKEN } from '../support/corsia';
import { isolatedDb } from '../support/heldComments';
import { openDetails } from '../support/documentBar';
import { ownerItem, rolePicker } from '../support/documentOwnerSupervisor';

/** The person gives an instruction file they own to its lead agent and takes it back, on a new install, whose lead agent is only named as lead, with a leftover account row. */
for (const [label, width, height, project] of [
	['wide', 1440, 900, 'chromium-desktop'],
	['phone', 393, 852, 'chromium-mobile'],
] as const) {
	test(`the person gives an instruction file to the lead agent and takes it back, at ${label}`, async ({ page, request }, info) => {
		test.skip(info.project.name !== project);
		await page.setViewportSize({ width, height });
		isolatedDb(["connection.execute(\"INSERT OR IGNORE INTO users (id,password_hash,created_at,password_changed_at) VALUES ('leftover','x','2026-01-01','2026-01-01')\")"]);
		const params = { token: TEST_TOKEN };
		const lead = (await (await request.get('/api/corsia-agent', { params })).json()).thread_id as string;
		const roots = (await (await request.get('/api/files/tree', { params })).json()).roots;
		const workspace = roots.find((root: { kind: string }) => root.kind === 'workspace').path as string;
		const docPath = path.join(workspace, 'context', `Garden notes ${label}.md`);
		const made = await request.put('/api/files/content', { params, data: { path: docPath, text: '# Garden notes\n\nMeet on the corner lot on Saturday.\n', thread_id: lead, create: true, description: 'Notes for the garden.' } });
		expect(made.ok(), await made.text()).toBeTruthy();
		const artifact = (await made.json()).artifact.id as string;
		const taken = await request.put(`/api/artifacts/${artifact}/ownership`, { params: { token: TEST_SESSION_TOKEN }, data: { owner: 'user' } });
		expect(taken.ok(), await taken.text()).toBeTruthy();

		await page.addInitScript(({ lead, artifact, docPath }) => {
			localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({ threads: { [lead]: { tabs: [{ instanceId: 'garden-notes', artifactId: artifact, path: docPath, title: 'Garden notes.md', loadedRevision: null, latestRevision: null, status: 'loading' }], activeTabId: 'garden-notes', visible: true, activeSurface: 'artifact' } } }));
		}, { lead, artifact, docPath });
		await page.goto(`/?${new URLSearchParams({ token: TEST_SESSION_TOKEN })}`);
		await expect(page.locator('.cm-content .cm-md-h1')).toBeVisible({ timeout: 30_000 });
		await openDetails(page);
		await expect(ownerItem(page)).toHaveAccessibleName('Owner: You');

		await ownerItem(page).click();
		const picker = rolePicker(page);
		await expect(picker.getByRole('option')).toHaveCount(2);
		await expect(picker.locator('p.note')).toHaveCount(0);
		if (process.env.GIVE_BACK_OUT) await page.screenshot({ path: `${process.env.GIVE_BACK_OUT}/list-${label}.png` });
		await picker.locator(`[id="owner-options-option-${lead}"]`).click();
		await expect(picker).toHaveCount(0);
		await expect(ownerItem(page)).toHaveAccessibleName('Owner and supervisor: CORSIA');
		if (process.env.GIVE_BACK_OUT) await page.screenshot({ path: `${process.env.GIVE_BACK_OUT}/given-${label}.png` });

		await ownerItem(page).click();
		await picker.getByRole('option', { name: /^You$/ }).click();
		await expect(ownerItem(page)).toHaveAccessibleName('Owner: You');
	});
}
