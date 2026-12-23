import { readNodeAsk, type NodeAsk } from '$lib/api/activityQueue';
import type { OperatorNode } from '$lib/api/plans';
import { moveFailed, placeAsk } from '$lib/components/activity/activityPlacing.svelte';
import { todayIn, type SetAsideChoice } from '$lib/components/activity/activityPlace';
import { setAsideItems } from '$lib/components/activity/askMenu';
import { isCommentTask } from '$lib/components/comments/commentTask';
import type { MenuItem } from '$lib/components/ui/Menu.svelte';
import { toasts } from '$lib/stores/toast';

/**
 * How long an opening menu waits for the ask's place; past it, the menu opens and nothing in it moves afterwards.
 * Basis: about three times the slowest read measured on a plan with 1,614 open rows (136 ms; the table is in
 * cebertowicz/corsia#4585), which leaves room for a slow remote connection.
 */
export const PLACE_WAIT_MS = 400;
const NOTHING: NodeAsk = { ask: null, nodeRevision: null, serverNow: null, timeZone: null };

/**
 * The set-aside part of a plan row's menu: the choices its ask's row in Activity offers. The ask is read as the menu
 * opens. A slow or failed read never adds an item under the pointer: the menu opens without Back to Today, and a
 * choice waits for the read, or reads again after a failure. A row that asks the person nothing reads nothing, nor does a
 * document's comment task: while its replies show in Notifications, Your tasks doesn't list it.
 */
export function createPlanRowAsk(node: OperatorNode) {
	const asks = node.requires_user_action && !isCommentTask(node);
	let ready = $state(!asks);
	let items = $state<MenuItem[]>([]);
	let day = todayIn({ zone: null, skewMs: 0 });
	const read = asks ? readNodeAsk(node.id, node.revision) : Promise.resolve(NOTHING);

	function draw(found: NodeAsk | null) {
		if (ready) return;
		if (found) {
			const at = Date.parse(found.serverNow ?? '');
			day = todayIn({ zone: found.timeZone, skewMs: Number.isFinite(at) ? at - Date.now() : 0 });
			items = found.ask ? setAsideItems(found.ask.place === 'later', day) : [];
		} else if (node.kind === 'task') items = setAsideItems(false, day);
		ready = true;
	}
	const timer = asks ? setTimeout(() => draw(null), PLACE_WAIT_MS) : undefined;
	void read.then(draw, () => draw(null)).finally(() => clearTimeout(timer));

	return {
		/** The menu can open: what it offers no longer changes. */
		get ready() { return ready; },
		get items() { return items; },
		async place(choice: SetAsideChoice): Promise<void> {
			const found = await read.catch(() => readNodeAsk(node.id, node.revision)).catch(() => null);
			if (!found) toasts.show(moveFailed(choice), 'error');
			else if (!found.ask) toasts.show('This isn’t waiting on you anymore.', 'error');
			else await placeAsk(found.ask.key, choice, day, () => {});
		},
	};
}
