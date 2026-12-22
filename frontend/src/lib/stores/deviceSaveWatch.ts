import type { DeviceDocument } from './deviceDocument';

/**
 * How long a document write may stay open before it counts as stuck and the person is told. One window for every such
 * write: the live save's "Still saving" notice has used it since #2537, and the device copy follows the same rule rather
 * than a second number. It is not a measured device time: a device write slower than this shows the line, which then
 * follows what is true.
 */
export const WRITE_STUCK_AFTER_MS = 2000;

/**
 * Whether the person is told the device copy is not saved. Only a copy that really is not: its store failed, at attach
 * or at any time after, or a write has stayed open past `WRITE_STUCK_AFTER_MS`. Device writes begin and finish on
 * keystrokes, and a line that followed each one would move the document under the person's cursor.
 *
 * It reads the copy's own saved flag as it moves. It is the one reader of that flag for this wording and keeps no
 * second writer of it.
 */
export class DeviceSaveWatch {
	private device: DeviceDocument | null = null;
	private unsubscribe: (() => void) | null = null;
	private open = false;
	private since = 0;
	private timer: ReturnType<typeof setTimeout> | null = null;

	constructor(private readonly changed: () => void, private readonly error: () => string) {}

	get unsaved(): boolean { return Boolean(this.error() || this.device?.error) || this.open; }

	/** Follow this copy, in place of any copy followed before, until `stop`. */
	attach(copy: DeviceDocument): void {
		this.stop();
		this.device = copy;
		this.unsubscribe = copy.subscribe(() => { this.track(); this.changed(); });
		this.track();
	}

	stop(): void {
		this.unsubscribe?.();
		this.unsubscribe = null;
		this.clearTimer();
		this.device = null;
		this.since = 0;
		this.open = false;
	}

	private clearTimer(): void {
		if (this.timer !== null) clearTimeout(this.timer);
		this.timer = null;
	}

	private track(): void {
		const copy = this.device;
		if (!copy) return;
		if (copy.saved) {
			this.clearTimer();
			this.since = 0;
			this.open = false;
			return;
		}
		if (this.timer !== null) return;
		if (this.since === 0) this.since = Date.now();
		const remaining = Math.max(0, WRITE_STUCK_AFTER_MS - (Date.now() - this.since));
		this.timer = setTimeout(() => {
			this.timer = null;
			if (this.device?.saved) return;
			this.open = true;
			this.changed();
		}, remaining);
	}
}
