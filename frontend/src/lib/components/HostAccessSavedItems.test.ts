import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import HostAccessPendingRequestDrawer from './HostAccessPendingRequestDrawer.svelte';
import { approvalReady } from '$lib/hostAccess/leaseFormat';
import type { HostAccessLease } from '$lib/api/hostAccess';
import { externalLease } from '../../../e2e/fixtures/external-agent-lease';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
});
afterEach(async () => {
	if (component) await unmount(component);
	component = null;
	host.remove();
});

function lease(items: { name: string; label: string }[] | undefined): HostAccessLease {
	const request = externalLease();
	request.requested_policy_exceptions = [];
	if (items) request.saved_items = items;
	return request;
}

function show(request: HostAccessLease, stale = false) {
	component = mount(HostAccessPendingRequestDrawer, { target: host, props: {
		lease: request, stale, deciding: false, rejectDisabled: false,
		approveDisabled: stale || !approvalReady(request),
		onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
	} });
	flushSync();
}

it('lists one saved item under the plan with the singular sentence', () => {
	show(lease([{ name: 'billing-key', label: 'Billing key' }]));
	const section = host.querySelector('.saved-items')!;
	expect(host.querySelector('.plan')!.nextElementSibling).toBe(section);
	expect(section.querySelector('.label')!.textContent).toBe('Saved items');
	expect(section.querySelector('p')!.textContent)
		.toBe('The command gets the value of the saved item below and can send it to any site.');
	expect(Array.from(section.querySelectorAll('ul > li'), (item) => item.textContent)).toEqual(['Billing key']);
	expect(section.textContent).not.toContain('billing-key');
});

it('lists several saved items, one bullet each, with the plural sentence', () => {
	show(lease([{ name: 'billing-key', label: 'Billing key' }, { name: 'deploy-token', label: 'Deploy token' }]));
	const section = host.querySelector('.saved-items')!;
	expect(section.querySelector('p')!.textContent)
		.toBe('The command gets the value of each saved item below and can send it to any site.');
	expect(Array.from(section.querySelectorAll('ul > li'), (item) => item.textContent))
		.toEqual(['Billing key', 'Deploy token']);
});

it('shows a long label in full', () => {
	const label = 'Deploy token for the staging site that the nightly release job pushes the signed build to';
	show(lease([{ name: 'deploy-token', label }]));
	const item = host.querySelector('.saved-items li')!;
	expect(item.textContent).toBe(label);
	expect(item.getAttribute('title')).toBeNull();
});

it.each([undefined, []])('has no saved-items section when the access lists none (%s)', (items) => {
	show(lease(items));
	expect(host.querySelector('.saved-items')).toBeNull();
	expect(host.textContent).not.toContain('Saved items');
});

it('keeps the stale line under the agent name with items listed', () => {
	show(lease([{ name: 'billing-key', label: 'Billing key' }]), true);
	expect(host.querySelector('.lease-heading .lease-stale')!.textContent).toBe('Couldn’t check');
	expect(host.querySelector('.saved-items li')!.textContent).toBe('Billing key');
});
