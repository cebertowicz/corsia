import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import type { Page, TestInfo } from '@playwright/test';
import { addPersonStep, raiseAsk } from './support/reviewAsk';
import { expectAskPlacement } from './support/askPlacement';
import { type Doc, seed, open, settled } from './support/reviewFixtures';

/**
 * The two surfaces that share the ask shell with Activity's band, framed so a change to that shell can be shown
 * not to have reached them: a document's review bar and a person's step, each at 1440 (the ask as its row in the
 * document header) and at 393 (the ask docked to the canvas's bottom edge, the same dock Activity's band uses).
 *
 * Neither sets the asker-at-rest context Activity's band sets, so the rules keyed on it cannot reach them; these
 * frames are the proof, shot before and after with the same script, and diffed pixel for pixel.
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
/** Where the pair goes: the head before the shell change writes `-before`, the head after writes `-after`. */
const stage = process.env.PE_FRAME_STAGE ?? 'after';

async function capture(page: Page, info: TestInfo, name: string) {
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	await page.screenshot({
		path: path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${stage}-${head}.png`),
		fullPage: true, animations: 'disabled',
	});
}

/** A person's step on a fresh instruction document, and a document with an agent's review ask raised on it. */
async function shot(page: Page, request: Parameters<typeof seed>[1], info: TestInfo, width: number, which: 'person' | 'review') {
	const doc: Doc = await seed(request, which === 'person' ? 'Person instructions' : 'Document review');
	if (which === 'person') addPersonStep(doc.threadId, doc.artifactId);
	else raiseAsk(doc.threadId, doc.artifactId, 'Is the rollout plan right?');
	await open(page, doc, width === 393 ? 'phone' : 'default', 'light');
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await expectAskPlacement(page, width === 393 ? 'docked' : 'header');
	await expect(page.locator('.review-bar').first()).toBeVisible();
	await settled(page);
	await capture(page, info, `${which === 'person' ? 'person-step' : 'document-review'}-bar-${width}`);
}

for (const width of [1440, 393]) {
	test(`@surface:review-bar the document review bar is unchanged (${width})`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await shot(page, request, info, width, 'review');
	});

	test(`@surface:review-bar the person-step bar is unchanged (${width})`, async ({ page, request }, info) => {
		test.skip(info.project.name !== 'chromium-desktop');
		await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
		await shot(page, request, info, width, 'person');
	});
}