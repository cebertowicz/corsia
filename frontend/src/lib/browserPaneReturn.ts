/**
 * A phone that leaves the app (to copy a password, say) can lose the pane's stream while it is away (#3578).
 * When the person comes back, the pane runs the same reconnect its Reconnect action runs, once per return.
 *
 * The phone may report the stream's end before or after it says the app is visible again, so a return also
 * arms the one attempt for a close that arrives before the server is heard from again.
 */
export class BrowserPaneReturn {
	private armed = false;
	private attempt = false;

	constructor(
		/** True while the pane shows its ended stream, the state its Reconnect action answers. */
		private readonly streamEnded: () => boolean,
		private readonly reconnect: () => void,
		private readonly doc: Document = document
	) {}

	/** Starts watching for the person's return; call the result to stop. */
	listen(): () => void {
		const changed = () => {
			if (this.doc.visibilityState !== 'visible') this.armed = false;
			else if (this.streamEnded()) this.run();
			else this.armed = true;
		};
		this.doc.addEventListener('visibilitychange', changed);
		return () => this.doc.removeEventListener('visibilitychange', changed);
	}

	/** The server spoke, so the stream outlived the person's absence. */
	heard() {
		this.armed = false;
	}

	/** A live stream closed: reconnects if it is the close a return was waiting for. */
	closed() {
		if (this.armed && this.doc.visibilityState === 'visible') this.run();
	}

	/** Ends the return's attempt, whatever its outcome; true if one was running. */
	settled(): boolean {
		const was = this.attempt;
		this.attempt = false;
		return was;
	}

	private run() {
		this.armed = false;
		this.reconnect();
		this.attempt = true;
	}
}

/** A press or typing from the person, after which a "Reconnected." line has said what it needed to. */
export function personPress(message: object): boolean {
	const { type, eventType } = message as { type?: unknown; eventType?: unknown };
	return type === 'input_keyboard' || type === 'clipboard_paste' || (type === 'input_mouse' && eventType === 'mousePressed');
}
