import { derived, writable } from 'svelte/store';

/**
 * The strip's live height, the room the content leaves for it, and whether automatic removal can leave that room behind.
 * On a clear the room outlasts the live height until the capsule has gone.
 */
export const statusNoticeLayout = writable({ height: 0, readingHeight: 0, holdOnShrink: false });
export const statusNoticesHeight = derived(statusNoticeLayout, ({ height }) => height);
