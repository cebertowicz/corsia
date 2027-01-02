// Escape and a dialog: the window-capture fallback acts only for an Escape that lands on the page itself or the dialog's scrim.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import Modal from './Modal.svelte';
import Menu from './Menu.svelte';

const mounted: Record<string, unknown>[] = [];
afterEach(() => { while (mounted.length) unmount(mounted.pop()!); document.body.innerHTML = ''; });

function openDialog(label: string, onClose: () => void) {
	const host = document.createElement('div');
	document.body.appendChild(host);
	const children = createRawSnippet(() => ({ render: () => `<button class="inside">${label}</button>` }));
	mounted.push(mount(Modal, { target: host, props: { ariaLabel: label, onClose, children } }));
	flushSync();
}

const escapeOn = (el: Element) => el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));

describe('Escape over a dialog', () => {
	it('closes a menu opened from the dialog and leaves the dialog open', () => {
		const dialogClose = vi.fn();
		openDialog('Dialog', dialogClose);
		const menuHost = document.createElement('div');
		document.body.appendChild(menuHost);
		const menuClose = vi.fn();
		mounted.push(mount(Menu, { target: menuHost, props: { ariaLabel: 'Actions', items: [{ id: 'a', label: 'Edit' }], x: 20, y: 20, onSelect: vi.fn(), onClose: menuClose } }));
		flushSync();
		const item = document.querySelector<HTMLElement>('[role="menuitem"]')!;
		item.focus();
		escapeOn(item);
		expect(menuClose).toHaveBeenCalledTimes(1);
		expect(dialogClose).not.toHaveBeenCalled();
	});

	it('closes only the topmost of two stacked dialogs when focus is inside it', () => {
		const lower = vi.fn();
		const upper = vi.fn();
		openDialog('Gear', lower);
		openDialog('Confirm', upper);
		const confirmButton = document.querySelectorAll<HTMLElement>('.inside')[1]!;
		confirmButton.focus();
		escapeOn(confirmButton);
		expect(upper).toHaveBeenCalledTimes(1);
		expect(lower).not.toHaveBeenCalled();
	});

	it('closes the dialog on an Escape that lands on the page body', () => {
		const onClose = vi.fn();
		openDialog('Dialog', onClose);
		(document.activeElement as HTMLElement | null)?.blur();
		escapeOn(document.body);
		expect(onClose).toHaveBeenCalledTimes(1);
	});

	it('keeps Tab in a dialog that ends in a collapsed group', () => {
		const host = document.body.appendChild(document.createElement('div'));
		const children = createRawSnippet(() => ({
			render: () => '<div><button class="inside">First</button><details><summary>More</summary><button>Hidden</button></details></div>',
		}));
		mounted.push(mount(Modal, { target: host, props: { ariaLabel: 'Dialog', onClose: vi.fn(), children } }));
		flushSync();
		const heading = document.querySelector<HTMLElement>('summary')!;
		heading.focus();
		const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true });
		heading.dispatchEvent(tab);
		expect(tab.defaultPrevented).toBe(true);
		expect(document.activeElement?.textContent).toBe('First');
	});

	it('closes the dialog on an Escape that lands on its scrim', () => {
		const onClose = vi.fn();
		openDialog('Dialog', onClose);
		escapeOn(document.querySelector('.modal-layer .bg')!);
		expect(onClose).toHaveBeenCalledTimes(1);
	});
});
