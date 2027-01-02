/**
 * A sheet in a drawer whose content is `natural` px tall: it lays out at that height, or at its cap when the cap is lower, its body
 * then showing only part of its content.
 */
export function sheet(backdropBottom: number, natural = 600): HTMLElement {
	const backdrop = document.createElement('div');
	backdrop.setAttribute('data-adaptive-drawer', '');
	backdrop.getBoundingClientRect = () => ({ bottom: backdropBottom, top: 0, left: 0, right: 393, width: 393, height: backdropBottom, x: 0, y: 0, toJSON: () => ({}) });
	const panel = document.createElement('div');
	panel.getBoundingClientRect = () => {
		const cap = Number.parseFloat(panel.style.getPropertyValue('--drawer-text-cap'));
		const height = Number.isFinite(cap) ? Math.min(natural, cap) : natural;
		return { bottom: backdropBottom, top: backdropBottom - height, left: 0, right: 393, width: 393, height, x: 0, y: backdropBottom - height, toJSON: () => ({}) };
	};
	const body = document.createElement('div');
	body.className = 'drawer-body';
	Object.defineProperty(body, 'scrollHeight', { get: () => natural });
	Object.defineProperty(body, 'clientHeight', { get: () => panel.getBoundingClientRect().height });
	panel.append(body);
	backdrop.append(panel);
	document.body.append(backdrop);
	return panel;
}

export function scroller(scrollHeight: number, clientHeight: number, scrollTop: number): HTMLElement {
	const el = document.createElement('div');
	Object.defineProperty(el, 'scrollHeight', { value: scrollHeight });
	Object.defineProperty(el, 'clientHeight', { value: clientHeight });
	el.scrollTop = scrollTop;
	el.style.paddingBottom = '10px';
	document.body.append(el);
	return el;
}
