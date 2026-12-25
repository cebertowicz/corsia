import { tick } from 'svelte';
import { NEAR_BOTTOM_PX } from '$lib/nearBottom';

const READER_PLACED = 'corsia:reader-placed';

/** A script has just moved the transcript to what its reader asked for. No wheel, touch or key says so, so the mover does. */
export function readerPlaced(transcript: HTMLElement): void {
	transcript.dispatchEvent(new Event(READER_PLACED));
}

export function onReaderPlaced(transcript: HTMLElement | undefined, note: () => void): () => void {
	transcript?.addEventListener(READER_PLACED, note);
	return () => transcript?.removeEventListener(READER_PLACED, note);
}

/** Keeps transcript scrolling separate from the component's rendering and landing state. */
export class MessageListScrollControl {
	#pendingReleaseFrame: number | null = null;
	#userScrollEpoch = 0;
	#savedBottomOffset = 0;

	constructor(
		private readonly element: () => HTMLElement | undefined,
		private readonly setNearBottom: (nearBottom: boolean) => void,
		private readonly setIgnoringScroll: (ignoring: boolean) => void,
	) {}

	get userScrollEpoch(): number { return this.#userScrollEpoch; }

	noteUserScroll(): void {
		this.#userScrollEpoch++;
		this.endProgrammaticScroll();
		this.syncNearBottom();
	}

	syncNearBottom(): void {
		const el = this.element();
		if (!el) return;
		this.setNearBottom(el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX);
	}

	beginProgrammaticScroll(write: () => void): void {
		if (!this.element()) return;
		this.setIgnoringScroll(true);
		write();
		this.#releaseNextFrame();
	}

	/** Reads the reader's place again a frame after a write, unless `settle` needs one more. */
	#releaseNextFrame(settle?: () => boolean): void {
		if (this.#pendingReleaseFrame !== null) cancelAnimationFrame(this.#pendingReleaseFrame);
		this.#pendingReleaseFrame = requestAnimationFrame(() => {
			this.#pendingReleaseFrame = null;
			if (settle?.()) return this.#releaseNextFrame(settle);
			this.setIgnoringScroll(false);
			this.syncNearBottom();
		});
	}

	requestBottom(blocked: () => boolean, follow: () => void): void {
		if (blocked()) return;
		const epoch = this.#userScrollEpoch;
		tick().then(() => {
			if (epoch !== this.#userScrollEpoch || blocked()) return;
			follow();
		});
	}

	/**
	 * Rows can arrive before the write's frame ends. They are not the reader scrolling away, so the pin follows them.
	 * `nextFrame` holds the pin now and writes only once the current frame has laid out.
	 */
	writeBottom(nextFrame = false): void {
		if (!this.element()) return;
		this.setIgnoringScroll(true);
		if (!nextFrame) this.#moveToBottom();
		let owed = nextFrame;
		let held = this.#extent();
		this.#releaseNextFrame(() => {
			// If neither the rows nor the room for them changed, a move is the reader's: a scrollbar drag sends no wheel, touch or key.
			const now = this.#extent();
			if (!owed && now === held) return false;
			owed = false;
			held = now;
			// Hold one more frame even if nothing moved: when the room shrank, the browser moved the view and has yet to report it.
			this.#moveToBottom();
			return true;
		});
	}

	#extent(): string {
		const el = this.element();
		return `${el?.scrollHeight}/${el?.clientHeight}`;
	}

	#moveToBottom(): void {
		const el = this.element();
		if (el) el.scrollTop = el.scrollHeight;
	}

	captureBottomOffset(): void {
		const el = this.element();
		if (!el) return;
		this.#savedBottomOffset = Math.max(0, el.scrollHeight - el.scrollTop - el.clientHeight);
	}

	restoreBottomOffset(): void {
		if (this.#savedBottomOffset === 0) return this.writeBottom();
		this.beginProgrammaticScroll(() => {
			const el = this.element();
			if (el) el.scrollTop = Math.max(0, el.scrollHeight - el.clientHeight - this.#savedBottomOffset);
		});
	}

	dispose(): void {
		this.endProgrammaticScroll();
	}

	private endProgrammaticScroll(): void {
		if (this.#pendingReleaseFrame !== null) {
			cancelAnimationFrame(this.#pendingReleaseFrame);
			this.#pendingReleaseFrame = null;
		}
		this.setIgnoringScroll(false);
	}
}
