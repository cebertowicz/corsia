// A dialog's accessible name: its title, unless the caller names it another way.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import Modal from './Modal.svelte';

const mounted: Record<string, unknown>[] = [];
afterEach(() => { while (mounted.length) unmount(mounted.pop()!); document.body.innerHTML = ''; });

const children = createRawSnippet(() => ({ render: () => '<p>Body</p>' }));
const head = createRawSnippet(() => ({ render: () => '<h2 id="own-heading">Drawn heading</h2>' }));

function openDialog(name: { title: string } | { ariaLabel: string } | { ariaLabelledBy: string }, rest: Record<string, unknown> = {}) {
	mounted.push(mount(Modal, { target: document.body, props: { ...name, ...rest, onClose: vi.fn(), children } }));
	flushSync();
	return document.querySelector<HTMLElement>('.modal')!;
}

describe('the name of a dialog', () => {
	it.each(['dialog', 'alertdialog'] as const)('is its title, for role %s', (role) => {
		const dialog = openDialog({ title: 'Access for GitHub' }, { role });
		expect(dialog.getAttribute('role')).toBe(role);
		expect(dialog.getAttribute('aria-label')).toBe('Access for GitHub');
	});

	it("is the caller's own label when it gives one", () => {
		const dialog = openDialog({ ariaLabel: 'Longer name' }, { title: 'Short' });
		expect(dialog.getAttribute('aria-label')).toBe('Longer name');
	});

	it('is the element the caller points at, with no second name beside it', () => {
		const dialog = openDialog({ ariaLabelledBy: 'own-heading' }, { title: 'Unused', head });
		expect(dialog.getAttribute('aria-labelledby')).toBe('own-heading');
		expect(dialog.hasAttribute('aria-label')).toBe(false);
	});
});
