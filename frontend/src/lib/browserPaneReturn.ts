/**
 * A phone that leaves the app (to copy a password, say) can lose the pane's stream while it is away (#3578).
 * When the person comes back to an ended stream, this runs the pane's Reconnect action for them, once per return.
 *
 * The phone may report the stream's end before or after it says the app is visible again, so a return also
 * arms that one reconnect for a close that arrives before the server is heard from again.
 * It keeps no state about the reconnect itself: the new connection shows its own outcome, as the Reconnect action's does.
 */
export class BrowserPaneReturn {
	private armed = false;

	constructor(
		/** True while the pane offers its Reconnect action for an ended stream. */
		private readonly streamEnded: () => boolean,
		/** The pane's Reconnect action. */
		private readonly reconnect: () => void,
		private readonly doc: Document = document
	) {}

	/** Starts watching for the person's return; call the result to stop. */
	listen(): () => void {
		const changed = () => {
			this.armed = false;
			if (this.doc.visibilityState !== 'visible') return;
			if (this.streamEnded()) this.reconnect();
			else this.armed = true;
		};
		this.doc.addEventListener('visibilitychange', changed);
		return () => this.doc.removeEventListener('visibilitychange', changed);
	}

	/** The server spoke, so the stream outlived the person's absence. */
	heard() {
		this.armed = false;
	}

	/** A live stream closed and the pane now offers its Reconnect action: runs it if a return was waiting for this close. */
	closed() {
		if (!this.armed || this.doc.visibilityState !== 'visible') return;
		this.armed = false;
		this.reconnect();
	}
}
