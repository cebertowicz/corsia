import { test, expect } from '../support/test';
import { createThread, loginByUrl, sidebarThread } from '../support/corsia';
import { createDocument } from '../support/documentOpen';
import { settled } from '../support/reviewFixtures';

test.use({ seedPerTest: true });

test('a file name cut to make room for other tabs is whole again once they are closed', async ({ page, request }, info) => {
	test.skip(info.project.name === 'chromium-mobile', 'a phone names the open document instead of showing a strip');
	await page.setViewportSize({ width: 1440, height: 900 });
	const title = `room-${Date.now()}`;
	const threadId = await createThread(request, title);
	const tabs = [];
	for (const name of ['volunteers', 'route-notes', 'budget']) {
		const doc = await createDocument(request, threadId, `${name}-${title}.md`);
		tabs.push({ kind: 'document', instanceId: name, artifactId: doc.artifactId, path: doc.docPath, title: doc.name, threadId: null, loadedRevision: null, latestRevision: null, status: 'ready' });
	}
	await page.addInitScript(([id, open]) => {
		localStorage.setItem('corsia:artifactWorkspace:v1', JSON.stringify({
			threads: { [id as string]: { tabs: open, activeTabId: 'volunteers', visible: true, activeSurface: 'artifact' } }, splitWidth: null,
		}));
	}, [threadId, tabs] as const);
	await loginByUrl(page);
	await sidebarThread(page, title).click();
	const open = page.locator('.leaf-col .tab-wrap.active');
	await expect(open).toContainText(tabs[0].title);
	await settled(page);
	const cut = (await open.boundingBox())!.width;
	const others = page.locator('.leaf-col .tab-wrap:not(.active)');
	for (let left = 2; left > 0; left -= 1) {
		await others.last().hover();
		await others.last().locator('.tab-close').click();
		await expect(others).toHaveCount(left - 1);
	}
	await settled(page);
	const alone = (await open.boundingBox())!.width;
	// A window that changes size always fits the name again, so it says what width the name should have reached.
	await page.setViewportSize({ width: 1439, height: 900 });
	await settled(page);
	const fitted = (await open.boundingBox())!.width;
	expect(fitted, 'the other tabs had cut the name').toBeGreaterThan(cut + 8);
	expect(Math.abs(alone - fitted), 'the name took the room when they closed').toBeLessThanOrEqual(3);
});
