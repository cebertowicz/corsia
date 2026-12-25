import { execSync } from 'node:child_process';
import path from 'node:path';
import { test, expect } from './support/test';
import type { Locator, Page, TestInfo } from '@playwright/test';
import { raiseAsk } from './support/reviewAsk';
import { addPersonStep } from './support/personStep';
import { expectAskPlacement } from './support/askPlacement';
import { type Doc, seed, open, settled } from './support/reviewFixtures';

/**
 * The two surfaces that share the ask shell with Activity's band, framed so a change to that shell can be shown
 * not to have reached them: a document's review bar and a person's step, each at 1440 (the ask as its row in the
 * document header) and at 393 (the ask docked to the canvas's bottom edge, the same shell Activity's band uses).
 *
 * Neither sets the asker-at-rest context Activity's band sets, so the rules keyed on it cannot reach them; these
 * frames are the proof, shot before and after by this one file, and diffed pixel for pixel.
 *
 * Both documents are seeded under a fixed name, so the only thing that can differ between the pair is the shell.
 */
const head = execSync('git rev-parse --short=7 HEAD', { encoding: 'utf8' }).trim();
/** Where the pair goes: the head before the shell change writes `-before`, the head after writes `-after`. */
const stage = process.env.PE_FRAME_STAGE ?? 'after';

const into = (info: TestInfo, name: string) => path.join(process.env.PE_FRAME_DIR ?? info.outputDir, `${name}-${stage}-${head}.png`);

/**
 * Two frames of the same moment. The page carries the head's own stamp and a clock, so the pair that is diffed is
 * the ask itself; the whole page goes beside it as the context a reviewer reads the number against.
 */
async function capture(page: Page, info: TestInfo, name: string, ask: Locator) {
	expect(execSync('git status --porcelain', { encoding: 'utf8' }).trim(), 'the checkout is clean').toBe('');
	await expect(page.locator('.version-overlay')).toContainText(`b ${head}`);
	await expect(page.locator('.version-overlay')).not.toContainText('†');
	await page.screenshot({ path: into(info, `${name}-page`), fullPage: true, animations: 'disabled' });
	await ask.screenshot({ path: into(info, name), animations: 'disabled' });
}

/** The ask in the form this width puts it in: a docked card on a phone, its row in the document header above it. */
const askAt = (page: Page, form: 'docked' | 'header') =>
	form === 'docked' ? page.locator('.rb-dock') : page.locator('.review-bar.ask');

async function shot(page: Page, request: Parameters<typeof seed>[1], info: TestInfo, width: number, which: 'person' | 'review') {
	const form = width === 393 ? 'docked' : 'header';
	// A fixed name per width, so the pair renders the same text twice and no two seeded documents in one run share a path.
	const title = `${which === 'person' ? 'Person instructions' : 'Document review'} ${width}`;
	const doc: Doc = await seed(request, title, { title });
	if (which === 'person') addPersonStep(doc.threadId, doc.artifactId);
	else raiseAsk(doc.threadId, doc.artifactId, 'Is the rollout plan right?');
	await open(page, doc, width === 393 ? 'phone' : 'default', 'light');
	await page.setViewportSize({ width, height: width === 393 ? 852 : 900 });
	await expectAskPlacement(page, form);
	const ask = askAt(page, form);
	await expect(ask).toBeVisible();
	await settled(page);
	await capture(page, info, `${which === 'person' ? 'person-step' : 'document-review'}-bar-${width}`, ask);
}

for (const width of [1440, 393]) {
	// A phone width is measured as a phone, as the flow spec measures it, so the frame is the surface a person meets.
	test.use(width === 393 ? { hasTouch: true, isMobile: true } : { hasTouch: false, isMobile: false });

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