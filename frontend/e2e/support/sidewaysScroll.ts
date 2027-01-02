import { expect, type Page } from '@playwright/test';

/**
 * Regions that scroll sideways on purpose, each named by the exact region a
 * reader reaches. Add one only with a reason the content stays usable: the
 * Agents table keeps its own focusable, labelled region, so the page around it
 * does not move. A selector must name that one region (role and label), never a
 * shared class, so an unrelated wrapper does not inherit the exemption.
 */
const ALLOWED_SCROLL_REGIONS: { selector: string; why: string }[] = [
	{
		selector: '.table-wrap[role="region"][aria-label^="Agents table"]',
		why: 'the Agents table is a labelled, focusable region that scrolls on its own',
	},
];

type Offender = { element: string; scrollWidth: number; clientWidth: number; overruns: Overrun[] };

/**
 * Failure-only evidence for the element that actually reaches past the failing
 * pane's right edge. `box` is the element's own rect; `text` is the widest
 * raw fragment geometry of a direct text node, which matters because a stretched flex
 * item (`.card-value`) keeps its box inside its cell while its text spills past
 * it, so a box-only reading can find nothing. Carries geometry and CSS only --
 * never page text.
 */
type Overrun = {
	kind: 'box' | 'text';
	element: string;
	rightEdge: number;
	width: number;
	minWidth: string;
	whiteSpace: string;
	position: string;
	clip: string;
	clipPath: string;
};

export async function sidewaysScrollers(page: Page): Promise<Offender[]> {
	const allowed = ALLOWED_SCROLL_REGIONS.map((region) => region.selector);
	return page.evaluate((allowedSelectors) => {
		const name = (el: Element) => `${el.tagName.toLowerCase()}${el.id ? `#${el.id}` : ''}${typeof el.className === 'string' && el.className ? `.${el.className.trim().split(/\s+/).slice(0, 3).join('.')}` : ''}`;
		const styleOf = (el: Element) => {
			const style = getComputedStyle(el);
			return { minWidth: style.minWidth, whiteSpace: style.whiteSpace, position: style.position, clip: style.clip, clipPath: style.clipPath };
		};
		/** Potential overrun from raw direct-text fragment geometry; painting is unproved. */
		const textOverrun = (el: Element, paneRight: number): Overrun | null => {
			// Range geometry ignores clipping. Exclude explicit self-clipping only
			// from text ranking; keep box records and offender detection unchanged.
			const own = getComputedStyle(el);
			if (own.clip !== 'auto' || own.clipPath !== 'none') return null;
			let widest: Overrun | null = null;
			let widestRight = -Infinity;
			for (const node of Array.from(el.childNodes)) {
				if (!(node instanceof Text) || !node.nodeValue?.trim()) continue;
				const range = document.createRange();
				range.selectNodeContents(node);
				for (const rect of Array.from(range.getClientRects())) {
					if (rect.right > widestRight) {
						widestRight = rect.right;
						widest = { kind: 'text', element: name(el), rightEdge: Math.round(rect.right - paneRight), width: Math.round(rect.width), ...styleOf(el) };
					}
				}
			}
			return widest;
		};
		const candidates = [document.documentElement, document.body, ...Array.from(document.querySelectorAll<HTMLElement>('*'))];
		return candidates
			.filter((el) => el === document.documentElement || el === document.body || /auto|scroll/.test(getComputedStyle(el).overflowX))
			.filter((el) => el.scrollWidth > el.clientWidth + 1)
			.filter((el) => !allowedSelectors.some((selector) => el.matches(selector)))
			.map((el) => {
				const paneRight = el.getBoundingClientRect().right;
				const overruns: Overrun[] = [];
				const record = (target: Element) => {
					const box = target.getBoundingClientRect();
					overruns.push({ kind: 'box', element: name(target), rightEdge: Math.round(box.right - paneRight), width: Math.round(box.width), ...styleOf(target) });
					const text = textOverrun(target, paneRight);
					if (text) overruns.push(text);
				};
				record(el);
				for (const child of Array.from(el.querySelectorAll<HTMLElement>('*'))) {
					// A descendant inside a deliberately scrolling region (the Agents
					// table) stays inside its own box, so it is excluded here rather
					// than allowed to report as the widest overrun and mask the cause.
					if (allowedSelectors.some((selector) => child.closest(selector) !== null)) continue;
					record(child);
				}
				return {
					element: name(el),
					scrollWidth: el.scrollWidth,
					clientWidth: el.clientWidth,
					overruns: overruns.filter((entry) => entry.rightEdge > 1).sort((a, b) => b.rightEdge - a.rightEdge).slice(0, 5),
				};
			});
	}, allowed);
}

/** The unchanged offender verdict, plus potential box and text overruns. */
export function overrunDetail(offender: Offender): string {
	if (!offender.overruns.length) return ' [no box or text overrun found; cause unobserved]';
	return ` [widest overruns: ${offender.overruns
		.slice(0, 5)
		.map((entry) => `${entry.kind === 'text' ? 'text (potential; unclippedness unproved)' : 'box'} ${entry.element} right+${entry.rightEdge}px w=${entry.width} min-width=${entry.minWidth} white-space=${entry.whiteSpace} position=${entry.position} clip=${entry.clip} clip-path=${entry.clipPath}`)
		.join(' | ')}]`;
}

/** A surface is measured only once it is on screen, nothing on it is still loading and nothing has failed. */
export async function loaded(page: Page, scope: string, timeout = 20_000) {
	const root = page.locator(scope);
	await expect(root, `${scope} is on screen`).toBeVisible({ timeout });
	await expect(root.locator('.skeleton:visible, [aria-busy="true"]:visible, [aria-label^="Loading"]:visible'), `${scope} has stopped loading`).toHaveCount(0, { timeout });
	await expect(root.locator('[role="alert"]'), `${scope} shows no error`).toHaveCount(0, { timeout });
}

/**
 * The same measurement with the longest data a reader's content can hold put into the elements built to
 * hold it: every element that truncates with an ellipsis gets a long unbroken token, and every select gets a
 * long option. Hand-seeded fixtures only cover the content someone thought of; this covers every such element
 * on a surface, so a new chip, row or select that sizes itself to its content fails here without a new fixture.
 * The page is restored afterwards, so the next step reads what it expects.
 */
async function sidewaysScrollersWithLongData(page: Page): Promise<Offender[]> {
	await page.evaluate(() => {
		const undo: Array<() => void> = [];
		(window as unknown as { __longData: Array<() => void> }).__longData = undo;
		const long = 'W'.repeat(90);
		for (const el of Array.from(document.querySelectorAll<HTMLElement>('body *'))) {
			if (getComputedStyle(el).textOverflow !== 'ellipsis') continue;
			for (const text of Array.from(el.childNodes).filter((node): node is Text => node instanceof Text && !!node.nodeValue?.trim())) {
				const original = text.nodeValue;
				text.nodeValue = `${original}${long}`;
				undo.push(() => { text.nodeValue = original; });
			}
		}
		for (const select of Array.from(document.querySelectorAll('select'))) {
			const option = document.createElement('option');
			option.textContent = long;
			select.appendChild(option);
			undo.push(() => option.remove());
		}
	});
	try {
		return await sidewaysScrollers(page);
	} finally {
		await page.evaluate(() => (window as unknown as { __longData: Array<() => void> }).__longData.forEach((undo) => undo()));
	}
}

export async function measure(page: Page, ready: () => Promise<void>): Promise<Offender[]> {
	await ready();
	// Web fonts change line breaks; wait for them to load rather than for a delay.
	await page.evaluate(() => document.fonts.ready.then(() => true));
	const offenders = await sidewaysScrollers(page);
	if (offenders.length) return offenders;
	return (await sidewaysScrollersWithLongData(page)).map((offender) => ({ ...offender, element: `${offender.element} (with long data)` }));
}
