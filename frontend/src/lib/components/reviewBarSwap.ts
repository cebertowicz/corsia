import { ms } from '$lib/popoverMotion';

/** A new state replaces the old in place: the old row fades out as the new fades in, stacked in one grid cell, so the slot keeps its height (motion.md, content swaps in place). `content` fades only the ask's in-flow text, never the floating capsule, which has its own slide. */
export function swap(node: Element, { leaving, content = false }: { leaving: boolean; content?: boolean }) {
	const duration = ms('--dur-tight') * (leaving ? 0.7 : 1);
	if (content) return { duration, tick: (t: number) => (node as HTMLElement).style.setProperty('--rb-fade', String(t)) };
	return { duration, css: (t: number) => `opacity: ${t}` };
}
