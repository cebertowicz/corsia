import { describe, expect, it } from 'vitest';
import { saveErrorAboveReviewBar, saveErrorClearance } from './save-error-clearance';

describe('save error placement', () => {
	it('places the message above the bar when a line and its air just fit', () => {
		expect(saveErrorAboveReviewBar(100, 195, 60, 18)).toBe(true);
		expect(saveErrorAboveReviewBar(100, 194, 60, 18)).toBe(false);
	});

	it('uses the foot without a review bar and accounts for a three-line message', () => {
		expect(saveErrorAboveReviewBar(100, null, 60, 18)).toBe(false);
		expect(saveErrorAboveReviewBar(100, 215, 80, 18)).toBe(true);
		expect(saveErrorAboveReviewBar(100, 214, 80, 18)).toBe(false);
	});
});

const ordinary = { top: 100, bottom: 500, messageTop: 400, caretTop: 390, caretBottom: 410, focused: true, empty: true, wasVisible: true, pressing: false };

describe('save error clearance', () => {
	it('gives CodeMirror the message room and moves only as far as the next key would', () => {
		expect(saveErrorClearance(ordinary)).toEqual({ room: 100, move: 15 });
		expect(saveErrorClearance({ ...ordinary, caretTop: 360, caretBottom: 380 })).toEqual({ room: 100, move: 0 });
	});

	it('caps the room to leave the caret on screen when space is tight', () => {
		const result = saveErrorClearance({ ...ordinary, top: 246, bottom: 351, messageTop: 275, caretTop: 276, caretBottom: 294 });
		expect(result).toEqual({ room: 76, move: 24 });
	});

	it('does not scroll a selection, an unfocused or scrolled-away editor, or a touch in progress', () => {
		for (const change of [{ focused: false }, { empty: false }, { wasVisible: false }, { pressing: true }]) {
			expect(saveErrorClearance({ ...ordinary, ...change }).move).toBe(0);
		}
	});
});
