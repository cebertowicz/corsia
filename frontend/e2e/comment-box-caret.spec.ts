import type { Locator, Page } from '@playwright/test';
import { expect, test } from './support/test';

/**
 * Every comment box keeps the line being typed in view. A new-comment box in a sheet or card that fills its room gives way
 * and scrolls its own text; a reply box grows and what holds it scrolls. Either way, the whole line the person types on is
 * in view, with the line naming who gets it and the Comment or Send button; a box that fits where it is shown is shown
 * whole. Typed word by word from one line to several lines past the room, checked after every word once it settles, so
 * both "just over the room" and "well over it" are covered. Runs on the client-only `_design?frame=comment-sheet` fixture,
 * which mounts the real composer and thread in the real sheet and popover with the props the document and chat pass. A
 * phone keyboard is stood in for by the page height it leaves; WebKit is not covered here.
 */

const WORDS = Array.from({ length: 12 }, () => 'We keep the same comment pattern on every kind of artifact so the person sees one way of working.').join(' ').split(' ');
const PHONE = [
	{ name: '393 keyboard up', width: 393, height: 516 },
	// An iPhone at 393 with the keyboard and its bar up, as a new image comment's sheet lays out there: the bottom safe area
	// Chromium does not have takes the rest, leaving the box about 143px, five and a half lines.
	{ name: '393 keyboard and bar up', width: 393, height: 440 },
	{ name: '320 keyboard up', width: 320, height: 420 },
];
const DESKTOP = { name: '1440', width: 1440, height: 1000 };
const LEGS = [
	...PHONE.map((size) => ({ size, holder: 'sheet' as const })),
	{ size: DESKTOP, holder: 'popover' as const },
];

/** Waits until nothing on the box or what holds it is still easing, and two frames have drawn. */
async function settle(field: Locator) {
	await field.evaluate(async () => {
		const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
		for (let tries = 0; tries < 60; tries++) {
			await frame(); await frame();
			if (!document.getAnimations().some((animation) => animation.playState === 'running')) return;
		}
	});
}

/** Where the line being typed (the last one) sits against everything that clips it, and where the box's own controls sit. */
async function measure(field: Locator, kind: 'draft' | 'reply') {
	return field.evaluate((node: HTMLTextAreaElement, kind) => {
		const style = getComputedStyle(node);
		const line = Number.parseFloat(style.lineHeight) || 20;
		const borderTop = Number.parseFloat(style.borderTopWidth) || 0;
		const borderBottom = Number.parseFloat(style.borderBottomWidth) || 0;
		const box = node.getBoundingClientRect();
		// What the screen shows of the box's holders: the window, cut by every ancestor that clips.
		let clipTop = 0;
		let clipBottom = window.visualViewport?.height ?? window.innerHeight;
		// The room a scroll into view uses: that less the nearest scroller's scroll padding, which every reveal leaves clear.
		let padding: number | null = null;
		for (let el = node.parentElement; el; el = el.parentElement) {
			const own = getComputedStyle(el);
			if (own.overflowY === 'visible') continue;
			const rect = el.getBoundingClientRect();
			clipTop = Math.max(clipTop, rect.top);
			clipBottom = Math.min(clipBottom, rect.bottom);
			if (padding === null && /auto|scroll/.test(own.overflowY)) padding = (Number.parseFloat(own.scrollPaddingTop) || 0) + (Number.parseFloat(own.scrollPaddingBottom) || 0);
		}
		const room = clipBottom - clipTop - (padding ?? 0);
		// The text scrolls inside the box's padding edge.
		const ownTop = box.top + borderTop;
		const ownBottom = box.bottom - borderBottom;
		const bottom = ownTop + node.scrollHeight - node.scrollTop - (Number.parseFloat(style.paddingBottom) || 0);
		const scope = node.closest(kind === 'draft' ? '.composer' : '[data-reply-composer]')!;
		const send = scope.querySelector<HTMLElement>(kind === 'draft' ? 'button.submit' : '.ct-send-slot button');
		const recipients = scope.querySelector<HTMLElement>('.rl');
		const rect = (el: HTMLElement | null) => el ? (({ top, bottom }) => ({ top, bottom }))(el.getBoundingClientRect()) : null;
		return {
			line, bottom, top: bottom - line, visibleTop: Math.max(clipTop, ownTop), visibleBottom: Math.min(clipBottom, ownBottom),
			clipTop, clipBottom, room, boxTop: box.top, boxBottom: box.bottom, ownScrolls: node.scrollHeight > node.clientHeight + 1,
			scrollTop: node.scrollTop, scrollHeight: node.scrollHeight, clientHeight: node.clientHeight,
			inlineOverflow: node.style.overflowY, overflow: style.overflowY, send: rect(send), recipients: rect(recipients),
		};
	}, kind);
}

async function open(page: Page, kind: 'draft' | 'reply', subject: string, holder: string): Promise<Locator> {
	await page.goto(`/_design?frame=comment-sheet&kind=${kind}&subject=${subject}&holder=${holder}`);
	const field = page.locator(kind === 'draft' ? '.composer textarea' : '[data-reply-composer] textarea').first();
	await expect(field).toBeVisible();
	await field.click();
	return field;
}

test.use({ hasTouch: true, isMobile: true });

for (const { size, holder } of LEGS) {
	for (const kind of ['draft', 'reply'] as const) {
		for (const subject of ['text', 'image', 'chat'] as const) {
			test(`${kind === 'draft' ? 'new comment' : 'reply'} on ${subject}, ${holder} at ${size.name}: the line being typed stays in view`, async ({ page }, info) => {
				// Every leg sets its own size and touch, so the phone device project would run the same legs again.
				test.skip(info.project.name === 'chromium-mobile', 'each leg sets its own phone or desktop size');
				test.setTimeout(120_000);
				await page.setViewportSize({ width: size.width, height: size.height });
				const field = await open(page, kind, subject, holder);
				let over = 0;
				let shot = false;
				for (const word of WORDS) {
					await field.pressSequentially(`${word} `);
					await settle(field);
					const at = await measure(field, kind);
					const state = JSON.stringify(at);
					const frames = process.env.CORSIA_CARET_FRAMES;
					// A frame of the first word that takes the box past its room ("just over"), before anything is checked.
					if (frames && !shot && (at.ownScrolls || at.boxBottom - at.boxTop > at.room)) {
						shot = true;
						await page.screenshot({ path: `${frames}/${kind}-${subject}-${holder}-${size.width}x${size.height}.png` });
					}
					// The whole line being typed shows.
					expect(at.bottom, state).toBeLessThanOrEqual(at.visibleBottom + 1);
					expect(at.top, state).toBeGreaterThanOrEqual(at.visibleTop - 1);
					// A box that fits the room a reveal uses is shown whole; a reply box that fits gives the line under it only the
					// room left over after it (keepInView's `clearAfter`).
					const fits = !at.ownScrolls && at.boxBottom - at.boxTop <= at.room;
					if (fits) {
						expect(at.boxTop, state).toBeGreaterThanOrEqual(at.clipTop - 1);
						expect(at.boxBottom, state).toBeLessThanOrEqual(at.clipBottom + 1);
					}
					// Otherwise, and always in a new comment's sheet or card, who gets it and the button that sends it stay in view too.
					for (const control of fits && kind === 'reply' ? [] : [at.send, at.recipients]) {
						if (!control) continue;
						expect(control.top, state).toBeGreaterThanOrEqual(at.clipTop - 1);
						expect(control.bottom, state).toBeLessThanOrEqual(at.clipBottom + 1);
					}
					// Stop a few words after the text is three lines past what the box shows: its own height where it scrolls, else
					// the room its holder gives it.
					const shown = at.ownScrolls ? at.clientHeight : at.room;
					if (at.scrollHeight > shown + 3 * at.line && ++over > 2) break;
				}
				expect(over, 'typed well past the room').toBeGreaterThan(0);
			});
		}
	}
}

// A kept draft longer than the room, opened again with nothing typed: its last line, who gets it and Comment show at once.
// The fixture's `text` stands in for the draft the unsent-comments keep hands back. Word counts run from just over the box's
// room at 320 to well past its cap.
for (const size of PHONE.slice(1)) {
	for (const subject of ['text', 'image'] as const) {
		for (const count of [26, 32, 38, 90]) {
			test(`kept ${count}-word draft on ${subject}, sheet at ${size.name}: its last line shows on open`, async ({ page }, info) => {
				test.skip(info.project.name === 'chromium-mobile', 'each leg sets its own phone size');
				await page.setViewportSize({ width: size.width, height: size.height });
				await page.goto(`/_design?frame=comment-sheet&kind=draft&subject=${subject}&holder=sheet&text=${encodeURIComponent(WORDS.slice(0, count).join(' '))}`);
				const field = page.locator('.composer textarea').first();
				await expect(field).toBeVisible();
				await settle(field);
				const at = await measure(field, 'draft');
				const state = JSON.stringify(at);
				const frames = process.env.CORSIA_CARET_FRAMES;
				if (frames) await page.screenshot({ path: `${frames}/reopen-${count}-${subject}-${size.width}x${size.height}.png` });
				expect(at.bottom, state).toBeLessThanOrEqual(at.visibleBottom + 1);
				expect(at.top, state).toBeGreaterThanOrEqual(at.visibleTop - 1);
				if (!at.ownScrolls && at.boxBottom - at.boxTop <= at.room) {
					expect(at.boxTop, state).toBeGreaterThanOrEqual(at.clipTop - 1);
					expect(at.boxBottom, state).toBeLessThanOrEqual(at.clipBottom + 1);
				}
				for (const control of [at.send, at.recipients]) {
					if (!control) continue;
					expect(control.top, state).toBeGreaterThanOrEqual(at.clipTop - 1);
					expect(control.bottom, state).toBeLessThanOrEqual(at.clipBottom + 1);
				}
			});
		}
	}
}
