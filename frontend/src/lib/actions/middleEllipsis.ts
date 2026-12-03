/**
 * The longest start of `head` that, with a "…" after it, is no wider than `available` (`widthOf` measures a string).
 * A start that already fits comes back as it is, without an ellipsis.
 */
export function fitPrefix(head: string, widthOf: (text: string) => number, available: number, wholeWords = false): string {
	if (widthOf(head) <= available) return head;
	const chars = Array.from(head);
	let fits = 0;
	let over = chars.length;
	while (fits < over) {
		const mid = Math.ceil((fits + over) / 2);
		if (widthOf(`${chars.slice(0, mid).join('')}…`) <= available) fits = mid;
		else over = mid - 1;
	}
	let prefix = chars.slice(0, fits).join('');
	if (wholeWords) {
		if (fits < chars.length && !/\s/.test(chars[fits]) && !/\s$/.test(prefix)) {
			prefix = prefix.replace(/(?:^|\s+)\S*$/, '');
		}
		prefix = prefix.trimEnd();
	}
	return `${prefix}…`;
}

/** Fit a chat name, keeping whole leading words and its last word when they fit. */
export function fitChatName(value: string, widthOf: (text: string) => number, available: number): string {
	if (widthOf(value) <= available) return value;
	const words = value.trim().split(/\s+/);
	const tail = words.pop() ?? '';
	const prefix = words.join(' ');
	const widthWithTail = (part: string) => widthOf(part + tail);
	const fitted = prefix ? fitPrefix(prefix + ' ', widthWithTail, available, true) : '…';
	return fitted !== '…' && widthWithTail(fitted) <= available
		? fitted + tail : fitPrefix(value, widthOf, available);
}

type WholeWords = { text: string; wholeWords: true; prefix?: string; suffix?: string; measureAs?: { prefix: string; suffix: string }; measureAgainst?: string };

/**
 * Fit the start of a file name against its retained end, or fit a chat name at whole-word boundaries.
 * Whole-word mode can display a prefix and suffix, measure with different surrounding text, and use an ancestor's width.
 * The action refits when its available width or fonts change.
 */
export function fitMiddleEllipsis(node: HTMLElement, head: string | WholeWords) {
	// In whole-word mode the action owns its text node, so a Svelte update cannot restore the uncut name after fitting.
	const text = typeof head === 'string' ? node.firstChild : node.appendChild(document.createTextNode((head.prefix ?? '') + head.text + (head.suffix ?? '')));
	if (!(text instanceof Text) || typeof ResizeObserver === 'undefined' || typeof document.createRange().getBoundingClientRect !== 'function') return {};
	const range = document.createRange();
	let start = head;
	const widthOf = (value: string) => {
		text.data = value;
		// Replacing text collapses a live range; select the new contents for each measurement.
		range.selectNodeContents(text);
		return range.getBoundingClientRect().width;
	};
	const fit = () => {
		const value = typeof start === 'string' ? start : start.text;
		const prefix = typeof start === 'string' ? '' : start.prefix ?? '';
		const suffix = typeof start === 'string' ? '' : start.suffix ?? '';
		text.data = prefix + value + suffix;
		const available = (typeof start !== 'string' && start.measureAgainst ? node.closest(start.measureAgainst) : node)?.getBoundingClientRect().width ?? 0;
		if (available <= 0) return;
		if (typeof start === 'string') {
			text.data = fitPrefix(value, widthOf, available);
		} else {
			const measurePrefix = start.measureAs?.prefix ?? prefix;
			const measureSuffix = start.measureAs?.suffix ?? suffix;
			const fitted = fitChatName(value, (name) => widthOf(measurePrefix + name + measureSuffix), available);
			text.data = prefix + fitted + suffix;
		}
	};
	// The list's width is what limits a chip; the chip's own width follows its text and must not be watched.
	const observer = new ResizeObserver(fit);
	observer.observe(typeof head === 'string' ? node.closest('ul') ?? document.documentElement : (head.measureAgainst ? node.closest(head.measureAgainst) : node.parentElement) ?? document.documentElement);
	fit();
	void document.fonts?.ready.then(fit);
	return {
		update(next: string | WholeWords) { start = next; fit(); },
		destroy() { observer.disconnect(); },
	};
}
