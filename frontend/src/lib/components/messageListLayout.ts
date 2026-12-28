import { scrollControlRoom } from './attention/scrollControlRoom';

/**
 * Keep the live edge when the composer's floater or the attention rail changes
 * height under a transcript the user was pinned to. Returns the observer's cleanup.
 * A shrink counts too: a sent draft collapses the composer, the browser moves the
 * view up to fit, and rows landing before that scroll event read as the reader leaving (#1973).
 * The plain scroll arrow holds no room, so its leaving moves nobody: a reader just short of the end stays there (#5503).
 */
export function observeLayoutHeight(
	container: HTMLElement | null | undefined,
	wasPinned: () => boolean,
	followNextFrame: () => void,
): (() => void) | undefined {
	if (typeof ResizeObserver === 'undefined' || !container) return;
	// This transcript's own reserved band: `container` is the panel holding its composer.
	// Reading a sibling's floater would re-pin it from another panel (#1949).
	const layoutOwners = [
		container?.querySelector<HTMLElement>('.input-floater'),
		container?.querySelector<HTMLElement>('.chat-attention-stack'),
	].filter((element): element is HTMLElement => element !== null);
	if (layoutOwners.length === 0) return;
	const heightOf = (element: HTMLElement) => element.getBoundingClientRect().height - scrollControlRoom(element);
	const heights = new Map(layoutOwners.map((element) => [element, heightOf(element)]));
	// The attention slot publishes its reservation from its own ResizeObserver,
	// which may run after this one; writing now would pin to the old bottom
	// and leave the last row under the band. The follow writes once that frame has laid out.
	const observer = new ResizeObserver((entries) => {
		let changed = false;
		for (const { target } of entries) {
			const element = target as HTMLElement;
			const height = heightOf(element);
			const previous = heights.get(element) ?? height;
			heights.set(element, height);
			// Heights can be fractions, and taking the arrow's room off one leaves a rounding speck.
			changed ||= Math.abs(height - previous) > 0.01;
		}
		if (changed && wasPinned()) followNextFrame();
	});
	for (const owner of layoutOwners) observer.observe(owner);
	return () => observer.disconnect();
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
