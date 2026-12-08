import { clampPoint } from './browserPane';

// Where the page sits in the canvas: drawing and input share it, so a click lands where it is drawn.
export function panePlacement(canvas: HTMLCanvasElement, width: number, height: number) {
	const bounds = canvas.getBoundingClientRect();
	const scale = Math.min(bounds.width / width, bounds.height / height);
	return { bounds, scale, left: (bounds.width - width * scale) / 2, top: (bounds.height - height * scale) / 2 };
}

export function paneCoordinates(event: PointerEvent | WheelEvent, canvas: HTMLCanvasElement, width: number, height: number, clamp = false) {
	const { bounds, scale, left, top } = panePlacement(canvas, width, height);
	const point = { x: (event.clientX - bounds.left - left) / scale, y: (event.clientY - bounds.top - top) / scale };
	return clamp ? clampPoint(point, width, height) : point.x >= 0 && point.y >= 0 && point.x <= width && point.y <= height ? point : null;
}

/** The size, pixel density and theme the pane asks the page to take, or null while the canvas has no size. */
export function paneAppearance(canvas: HTMLCanvasElement, scheme: string) {
	const bounds = canvas.getBoundingClientRect();
	if (bounds.width < 1 || bounds.height < 1) return null;
	const touch = window.matchMedia?.('(pointer: coarse)').matches === true;
	return { type: 'appearance', width: Math.round(bounds.width), height: Math.round(bounds.height), scale: devicePixelRatio, scheme, ...(touch ? { touch: true } : {}) };
}

/** Reports whether an on-screen keyboard covers the bottom of the window, now and on each viewport resize; returns the stop. */
export function watchKeyboard(onchange: (open: boolean) => void) {
	const viewport = window.visualViewport;
	const update = () => onchange(!!viewport && window.innerHeight - viewport.height > 160);
	update();
	viewport?.addEventListener('resize', update);
	return () => viewport?.removeEventListener('resize', update);
}
