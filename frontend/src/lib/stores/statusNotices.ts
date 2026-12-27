import { writable } from 'svelte/store';

/**
 * The strip's live height, the room the content leaves for it, and whether automatic removal can leave that room behind.
 * On a clear the room outlasts the live height until the capsule has gone. `atOnce`: Open cleared it, and the document it
 * shows is drawn without the room, so the room closes with the line and waits for nothing.
 */
export const statusNoticeLayout = writable({ height: 0, readingHeight: 0, holdOnShrink: false, atOnce: false });
