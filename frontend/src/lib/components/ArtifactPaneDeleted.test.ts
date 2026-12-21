/**
 * ArtifactPaneDeleted.test.ts
 *
 * The list half of the approved keep-and-cleanup design: what cleanup removed
 * is a collapsed "Deleted" group at the end of the list, drawn in today's group
 * and greyed-row styles, and Keep on any row that shows a leave date — including
 * one inside a worktree group — reaches the keep route on Pin's save path.
 *
 * Design: `shared/documents/DRAFT-file-keep-and-cleanup.md`, rules 5 and 6.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import { token } from '$lib/stores/auth';
import ArtifactPane from './ArtifactPane.svelte';

vi.mock('$lib/api/docs', async (importOriginal) => {
	const original = await importOriginal<typeof import('$lib/api/docs')>();
	return { ...original, fetchArtifactPane: vi.fn(), setArtifactDisplay: vi.fn().mockResolvedValue({}) };
});
vi.mock('$lib/api/artifactKeep', () => ({ setArtifactKept: vi.fn().mockResolvedValue({}) }));

import { setArtifactKept } from '$lib/api/artifactKeep';

const at = (year: number, month: number, day: number) => new Date(year, month - 1, day, 12).toISOString();
const localDay = (year: number, month: number, day: number) =>
	new Date(year, month - 1, day, 12).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

function rowNode(overrides: Record<string, unknown> = {}) {
	return {
		kind: 'artifact', id: 'a1', integration: 'workspace', type: 'document',
		external_id: 'welcome-email.md', title: null, name: 'welcome-email.md',
		path: '/workspace/welcome-email.md', retention: 'ephemeral', surfacing: 'visible',
		pinned: false, pin_eligible: true, retirement_exempt: false, state: 'active',
		updated_at: at(2026, 11, 30), kept: false, leave_date: at(2026, 12, 3), description: null, metadata: {},
		presentation: { label: 'Document', icon: 'file-text', capability: 'leaf-package' },
		action: { capability: 'leaf-package', disabled: false, disabled_reason: null },
		...overrides,
	};
}

function leftNode(name: string, year: number, month: number, day: number) {
	return {
		kind: 'removed', id: `/workspace/${name}|${at(year, month, day)}`, name,
		path: `/workspace/${name}`, is_folder: false, removed_at: at(year, month, day),
	};
}

function paneData() {
	return {
		nodes: [
			rowNode({ id: 't1', name: 'pricing-comparison.md' }),
			{
				kind: 'worktree-group', key: '/repo/.worktrees/onboarding', label: 'onboarding-copy',
				branch: 'onboarding-copy', file_count: 2, attention: false,
				children: [
					rowNode({ id: 'g1', name: 'welcome-email.md' }),
					rowNode({ id: 'g2', name: 'faq.md', kept: true, leave_date: null }),
				],
			},
			{
				kind: 'worktree-group', key: 'deleted', label: 'Deleted', branch: '',
				file_count: 2, attention: false,
				children: [
					leftNode('scratch-numbers.csv', 2026, 11, 29),
					leftNode('old-agenda.md', 2026, 11, 26),
				],
			},
		],
		needs_attention: [],
	};
}

let host: HTMLElement;
let component: Record<string, unknown> | null = null;

beforeEach(() => {
	token.set('tok');
	host = document.createElement('div');
	document.body.appendChild(host);
	vi.mocked(setArtifactKept).mockReset().mockResolvedValue({} as never);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	token.set(null);
});

function mountPane(data: Record<string, unknown>): void {
	component = mount(ArtifactPane, { target: host, props: { threadId: 'sess-1', demo: data as any } });
	flushSync();
}

function groupButton(label: string): HTMLButtonElement {
	return [...host.querySelectorAll<HTMLButtonElement>('button.group-row')]
		.find((row) => row.textContent?.includes(label))!;
}

function rowSummaries(scope: Element): string[] {
	return [...scope.querySelectorAll('.row-outer')].map(
		(row) => `${row.querySelector('.name')?.textContent}|${row.querySelector('.meta')?.textContent}`,
	);
}

function openMenuOf(name: string): void {
	const row = [...host.querySelectorAll<HTMLElement>('.row-outer')]
		.find((candidate) => candidate.querySelector('.name')?.textContent === name)!;
	row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 24, clientY: 24 }));
	flushSync();
}

function closeMenu(): void {
	document.querySelector('.menu-backdrop')?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
	flushSync();
}

function menuItem(label: string): HTMLButtonElement | undefined {
	return [...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')]
		.find((item) => item.textContent?.trim() === label);
}

describe('the Deleted group', () => {
	it('is a collapsed group at the end named for what happened', () => {
		mountPane(paneData());

		const groups = [...host.querySelectorAll<HTMLButtonElement>('button.group-row')];
		expect(groups.map((row) => row.textContent?.includes('Deleted'))).toEqual([false, true]);
		expect(groupButton('Deleted').getAttribute('aria-expanded')).toBe('false');
		// Nothing inside it is drawn until it is opened, and it leads the pane's end.
		expect(host.textContent).not.toContain('scratch-numbers.csv');
	});

	it('shows each row greyed with only the day it left once opened', () => {
		mountPane(paneData());

		groupButton('Deleted').click();
		flushSync();

		const children = [...host.querySelectorAll('.group-children')].at(-1)!;
		expect(rowSummaries(children)).toEqual([
			`scratch-numbers.csv|${localDay(2026, 11, 29)}`,
			`old-agenda.md|${localDay(2026, 11, 26)}`,
		]);
		expect(children.querySelectorAll('.row.disabled')).toHaveLength(2);
		expect(children.querySelector('button.row.openable')).toBeNull();
	});

	it('shows an eye only the day, and tells a reader the file is gone', () => {
		mountPane(paneData());

		groupButton('Deleted').click();
		flushSync();

		const first = [...host.querySelectorAll('.group-children')].at(-1)!.querySelector('.row-outer')!;
		// FK7: the day on its own is decoration next to the file, so it is hidden and the
		// row's name carries what happened — the file's name plus "Deleted" and the day.
		expect(first.querySelector('.meta.reason')?.getAttribute('aria-hidden')).toBe('true');
		expect(first.querySelector('.sr-only')?.textContent).toBe(`Deleted ${localDay(2026, 11, 29)}`);
		expect(first.querySelector('.name')?.textContent).toBe('scratch-numbers.csv');
		expect(first.textContent).toContain(`Deleted ${localDay(2026, 11, 29)}`);
	});
});

describe('Keep from the list', () => {
	it('saves a leaving row inside a worktree group through the keep route', async () => {
		mountPane(paneData());

		groupButton('onboarding-copy').click();
		flushSync();
		openMenuOf('welcome-email.md');
		expect(menuItem('Keep')).toBeTruthy();
		menuItem('Keep')!.click();

		await vi.waitFor(() => {
			expect(setArtifactKept).toHaveBeenCalledWith('g1', 'sess-1');
		});
	});

	it('offers no Keep on a row inside the Deleted group', () => {
		mountPane(paneData());

		groupButton('Deleted').click();
		flushSync();
		openMenuOf('scratch-numbers.csv');

		expect(menuItem('Keep')).toBeUndefined();
		expect(menuItem('Remove from pane')).toBeUndefined();
	});

	it('holds the row busy while the save is in flight, as Pin does', async () => {
		let settle: () => void = () => {};
		vi.mocked(setArtifactKept).mockImplementationOnce(() => new Promise((resolve) => {
			settle = () => resolve({} as never);
		}));
		mountPane(paneData());

		openMenuOf('pricing-comparison.md');
		menuItem('Keep')!.click();
		flushSync();

		openMenuOf('pricing-comparison.md');
		expect(menuItem('Remove from pane')?.getAttribute('aria-disabled')).toBe('true');

		settle();
		await vi.waitFor(() => {
			closeMenu();
			openMenuOf('pricing-comparison.md');
			expect(menuItem('Remove from pane')?.hasAttribute('aria-disabled')).toBe(false);
		});
	});
});
