import { readable, type Readable } from 'svelte/store';

const MOBILE_QUERY = '(max-width: 768px)';

/** Environments without `matchMedia` (SSR, jsdom) report the query as unmatched. */
function supported(): boolean {
	return typeof window !== 'undefined' && typeof window.matchMedia === 'function';
}

function createMatchMediaStore(query: string): Readable<boolean> {
	return readable<boolean>(
		supported() && window.matchMedia(query).matches,
		(set) => {
			if (!supported()) return;
			const mql = window.matchMedia(query);
			const handler = (e: MediaQueryListEvent | MediaQueryList) => set(e.matches);
			set(mql.matches);
			mql.addEventListener('change', handler);
			return () => mql.removeEventListener('change', handler);
		}
	);
}

export const isMobile = createMatchMediaStore(MOBILE_QUERY);
// Match the inclusive close-layer breakpoint in HomeShell.
export const isMainDrawerWidth = createMatchMediaStore('(width <= 1024px)');

/** A touch screen too short to hold a comment card beside its text (a phone held sideways, 393px tall): it opens comments in the sheet a portrait phone uses, and its document header stays one row. One query for both, so a short desktop window gets neither. */
export const SHORT_TOUCH_QUERY = '(any-pointer: coarse) and (max-height: 30em)';
export const isShortTouch = createMatchMediaStore(SHORT_TOUCH_QUERY);

/** True from a 1280px-wide window (80em, the unit SetupShell's own breakpoints use), where first-run setup shows its living mark beside each screen. */
export const isSetupWide = createMatchMediaStore('(min-width: 80em)');

/** True when the user asked for reduced motion — transitions become instant. */
export const prefersReducedMotion = createMatchMediaStore('(prefers-reduced-motion: reduce)');
