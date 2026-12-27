import { get, writable } from 'svelte/store';
import { docSaveDrafts, type DocSaveDraft } from './docSaveDrafts';

/** Read-only queue state: what the save cue shows, and whether leaving the page would lose text. */
export interface DocSaveActivity {
	writeInFlight: boolean;
	resaveQueued: boolean;
	awaitingReconnect: boolean;
	confirmationOwed: boolean;
}

export const idleDocSaveActivity: DocSaveActivity = {
	writeInFlight: false,
	resaveQueued: false,
	awaitingReconnect: false,
	confirmationOwed: false,
};

const activity = writable<Record<string, DocSaveActivity>>({});
export const docSaveActivities = { subscribe: activity.subscribe };

/** The file has this text. A write still on its way counts against it: text put back meanwhile is not in the file yet. */
export function draftSaved(draft: DocSaveDraft, { writeInFlight, resaveQueued }: DocSaveActivity = idleDocSaveActivity): boolean {
	return draft.editText === draft.savedText && !writeInFlight && !resaveQueued;
}

export function unsavedDraftKeys(): string[] {
	const activities = get(docSaveActivities);
	return Object.entries(get(docSaveDrafts)).filter(([key, draft]) => !draftSaved(draft, activities[key])).map(([key]) => key);
}

/** The queue retains the maps and the only writer; consumers receive subscribe only. */
export function createDocSaveActivityProjection(maps: {
	inflight: ReadonlyMap<string, Promise<boolean>>;
	needsResave: ReadonlyMap<string, boolean>;
	reconnectWaits: ReadonlyMap<string, () => void>;
	confirmationsOwed: ReadonlyMap<string, true>;
}) {
	return {
		publish(key: string): void {
			activity.update((all) => ({
				...all,
				[key]: {
					writeInFlight: maps.inflight.has(key),
					resaveQueued: maps.needsResave.has(key),
					awaitingReconnect: maps.reconnectWaits.has(key),
					confirmationOwed: maps.confirmationsOwed.has(key),
				},
			}));
		},
		clear(key: string): void {
			activity.update((all) => {
				if (!(key in all)) return all;
				const next = { ...all };
				delete next[key];
				return next;
			});
		},
	};
}
