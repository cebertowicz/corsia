/**
 * Decide from stable heights, independent of the message's current position. `textHeight` is one line of body text, never the caret's
 * own height: that is gone while text is selected or the editor has no focus, and the message must not drop onto the bar's buttons then.
 * The line keeps CodeMirror's five pixels of scroll air above the message, and the message its 12 pixels above the bar.
 */
export function saveErrorAboveReviewBar(top: number, barTop: number | null, messageHeight: number, textHeight: number): boolean {
	return barTop !== null && barTop - top >= messageHeight + 12 + textHeight + 5;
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
