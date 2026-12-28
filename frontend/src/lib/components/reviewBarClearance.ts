/**
 * How far the floating capsule (a phone-width touch screen at a narrow canvas) reaches up into the bar's container (its offset
 * parent, else the window), plus the capsule's side inset as the gap above it. Zero while the capsule sits in the
 * bar's own row, is tucked away, or is not there.
 */
export function measureClearance(
	capsule: HTMLElement | undefined,
	slot: HTMLElement | undefined,
	{ docked, suppressed }: { docked: boolean; suppressed: boolean },
): number {
	if (!capsule || suppressed) return 0;
	// The docked card reaches up from the canvas's bottom edge into the box it is placed against; the document keeps its last lines clear of it.
	if (docked) {
		const box = capsule.offsetParent?.getBoundingClientRect();
		const reach = box ? box.bottom - capsule.getBoundingClientRect().top : 0;
		return reach > 0 ? Math.round(reach) : 0;
	}
	const style = getComputedStyle(capsule);
	if (style.position !== 'fixed') return 0;
	// From its layout box, not its rect: the capsule slides in by a transform, which would move the measured top.
	const top = window.innerHeight - (Number.parseFloat(style.bottom) || 0) - capsule.offsetHeight;
	const container = slot?.offsetParent;
	const reach = (container ? container.getBoundingClientRect().bottom : window.innerHeight) - top;
	return reach > 0 ? Math.round(reach + (Number.parseFloat(style.left) || 0)) : 0;
}
