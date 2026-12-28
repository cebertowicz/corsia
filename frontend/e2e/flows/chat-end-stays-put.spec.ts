import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { expect, type Page } from '@playwright/test';
import { test } from '../support/test';
import { createThread, loginByUrl, openSidebar, sidebarThread, TEST_TOKEN } from '../support/corsia';
import { injectMessage } from '../support/mock';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');

/** Gives the chat a plan, so a phone draws its Plan control in the scroll arrow's row. */
function seedPlan(threadId: string): void {
	execFileSync(process.env.CORSIA_E2E_BACKEND_PYTHON!, [path.join(repoRoot, 'frontend/e2e/support/reply-decision.py'), threadId], {
		cwd: repoRoot,
		env: {
			...process.env, PYTHONPATH: 'backend', CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1',
			CORSIA_WORKSPACE: process.env.CORSIA_E2E_WORKSPACE, CORSIA_STATE_DIR: process.env.CORSIA_E2E_STATE_DIR,
		},
	});
}

async function openLongChat(page: Page, request: Parameters<typeof createThread>[0], plan: boolean): Promise<void> {
	const title = `Garden plan ${Math.random().toString(36).slice(2, 8)}`;
	const threadId = await createThread(request, title);
	for (let i = 0; i < 12; i++) {
		await injectMessage(request, threadId, { role: 'user', content: `What goes in bed ${i + 1}?` }, TEST_TOKEN);
		await injectMessage(request, threadId, {
			role: 'assistant', metadata: { for_user: true },
			content: `Bed ${i + 1} gets beans along the fence. ${'They want sun, a cane each and water every other day. '.repeat(6)}`,
		}, TEST_TOKEN);
	}
	if (plan) seedPlan(threadId);
	await loginByUrl(page, { waitForComposer: false });
	await openSidebar(page);
	await sidebarThread(page, title).click();
	await expect(page.getByText('Bed 12 gets beans')).toBeVisible();
	// Answers rise into place as they are first drawn, which would read as the end moving.
	await expect.poll(() => page.locator('.messages').evaluate((box) =>
		box.getAnimations({ subtree: true }).filter((motion) =>
			motion.playState === 'running' && motion.effect?.getComputedTiming().endTime !== Infinity).length)).toBe(0);
}

/**
 * Scrolls by hand to `short` px above the end and follows the last answer until the arrow has gone and half a second
 * more. Everything is read inside the page, so no frame falls between two reads.
 */
const landNearEnd = (page: Page, short: number) => page.evaluate(async (gap) => {
	const box = document.querySelector<HTMLElement>('.messages')!;
	const rows = [...box.querySelectorAll<HTMLElement>('[data-message-id]')];
	const last = rows[rows.length - 1];
	const arrow = () => document.querySelector('.chat-attention-stack > .chat-scroll-control');
	const arrowAtStart = arrow() !== null;
	box.dispatchEvent(new WheelEvent('wheel', { deltaY: 40, bubbles: true }));
	box.scrollTop = box.scrollHeight - box.clientHeight - gap;
	const landed = last.getBoundingClientRect().bottom;
	let farthest = 0, still = 0;
	for (let frame = 0; frame < 300 && still < 30; frame++) {
		await new Promise((done) => requestAnimationFrame(done));
		farthest = Math.max(farthest, Math.abs(last.getBoundingClientRect().bottom - landed));
		still = arrow() ? 0 : still + 1;
	}
	return { arrowAtStart, arrowAtEnd: arrow() !== null, farthest };
}, short);

for (const plan of [false, true]) {
	test(`the last messages stay where the reader lands when the scroll arrow goes${plan ? ', beside the Plan control' : ''}`, async ({ page, request }, info) => {
		test.skip(process.env.CORSIA_E2E_MOCK !== '1', 'Requires isolated synthetic state');
		const phone = info.project.name === 'chromium-mobile';
		test.skip(plan && !phone, 'Only a phone puts the Plan control in this row');
		await page.setViewportSize(phone ? { width: 393, height: 852 } : { width: 1440, height: 900 });
		await openLongChat(page, request, plan);
		await expect(page.locator('.plan-progress-chip')).toHaveCount(plan ? 1 : 0);

		const arrow = page.locator('.chat-attention-stack > .chat-scroll-control');
		// At the very end, then just short of it, where the arrow has gone too.
		for (const short of [0, 60]) {
			await page.locator('.messages').evaluate((box) => {
				box.dispatchEvent(new WheelEvent('wheel', { deltaY: -40, bubbles: true }));
				box.scrollTop = box.scrollHeight - box.clientHeight - 700;
			});
			await expect(arrow).toBeVisible();
			const landing = await landNearEnd(page, short);
			expect(landing.arrowAtStart, 'the arrow was showing before the scroll').toBe(true);
			expect(landing.arrowAtEnd, 'the arrow went').toBe(false);
			expect(landing.farthest, `the last answer moved after a scroll to ${short}px from the end`).toBeLessThanOrEqual(0.5);
		}
	});
}
