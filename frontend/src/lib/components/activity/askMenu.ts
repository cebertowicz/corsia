import type { MenuItem } from '$lib/components/ui/Menu.svelte';
import { DISMISS_ALL } from '$lib/components/comments/commentTask';
import { choiceDay, type SetAsideChoice } from './activityPlace';

/**
 * What the person can do with one thing that waits on them, in one order and one set of words, wherever its menu opens:
 * its row in Activity and its row in a chat's plan. What can be undone comes first; what ends the ask comes last.
 */

export type FinishAction = 'dismiss_comments' | 'mark_done' | 'close_node';

/** The id that opens the day picker; every other set-aside id is the choice itself. */
export const PICK_A_DAY = 'pick';
const ASIDE_IDS: readonly string[] = ['today', 'later', 'tomorrow', 'next-week'];

/** Set aside: Back to Today first, only when the ask is in Later. `today` is the person's day, which dates the choices. */
export const setAsideItems = (back: boolean, today: string): MenuItem[] => [
	...(back ? [{ id: 'today', label: 'Back to Today', group: 'aside' }] : []),
	{ id: 'later', label: 'Later', group: 'aside' },
	{ id: 'tomorrow', label: 'Tomorrow', detail: choiceDay('tomorrow', today), group: 'aside' },
	{ id: 'next-week', label: 'Next week', detail: choiceDay('next-week', today), group: 'aside' },
	{ id: PICK_A_DAY, label: 'Pick a day…', group: 'aside' },
];

/** The set-aside choice a menu id stands for, or null for any other item. */
export const asideChoice = (id: string): SetAsideChoice | null => (ASIDE_IDS.includes(id) ? (id as SetAsideChoice) : null);

const FINISH: Record<FinishAction, MenuItem> = {
	dismiss_comments: { id: 'dismiss_comments', label: DISMISS_ALL, group: 'finish' },
	mark_done: { id: 'mark_done', label: 'Done', group: 'finish' },
	close_node: { id: 'close_node', label: 'Won’t do', danger: true, group: 'finish' },
};

/** Finish it: Dismiss all on comments, Done, then Won't do last, each only where it applies. */
export const finishItems = (actions: readonly string[]): MenuItem[] =>
	(['dismiss_comments', 'mark_done', 'close_node'] as const).filter((action) => actions.includes(action)).map((action) => FINISH[action]);

export const isFinish = (id: string): id is FinishAction => id in FINISH;
