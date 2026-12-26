<script lang="ts">
	import type { OperatorNode, OperatorUserAction } from '$lib/api/plans';
	import { untrack } from 'svelte';
	import Menu, { type MenuItem } from '$lib/components/ui/Menu.svelte';
	import SetAsideDay from '$lib/components/activity/SetAsideDay.svelte';
	import { asideChoice, finishItems, PICK_A_DAY } from '$lib/components/activity/askMenu';
	import type { SetAsideChoice } from '$lib/components/activity/activityPlace';
	import { createPlanRowAsk } from './planRowAsk.svelte';
	import { dismissCommentAttention } from '$lib/api/docs';
	import { isCommentTask } from '$lib/components/comments/commentTask';

	/**
	 * A plan row's actions, in three groups: set aside, on what waits on the person (the same choices as its row in
	 * Activity); where it sits on the plan; and what finishes it, last.
	 */
	let {
		node,
		x,
		y,
		trigger,
		onAction,
		onMove,
		canReorder,
		canMoveUp,
		canMoveDown,
		onClose,
	}: {
		node: OperatorNode;
		x: number;
		y: number;
		/** The control in the row that takes focus back when the menu or the day picker closes. */
		trigger: HTMLElement | null;
		/** Resolves to the server's refusal text, or null once the action landed. */
		onAction: (action: OperatorUserAction) => Promise<string | null> | void;
		onMove: (direction: 'up' | 'down' | 'top') => Promise<string | null>;
		canReorder: boolean;
		canMoveUp: boolean;
		canMoveDown: boolean;
		onClose: () => void;
	} = $props();

	const ask = untrack(() => createPlanRowAsk(node));
	/** The day picker opens beside the whole row, as it does in Activity. */
	const row = $derived(trigger?.closest<HTMLElement>('.tree-row') ?? trigger);
	let picking = $state(false);
	let busy = $state(false);
	let error = $state<string | null>(null);

	const stopsWorker = $derived(
		node.child?.available === true && node.user_actions.some((a) => a === 'close_node' || a === 'mark_done'),
	);
	const steers = $derived(isCommentTask(node) ? [] : node.user_actions);
	const items = $derived<MenuItem[]>([
		...ask.items,
		...(canReorder ? [
			{ id: 'move_up', label: 'Move up', disabled: !canMoveUp, group: 'plan' },
			{ id: 'move_down', label: 'Move down', disabled: !canMoveDown, group: 'plan' },
			{ id: 'move_top', label: 'Move to top', disabled: !canMoveUp, group: 'plan' },
		] : []),
		...(steers.includes('pause_node') ? [{ id: 'pause_node', label: 'Pause', group: 'plan' }] : []),
		...(steers.includes('resume_node') ? [{ id: 'resume_node', label: 'Resume', group: 'plan' }] : []),
		...finishItems([...(node.comment_attention ? ['dismiss_comments'] : []), ...steers]),
	]);

	/** The menu closes first, as a set-aside in Activity does; a toast says where the task went, with Undo. */
	function setAside(choice: SetAsideChoice) {
		onClose();
		void ask.place(choice);
	}
	function select(id: string) {
		if (id === PICK_A_DAY) { picking = true; return; }
		const choice = asideChoice(id);
		if (choice) setAside(choice);
		else void run(id);
	}

	/** Every action, Won't do included, is one tap: no prompt stands in front of it. */
	async function run(action: string) {
		if (busy) return;
		busy = true;
		error = null;
		const failure = action.startsWith('move_')
			? await onMove(action.slice(5) as 'up' | 'down' | 'top')
			: action === 'dismiss_comments' && node.comment_attention
				? await dismiss(node.comment_attention.artifact_id)
				: await onAction(action as OperatorUserAction);
		busy = false;
		if (failure) error = failure;
		else onClose();
	}

	/** Dismiss all has its own failure copy; Done and Won't do keep the one their action returns. */
	async function dismiss(artifactId: string): Promise<string | null> {
		try {
			await dismissCommentAttention(artifactId);
			return null;
		} catch {
			return 'Couldn’t dismiss comments. Try again.';
		}
	}
</script>

{#if picking}
	<SetAsideDay anchor={row} onDay={(day) => setAside({ day })} restoreFocus={() => trigger?.focus()} {onClose} />
{:else if ask.ready}
	<Menu
		ariaLabel={`Actions for ${node.title}`}
		{items}
		{x}
		{y}
		{busy}
		note={stopsWorker ? 'Marking this done or Won’t do also stops the agent working on it.' : null}
		{error}
		onSelect={select}
		{onClose}
	/>
{/if}
