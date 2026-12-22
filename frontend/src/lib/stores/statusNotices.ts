import { derived, writable } from 'svelte/store';

/** The strip's live height and whether automatic removal can leave the reading inset behind. */
export const statusNoticeLayout = writable({ height: 0, holdOnShrink: false });
export const statusNoticesHeight = derived(statusNoticeLayout, ({ height }) => height);
