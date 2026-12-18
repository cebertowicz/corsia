import type { DeviceDocument } from './deviceDocument';

/** How long a device write stays open before the copy counts as not saved. A write that begins and finishes inside it is every keystroke. */
export const DEVICE_SETTLE_MS = 2000;

/**
 * Whether the person is told the device copy is not saved. Only a copy that really is not: the store failed, or a
 * write has stayed open past the settling window. A write that begins and finishes inside that window happens on
 * every keystroke, and a line that follows it moves the document under the person's cursor.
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

	get unsaved(): boolean { return Boolean(this.error()) || this.open; }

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
		const remaining = Math.max(0, DEVICE_SETTLE_MS - (Date.now() - this.since));
		this.timer = setTimeout(() => {
			this.timer = null;
			if (this.device?.saved) return;
			this.open = true;
			this.changed();
		}, remaining);
	}
}
