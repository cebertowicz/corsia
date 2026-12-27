/**
 * Selecting an option's words never chooses it. The option's label turns any click on its words into a choice, and a drag,
 * a double-click or a press-and-hold ends in a click too. So a press that selected something is stopped before the label
 * acts on it. The first click of a double-click looks like a plain one and has already chosen, so what stood before it is
 * remembered and put back once the sequence ends in a selection. A press on words that carry a comment opens its thread
 * and is not the option's. The option's own control (a click on it, arrow keys, Space) is left alone.
 */
type Standing = Pick<Selection, 'anchorNode' | 'anchorOffset' | 'focusNode' | 'focusOffset' | 'isCollapsed'>;
function standing(): Standing | null {
	const now = document.getSelection();
	return now && { anchorNode: now.anchorNode, anchorOffset: now.anchorOffset, focusNode: now.focusNode, focusOffset: now.focusOffset, isCollapsed: now.isCollapsed };
}
const same = (a: Standing | null, b: Standing | null) => a?.anchorNode === b?.anchorNode && a?.anchorOffset === b?.anchorOffset
	&& a?.focusNode === b?.focusNode && a?.focusOffset === b?.focusOffset;

/** `use:selectingKeepsChoice` on the options' own box. `remember` notes the choice and its saved draft, and returns what puts both back. */
export function selectingKeepsChoice(node: HTMLElement, { remember }: { remember: () => () => void }): { destroy: () => void } {
	let atPress: Standing | null = null;
	let putBack: (() => void) | null = null;
	const down = () => { atPress = standing(); };
	const click = (event: MouseEvent) => {
		const target = event.target as Element;
		if (target.matches('input, textarea') || !target.closest('label')) return;
		if (target.closest('[data-comment-ids]')) { event.preventDefault(); return; }
		const now = standing(), again = event.detail > 1;
		if (!again) putBack = remember();
		if (!now || now.isCollapsed || (!again && same(now, atPress))) return;
		event.preventDefault();
		if (again) putBack?.();
	};
	node.addEventListener('pointerdown', down, true);
	node.addEventListener('click', click);
	return { destroy() { node.removeEventListener('pointerdown', down, true); node.removeEventListener('click', click); } };
}
