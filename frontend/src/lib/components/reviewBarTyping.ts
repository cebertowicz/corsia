import { isEditableTarget } from '$lib/editableTarget';

type Bar = {
	/** Whether a node is part of the bar (its own fields are not the page's). */
	inside: (node: Node) => boolean;
	/** The question line's button, which opens and closes the details. */
	line: () => Element | undefined;
	open: () => boolean;
	setOpen: (open: boolean) => void;
};

/**
 * Typing into a field on a touch screen raises a keyboard over the window's bottom, and where the browser resizes the page
 * for it, open details would leave the field little room. So the details fold while the person types and come back as the
 * person left them when typing ends, unless the person opened or closed them meanwhile (`chose`). Focus is the one signal
 * every keyboard shares, whether or not the page is resized for it.
 */
export class TypingFold {
	private typing = false;
	private folded = false;

	constructor(private readonly bar: Bar) {}

	/** The person opened or closed the details: that choice stands when typing ends. */
	chose() {
		this.folded = false;
	}

	/** Listens for typing anywhere in the document; returns the stop. */
	watch(): () => void {
		const typingIn = (target: EventTarget | null) =>
			window.matchMedia?.('(pointer: coarse)').matches === true && isEditableTarget(target) && !this.bar.inside(target as Node);
		const focusIn = (event: FocusEvent) => this.update(typingIn(event.target));
		const focusOut = (event: FocusEvent) => {
			// A tap on the line that ends typing (focus moving onto it) is the person's choice: its click decides, so nothing
			// is brought back first for that click to undo.
			if (event.relatedTarget && event.relatedTarget === this.bar.line()) this.typing = false;
			else this.update(typingIn(event.relatedTarget));
		};
		document.addEventListener('focusin', focusIn);
		document.addEventListener('focusout', focusOut);
		return () => {
			document.removeEventListener('focusin', focusIn);
			document.removeEventListener('focusout', focusOut);
			this.typing = false;
		};
	}

	private update(typing: boolean) {
		if (typing === this.typing) return;
		this.typing = typing;
		if (typing) {
			this.folded = this.bar.open();
			this.bar.setOpen(false);
		} else if (this.folded) {
			this.folded = false;
			this.bar.setOpen(true);
		}
	}
}
