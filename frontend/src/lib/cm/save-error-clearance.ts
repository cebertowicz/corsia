/** Decide from stable heights, independent of the message's current position. */
export function saveErrorAboveReviewBar(top: number, barTop: number | null, messageHeight: number, caretHeight: number): boolean {
	return barTop !== null && barTop - top >= messageHeight + 12 + caretHeight + 10;
}

export interface SaveErrorGeometry {
	top: number;
	bottom: number;
	messageTop: number;
	caretTop: number;
	caretBottom: number;
	focused: boolean;
	empty: boolean;
	wasVisible: boolean;
	pressing: boolean;
}

/** Match CodeMirror's five-pixel scroll air, giving that air and then spare line spacing up when the pane is short. */
export function saveErrorClearance(g: SaveErrorGeometry): { room: number; move: number } {
	const room = Math.max(0, Math.min(g.bottom - g.messageTop, g.bottom - g.top - (g.caretBottom - g.caretTop) - 10));
	const move = g.focused && g.empty && g.wasVisible && !g.pressing ? Math.max(0, g.caretBottom + room + 5 - g.bottom) : 0;
	return { room, move };
}
