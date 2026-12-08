import type { BrowserPaneStats } from '$lib/browserPaneStats';

type FrameMessage = { metadata: Record<string, unknown>; data: string; seq?: unknown; input?: unknown };

/**
 * Decodes the stream's JPEG frames for the pane. Decodes run in parallel, so a frame that finishes after a newer one
 * arrived is dropped. An undecodable frame keeps the last good picture and warns once; a drawing failure is not caught here.
 */
export class BrowserPaneFrames {
	private generation = 0;
	private warned = false;

	constructor(
		private readonly stats: BrowserPaneStats,
		/** Shows a decoded frame at the page size it was sent with. */
		private readonly show: (image: HTMLImageElement, width: number, height: number, metadata: Record<string, unknown>) => void
	) {}

	/** Decodes one frame message; a frame without its page size is ignored. */
	decode(message: FrameMessage) {
		const { metadata } = message;
		if (typeof metadata.deviceWidth !== 'number' || typeof metadata.deviceHeight !== 'number') return;
		const width = metadata.deviceWidth;
		const height = metadata.deviceHeight;
		const generation = ++this.generation;
		const painted = this.stats.arrived(message);
		const next = new Image();
		next.src = `data:image/jpeg;base64,${message.data}`;
		void next.decode().then(() => {
			if (generation !== this.generation) return painted(false);
			this.show(next, width, height, metadata);
			painted(true);
		}, (error) => {
			if (!this.warned) console.warn('Browser pane could not decode a frame', error);
			this.warned = true;
		});
	}
}
