import { expect, type APIRequestContext, type Page } from '@playwright/test';
import { chatComposer, createThread, openAppByUrl, sendButton, TEST_TOKEN, watchThreadSubscriptions } from '../support/corsia';
import { seedMockResponses } from '../support/mock';
import { test } from '../support/test';

/** The attachment viewer draws a sent file as the kind the chat's attachment strip gives it, not one read from its address. */

type SentFile = { name: string; mimeType: string; buffer: Buffer };

const TWO_PIXEL_GIF = Buffer.from('R0lGODlhAgACAIEAAC6LVwAAAAAAAAAAACwAAAAAAgACAAACAoRRADs=', 'base64');

function pdf(): Buffer {
	const stream = 'BT /F1 48 Tf 40 100 Td (PDF DRAWN) Tj ET';
	const parts = [
		'<</Type/Catalog/Pages 2 0 R>>',
		'<</Type/Pages/Kids[3 0 R]/Count 1>>',
		'<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>',
		`<</Length ${stream.length}>>stream\n${stream}\nendstream`,
		'<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>',
	];
	let body = '%PDF-1.4\n';
	const at: number[] = [];
	parts.forEach((part, i) => { at.push(body.length); body += `${i + 1} 0 obj${part}endobj\n`; });
	const xref = body.length;
	body += `xref\n0 6\n0000000000 65535 f \n${at.map((n) => `${String(n).padStart(10, '0')} 00000 n \n`).join('')}`;
	return Buffer.from(`${body}trailer<</Size 6/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`);
}

async function send(page: Page, request: APIRequestContext, files: SentFile[]): Promise<void> {
	const title = `Attachment viewer ${Date.now()}`;
	const threadId = await createThread(request, title);
	const subscriptions = watchThreadSubscriptions(page);
	await openAppByUrl(page);
	if ((page.viewportSize()?.width ?? 0) <= 768) await page.getByRole('button', { name: 'Toggle sidebar' }).click();
	await page.getByText(title, { exact: true }).first().click();
	await subscriptions.waitForSubscribed(threadId);
	await page.locator('input[data-composer-attachment-input]').setInputFiles(files);
	await expect(page.locator('.attachment-chip')).toHaveCount(files.length);
	await seedMockResponses(request, [{ content: 'Files received' }]);
	await chatComposer(page).fill('Look at these');
	await sendButton(page).click();
	await expect.poll(async () => {
		const body = await (await request.get(`/api/threads/${threadId}/messages?token=${TEST_TOKEN}`)).json();
		return body.messages.some((one: { role?: string; content?: string }) => one.role === 'assistant' && one.content === 'Files received');
	}, { timeout: 20_000 }).toBe(true);
}

test.describe('@surface:chat attachment viewer', () => {
	test.skip(process.env.CORSIA_E2E_MOCK !== '1', 'Requires disposable mock instance');

	for (const name of ['photo.gif', 'photo.pdf.gif']) {
		test(`draws the picture ${name} as a picture`, async ({ page, request }) => {
			await send(page, request, [{ name, mimeType: 'image/gif', buffer: TWO_PIXEL_GIF }]);
			await page.locator('.messages .bubble-img').click();
			const shown = page.locator('.lightbox-overlay .lightbox-img');
			await expect(shown).toBeVisible();
			await expect.poll(() => shown.evaluate((one) => (one as HTMLImageElement).naturalWidth)).toBe(2);
			await expect(page.locator('.lightbox-overlay iframe')).toHaveCount(0);
		});
	}

	// The second is a PDF only by the type the browser declared when it was sent, which the upload records.
	for (const name of ['report.pdf', 'report']) {
		test(`opens the PDF ${name} in the PDF frame`, async ({ page, request }) => {
			await send(page, request, [{ name, mimeType: 'application/pdf', buffer: pdf() }]);
			await page.locator('.messages .bubble-pdf').click();
			await expect(page.locator('.lightbox-overlay iframe.lightbox-pdf')).toBeVisible();
			await expect(page.locator('.lightbox-overlay .lightbox-img')).toHaveCount(0);
		});
	}
});
