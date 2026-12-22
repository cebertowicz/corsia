import type { ImageViewportPlace } from '$lib/artifactTabs';

/** Whether the image pans at all, and whether it is taller than its pane before counting the room a status notice takes
 *  from it. Only then can its pan absorb that room as the notice comes and goes; otherwise the image re-centres, as at Fit. */
export function imageViewportOverflow(el: HTMLElement): { pans: boolean; absorbsNotice: boolean } {
	const below = el.scrollHeight - el.clientHeight;
	const notice = Number.parseFloat(getComputedStyle(el).getPropertyValue('--status-reading-height')) || 0;
	return { pans: below > 1 || el.scrollWidth > el.clientWidth + 1, absorbsNotice: below - notice > 1 };
}

/** Restore the image camera offsets after its saved scale has been applied. */
export function restoreImageViewportPlace(el: HTMLElement, place: ImageViewportPlace): void {
	el.scrollLeft = place.scrollLeft;
	el.scrollTop = place.scrollTop;
}

/** Reset an image viewport to Fit's origin and retain that camera sample when requested. */
export function resetImageViewportPlace(
	el: HTMLElement | undefined,
	scale: number | null,
	onPlace?: (place: ImageViewportPlace) => void,
): void {
	if (!el) return;
	el.scrollLeft = 0;
	el.scrollTop = 0;
	onPlace?.({ scrollLeft: el.scrollLeft, scrollTop: el.scrollTop, scale });
}

/** Coalesce native scroll and pointer-pan updates into one place sample per animation frame. */
export function observeImageViewportPlace(
	el: HTMLElement,
	onPlace: (place: ImageViewportPlace) => void,
	getScale: () => number | null,
): () => void {
	let frame = 0;
	const record = () => {
		frame = 0;
		onPlace({ scrollLeft: el.scrollLeft, scrollTop: el.scrollTop, scale: getScale() });
	};
	const onScroll = () => { if (!frame) frame = requestAnimationFrame(record); };
	el.addEventListener('scroll', onScroll, { passive: true });
	return () => {
		el.removeEventListener('scroll', onScroll);
		if (frame) cancelAnimationFrame(frame);
	};
}
