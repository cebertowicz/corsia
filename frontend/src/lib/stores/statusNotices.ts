import { writable } from 'svelte/store';

/**
 * The status-notice strip's laid-out height under the header, in px (0 with no notice). The shell publishes it as
 * `--status-notices-height`; every view that starts below the header adds it to its top padding.
 */
export const statusNoticesHeight = writable(0);
