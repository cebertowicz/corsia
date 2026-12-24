/** Receipt and state vectors never prove durability, especially for deletions. */
export class DocumentDurability {
	private localGeneration = 0;
	private ackGeneration = 0;
	private coveredGeneration = -1;
	private writtenGeneration = 0;
	private replayedGeneration = 0;
	private untouchedGeneration = 0;
	private messages = new Map<string, number>();

	constructor(readonly storeId: string) {}

	get clean(): boolean { return this.coveredGeneration >= this.localGeneration; }

	localTransaction(): void { this.localGeneration++; }

	/** A local transaction no landed flush has written yet: the only work a flush from this tab has to do. */
	get unwritten(): boolean { return this.writtenGeneration < this.localGeneration; }

	/** Nothing is left to save: the document is untouched, or every local transaction is acked and a landed flush wrote it.
	 * Acked alone is only server memory, so a save waits for this. */
	get saved(): boolean { return this.untouched || (this.clean && !this.unwritten); }

	/** Nobody has edited this document here and its file already has its text, so a save has nothing to do, acked or not. */
	get untouched(): boolean { return this.localGeneration === this.untouchedGeneration; }

	/** The transactions so far came from the device copy while the document opened, not from typing. */
	deviceReplayed(): void { this.replayedGeneration = this.localGeneration; }

	/** The file already has this document's text as it opened, so nothing is owed to it. */
	matchesFile(): void {
		this.written(this.localGeneration);
		if (this.localGeneration === this.replayedGeneration) this.untouchedGeneration = this.localGeneration;
	}

	/** A flush that started at this local generation landed, so every transaction up to it is in the file. */
	written(generation: number): void { this.writtenGeneration = Math.max(this.writtenGeneration, generation); }

	/** Retrying an immutable message must retain the generation of its original bytes. */
	messageBuilt(id: string): void {
		if (!this.messages.has(id)) this.messages.set(id, this.localGeneration);
	}

	acknowledge(storeId: string, ids: string[]): void {
		if (storeId !== this.storeId) return;
		this.ackGeneration++;
		for (const id of ids) {
			const generation = this.messages.get(id);
			if (generation === undefined) continue;
			this.coveredGeneration = Math.max(this.coveredGeneration, generation);
			this.messages.delete(id);
		}
	}

	snapshot(): { localGeneration: number; ackGeneration: number } {
		return { localGeneration: this.localGeneration, ackGeneration: this.ackGeneration };
	}
}
