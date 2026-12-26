import { focusableElements } from '$lib/actions/focusTrap';

/** How long a finger rests on a row before it opens the menu. */
export const LONG_PRESS_MS = 500;
/** A finger that travels further than this is scrolling, not pressing. */
const PRESS_SLOP_PX = 10;

export interface OpenRowMenu<T> {
	item: T;
	x: number;
	y: number;
	/** What had focus, so closing returns it there. */
	trigger: HTMLElement | null;
}

/** What a pointer's menu hands focus back to: the control pressed, else the row, else the row's first control. */
function controlAt(event: Event): HTMLElement {
	const row = event.currentTarget as HTMLElement;
	const controls = focusableElements(row);
	return controls.filter((control) => control.contains(event.target as Node)).at(-1)
		?? (row.tabIndex >= 0 ? row : controls[0] ?? row);
}

/**
 * Opens a row's `ui/Menu` by right-click, Shift+F10 or the context-menu key on
 * a focused row, and a touch
 * long-press whose ending tap is swallowed so it activates neither the row nor
 * the menu item that opened under the finger. A row the user has nothing to do
 * on leaves the browser's own menu alone. The row carries `data-menu-open` from
 * the moment its menu is asked for until it closes, for its surface to mark, so
 * a menu that waits on a read has already answered the press.
 */
export function createRowMenu<T>(canAct: (item: T) => boolean) {
	let open = $state<OpenRowMenu<T> | null>(null);
	let pressTimer: ReturnType<typeof setTimeout> | null = null;
	let pressFrom: { x: number; y: number } | null = null;
	let disarmTap: (() => void) | null = null;
	let marked: HTMLElement | null = null;

	/**
	 * The press that opened the menu still ends in a mousedown and a click wherever the finger
	 * lifts, which is over the menu or, at its rounded corner, the backdrop. Swallow that one click
	 * anywhere on the page, keep its mousedown from taking focus out of the menu (its keys, Escape
	 * included, need focus inside it), and touch nothing once the next press starts.
	 */
	function swallowEndingTap() {
		disarmTap?.();
		const swallow = (event: MouseEvent) => {
			event.preventDefault();
			event.stopPropagation();
			disarm();
		};
		const keepFocus = (event: MouseEvent) => event.preventDefault();
		const disarm = () => {
			window.removeEventListener('mousedown', keepFocus, true);
			window.removeEventListener('click', swallow, true);
			window.removeEventListener('pointerdown', disarm, true);
			disarmTap = null;
		};
		window.addEventListener('mousedown', keepFocus, true);
		window.addEventListener('click', swallow, true);
		window.addEventListener('pointerdown', disarm, true);
		disarmTap = disarm;
	}

	function mark(row: HTMLElement | null) {
		marked?.removeAttribute('data-menu-open');
		marked = row;
		marked?.setAttribute('data-menu-open', '');
	}

	function show(item: T, x: number, y: number, trigger: HTMLElement | null, row: HTMLElement) {
		mark(row);
		open = { item, x, y, trigger };
	}

	function cancelPress() {
		if (pressTimer) clearTimeout(pressTimer);
		pressTimer = null;
		pressFrom = null;
	}

	function close() {
		const trigger = open?.trigger;
		open = null;
		mark(null);
		if (trigger?.isConnected) trigger.focus();
	}

	const api = {
		get open() {
			return open;
		},
		close,
		/** Opens the menu for a row from code (a link that lands on it), below the row as the menu key does. */
		openFor(item: T, row: HTMLElement) {
			if (!canAct(item)) return;
			const box = row.getBoundingClientRect();
			show(item, box.left, box.bottom, row, row);
		},
		onContextMenu(event: MouseEvent, item: T) {
			if (!canAct(item)) return;
			event.preventDefault();
			show(item, event.clientX, event.clientY, controlAt(event), event.currentTarget as HTMLElement);
		},
		onKeydown(event: KeyboardEvent, item: T) {
			const asked = event.key === 'ContextMenu' || (event.key === 'F10' && event.shiftKey);
			if (!asked || !canAct(item)) return;
			event.preventDefault();
			const target = event.target as HTMLElement;
			const box = target.getBoundingClientRect();
			show(item, box.left, box.bottom, target, event.currentTarget as HTMLElement);
		},
		onPointerDown(event: PointerEvent, item: T) {
			if (event.pointerType !== 'touch' || !canAct(item)) return;
			cancelPress();
			pressFrom = { x: event.clientX, y: event.clientY };
			const { x, y } = pressFrom;
			const trigger = controlAt(event);
			const row = event.currentTarget as HTMLElement;
			pressTimer = setTimeout(() => {
				cancelPress();
				swallowEndingTap();
				show(item, x, y, trigger, row);
			}, LONG_PRESS_MS);
		},
		onPointerMove(event: PointerEvent) {
			if (!pressFrom) return;
			const moved = Math.hypot(event.clientX - pressFrom.x, event.clientY - pressFrom.y);
			if (moved > PRESS_SLOP_PX) cancelPress();
		},
		onPointerEnd: cancelPress,
		/** The row's event handlers, spread onto the element so the row stays small. */
		rowHandlers: (item: T) => ({
			oncontextmenu: (event: MouseEvent) => api.onContextMenu(event, item),
			onkeydown: (event: KeyboardEvent) => api.onKeydown(event, item),
			onpointerdown: (event: PointerEvent) => api.onPointerDown(event, item),
			onpointermove: api.onPointerMove,
			onpointerup: api.onPointerEnd,
			onpointercancel: api.onPointerEnd,
		}),
	};
	return api;
}
