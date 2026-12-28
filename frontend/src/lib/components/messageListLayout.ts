/**
 * Keep the live edge when the composer's floater or the attention rail changes
 * height under a transcript the user was pinned to. Returns the observer's cleanup.
 * A shrink counts too: a sent draft collapses the composer, the browser moves the
 * view up to fit, and rows landing before that scroll event read as the reader leaving (#1973).
 *
 * The rail's room is the number `ChatAttentionStack` publishes on `container`, never measured again here:
 * the plain scroll arrow holds none of it, so its leaving moves nobody just short of the end (#5503).
 */
export function observeLayoutHeight(
	container: HTMLElement | null | undefined,
	wasPinned: () => boolean,
	followNextFrame: () => void,
): (() => void) | undefined {
	if (typeof ResizeObserver === 'undefined' || !container) return;
	// This transcript's own reserved band: `container` is the panel holding its composer.
	// Reading a sibling's floater would re-pin it from another panel (#1949).
	const floater = container.querySelector<HTMLElement>('.input-floater');
	const heights = {
		floater: () => floater?.getBoundingClientRect().height ?? 0,
		rail: () => parseFloat(container.style.getPropertyValue('--chat-attention-occupied-height')),
	};
	const follower = (height: () => number) => {
		let previous = height();
		return () => {
			const next = height();
			// NaN until the rail has published: its first number is where it starts, not a change.
			const changed = !Number.isNaN(previous) && !Number.isNaN(next) && next !== previous;
			previous = next;
			// The room may not have laid out yet, so the follow writes a frame later.
			if (changed && wasPinned()) followNextFrame();
		};
	};
	const composer = new ResizeObserver(follower(heights.floater));
	if (floater) composer.observe(floater);
	const rail = new MutationObserver(follower(heights.rail));
	rail.observe(container, { attributes: true, attributeFilter: ['style'] });
	return () => {
		composer.disconnect();
		rail.disconnect();
	};
}

/** F7: what an open lands on, just under the header: the visit divider, else the block carrying `new`. */
export function landOnNewContent(messagesEl: HTMLElement | undefined): void {
	(messagesEl?.querySelector('[data-visit-divider]') ?? messagesEl?.querySelector('[data-work-block][data-new]'))
		?.scrollIntoView({ block: 'start' });
}

/** The first-run opening lands once at its first readable line, below the glass header. */
export function landOnFirstRunOpening(messagesEl: HTMLElement | undefined): void {
	messagesEl?.querySelector<HTMLElement>('[data-first-run-opening]')?.scrollIntoView({ block: 'start' });
}

export function hasLandingTarget(entries: readonly { kind: string; new?: boolean }[]): boolean {
	return entries.some((entry) => entry.kind === 'divider' || (entry.kind === 'fold' && entry.new === true));
}
