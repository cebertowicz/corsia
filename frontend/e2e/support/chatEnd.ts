import type { Page } from '@playwright/test';

/**
 * Scrolls by hand to `short` px above the end and follows the last answer until the arrow has gone and half a second
 * more. Everything is read inside the page, so no frame falls between two reads.
 */
export const landNearEnd = (page: Page, short: number) => page.evaluate(async (gap) => {
	const box = document.querySelector<HTMLElement>('.messages')!;
	const rows = [...box.querySelectorAll<HTMLElement>('[data-message-id]')].filter((row) => row.offsetHeight > 0);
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
