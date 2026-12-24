/**
 * ArtifactRowLeave.test.ts
 *
 * The row half of the approved keep-and-cleanup design: a file that is not kept
 * shows the day it leaves where a kept row shows when it changed; Keep is the
 * first item of the row's existing menu, on those rows only; and a row cleanup
 * removed reads as what it is — greyed out, with the day it left in its
 * accessible name.
 *
 * Design: `shared/documents/DRAFT-file-keep-and-cleanup.md`, "How the Files
 * list behaves" and FK5/FK7.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, unmount } from 'svelte';
import ArtifactRow from './ArtifactRow.svelte';

vi.mock('$lib/linkTargetResolver', () => ({ openExternalUrl: vi.fn() }));

// Local noon, so the day the row names is the day the test names it in any
// runner time zone.
const at = (year: number, month: number, day: number) => new Date(year, month - 1, day, 12).toISOString();
const localDay = (year: number, month: number, day: number) =>
	new Date(year, month - 1, day, 12).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });

function rowNode(overrides: Record<string, unknown> = {}) {
	return {
		kind: 'artifact', id: 'a1', integration: 'workspace', type: 'document',
		external_id: 'pricing-comparison.md', title: null, name: 'pricing-comparison.md',
		path: '/workspace/pricing-comparison.md', retention: 'ephemeral', surfacing: 'visible',
		pinned: false, pin_eligible: true, retirement_exempt: false, state: 'active',
		updated_at: at(2026, 11, 30), kept: false, leave_date: null, description: null, metadata: {},
		presentation: { label: 'Document', icon: 'file-text', capability: 'leaf-package' },
		action: { capability: 'leaf-package', disabled: false, disabled_reason: null },
		...overrides,
	};
}

function leftNode(overrides: Record<string, unknown> = {}) {
	return {
		kind: 'removed', id: '/workspace/notes.md|2026-11-29T20:00:00.000Z', name: 'notes.md',
		path: '/workspace/notes.md', is_folder: false, removed_at: at(2026, 11, 29),
		...overrides,
	};
}

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
const onHide = vi.fn();
const onPin = vi.fn();
const onKeep = vi.fn();

beforeEach(() => {
	onHide.mockReset();
	onPin.mockReset();
	onKeep.mockReset();
	host = document.createElement('div');
	document.body.appendChild(host);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
});

function mountRow(item: Record<string, unknown>): void {
	component = mount(ArtifactRow, {
		target: host,
		props: { item: item as any, threadId: 'sess-1', onHide, onPin, onKeep },
	});
	flushSync();
}

function openRowMenu(): void {
	host.querySelector<HTMLElement>('.row-outer')!.dispatchEvent(
		new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 24, clientY: 24 })
	);
	flushSync();
}

function menuItems(): string[] {
	return [...document.querySelectorAll('[role="menuitem"]')].map((item) => item.textContent?.trim() ?? '');
}

/** What a screen reader would read as the row's name: its text, minus what the row hides from it. */
function nameWithoutHidden(row: Element): string {
	const parts: string[] = [];
	row.childNodes.forEach((node) => {
		if (node.nodeType === Node.ELEMENT_NODE && (node as Element).getAttribute('aria-hidden') === 'true') return;
		parts.push(node.textContent ?? '');
	});
	return parts.join(' ').replace(/\s+/g, ' ').trim();
}

describe('the leave date in place of the change time', () => {
	it('shows "Leaves <day>" where a kept row shows when it changed', () => {
		mountRow(rowNode({ leave_date: at(2026, 12, 7) }));

		expect(host.querySelector('.meta')?.textContent).toBe(`Leaves ${localDay(2026, 12, 7)}`);
	});

	it('shows the change time for a kept row that is not lapsing', () => {
		mountRow(rowNode({ kept: true, updated_at: new Date().toISOString() }));

		expect(host.querySelector('.meta')?.textContent).toBe('just now');
	});

	it('reads a lapsing kept file the same way as a temporary one', () => {
		mountRow(rowNode({ kept: true, leave_date: at(2026, 12, 7) }));

		expect(host.querySelector('.meta')?.textContent).toBe(`Leaves ${localDay(2026, 12, 7)}`);
	});
});

describe('Keep in the row menu', () => {
	it('comes first, and only on a row that shows a leave date', () => {
		mountRow(rowNode({ leave_date: at(2026, 12, 7) }));

		openRowMenu();

		expect(menuItems()).toEqual(['Keep', 'Pin to pane', 'Remove from pane']);
	});

	it('is absent from a row with no leave date', () => {
		mountRow(rowNode({ kept: true }));

		openRowMenu();

		expect(menuItems()).toEqual(['Pin to pane', 'Remove from pane']);
	});

	it('saves the row it was opened on', () => {
		mountRow(rowNode({ leave_date: at(2026, 12, 7) }));

		openRowMenu();
		[...document.querySelectorAll<HTMLButtonElement>('[role="menuitem"]')]
			.find((item) => item.textContent?.trim() === 'Keep')!.click();
		flushSync();

		expect(onKeep).toHaveBeenCalledWith('a1');
		expect(onPin).not.toHaveBeenCalled();
		expect(onHide).not.toHaveBeenCalled();
	});
});

describe('a row cleanup removed', () => {
	it('is greyed, opens nothing, and shows only the day it left', () => {
		mountRow(leftNode());

		expect(host.querySelector('button.row.openable')).toBeNull();
		const row = host.querySelector('.row.disabled');
		expect(row?.getAttribute('aria-disabled')).toBe('true');
		expect(host.querySelector('.meta')?.textContent).toBe(localDay(2026, 11, 29));
	});

	it('says it left in its accessible name, not only the day (FK7)', () => {
		mountRow(leftNode());

		// The visible day is hidden from the accessibility tree and the sr-only
		// text carries it, so the name still leads with the file's own name.
		expect(host.querySelector('.meta')?.getAttribute('aria-hidden')).toBe('true');
		expect(host.querySelector('.sr-only')?.textContent).toBe(`Deleted ${localDay(2026, 11, 29)}`);
		expect(nameWithoutHidden(host.querySelector('.row.disabled')!)).toBe(
			`notes.md Deleted ${localDay(2026, 11, 29)}`,
		);
	});

	it('opens no menu, because there is no artifact left to act on', () => {
		mountRow(leftNode());

		openRowMenu();

		expect(menuItems()).toEqual([]);
	});

	it('draws a folder that left with the same plain glyph as a file', () => {
		mountRow(leftNode({ name: 'session-work', is_folder: true }));

		expect(host.querySelector('.name')?.textContent).toBe('session-work');
		expect(host.querySelector('.meta')?.textContent).toBe(localDay(2026, 11, 29));
	});
});
