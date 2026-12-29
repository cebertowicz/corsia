/**
 * The height the plain scroll-to-bottom arrow adds to the attention slot, in px.
 *
 * The arrow shows only while the reader is away from the end, so the transcript never needs room for it there.
 * Counting it made the last rows move as the arrow left (#5503). The unread form ("3 new") can stay up at the end,
 * where it would cover text, so its room is kept and this returns 0 for it.
 */
export function scrollControlRoom(slot: HTMLElement): number {
	const arrow = slot.querySelector<HTMLElement>(':scope > .chat-scroll-control:not(.unread)');
	if (!arrow) return 0;
	const others = ([...slot.children] as HTMLElement[]).filter((child) => child !== arrow && takesRoom(child));
	if (others.length === 0) return arrow.offsetHeight;

	// On a phone the arrow shares its row with the lease and Plan controls, which hold the row open without it.
	const beside = others.filter((child) =>
		child.offsetTop < arrow.offsetTop + arrow.offsetHeight && child.offsetTop + child.offsetHeight > arrow.offsetTop);
	if (beside.length > 0) {
		return Math.max(0, arrow.offsetHeight - Math.max(...beside.map((child) => child.offsetHeight)));
	}

	const style = getComputedStyle(slot);
	const freed = arrow.offsetHeight + (parseFloat(style.rowGap) || 0);
	return Math.max(0, freed - heldBack(slot, style));
}

function takesRoom(child: HTMLElement): boolean {
	const { display, position } = getComputedStyle(child);
	return display !== 'none' && position !== 'absolute' && position !== 'fixed';
}

/** At its height limit the slot cuts its occupants short; they take up what the arrow gives back. */
function heldBack(slot: HTMLElement, style: CSSStyleDeclaration): number {
	const gutter = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
	if (!(slot.offsetHeight - gutter >= parseFloat(style.maxHeight) - 1)) return 0;
	const first = slot.firstElementChild;
	return slot.scrollHeight - slot.clientHeight + (first ? first.scrollHeight - first.clientHeight : 0);
}
