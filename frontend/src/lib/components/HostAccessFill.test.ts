import { flushSync, mount, unmount } from 'svelte';
import { afterEach, expect, it, vi } from 'vitest';
import HostAccessPendingRequestDrawer from './HostAccessPendingRequestDrawer.svelte';
import HostAccessPendingTrigger from './HostAccessPendingTrigger.svelte';
import HostAccessActiveLeaseDrawer from './HostAccessActiveLeaseDrawer.svelte';
import HostAccessActiveLeaseChip from './HostAccessActiveLeaseChip.svelte';
import { approvalReady, fillDurations, fillKindLabel, owner, pendingLabel } from '$lib/hostAccess/leaseFormat';
import { decideHostAccessLease, type HostAccessFill, type HostAccessItem } from '$lib/api/hostAccess';

vi.mock('$lib/api/request', () => ({ apiFetch: vi.fn() }));

const targets: HTMLElement[] = [];
afterEach(() => { for (const target of targets.splice(0)) target.remove(); });

function fill(overrides: Partial<HostAccessFill> = {}): HostAccessFill {
	return {
		id: 'fill-1', kind: 'fill', state: 'awaiting_user', thread_id: 'agent', root_thread_id: 'agent',
		agent: 'Bookkeeper', root_agent: 'Bookkeeper', site: 'https://example.com', domain: 'example.com', fill_kind: 'login', username: 'me@example.com', item_label: null, choice_unset: false,
		revision: 1, application_hash: 'a'.repeat(64), decision_capability: 'capability',
		max_duration_seconds: 1800, requested_duration_seconds: null, duration_seconds: null, standing: false, expires_at: null,
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
		...overrides,
	};
}

function target(): HTMLElement {
	const element = document.createElement('div');
	document.body.appendChild(element);
	targets.push(element);
	return element;
}

function durationSelect(host: HTMLElement): HTMLSelectElement | null {
	return host.querySelector<HTMLSelectElement>('select[id^="fill-duration-"]');
}

function optionTexts(host: HTMLElement): string[] {
	return [...(durationSelect(host)?.options ?? [])].map((option) => option.textContent?.trim() ?? '');
}

function selected(host: HTMLElement): string | undefined {
	const select = durationSelect(host);
	return select ? select.options[select.selectedIndex]?.textContent?.trim() : undefined;
}

/** Pick a choice the way the native picker does: set the value, then fire change. */
function choose(host: HTMLElement, value: string): void {
	const select = durationSelect(host)!;
	select.value = value;
	select.dispatchEvent(new Event('change', { bubbles: true }));
	flushSync();
}

function pending(request: HostAccessFill, props: Record<string, unknown> = {}) {
	const host = target();
	const onApprove = vi.fn();
	const onReject = vi.fn();
	const component = mount(HostAccessPendingRequestDrawer, { target: host, props: {
		lease: request, deciding: false, rejectDisabled: false,
		approveDisabled: !approvalReady(request), onApprove, onReject, ...props,
	} });
	flushSync();
	return { host, component, onApprove, onReject };
}

it('names the agent, site and username, and approves for the duration the person picks', async () => {
	const { host, component, onApprove, onReject } = pending(fill(), { inPane: true });
	const text = host.textContent ?? '';
	expect(text).toContain('Sign in with a saved login');
	expect(text).toContain('Bookkeeper');
	expect(text).toContain('https://example.com');
	expect(text).toContain('me@example.com');
	expect(text).toContain('Needs approval');
	expect(text).toContain('The agent never sees it.');
	expect(optionTexts(host)).toEqual(['5 minutes', '15 minutes', '30 minutes', 'Until I turn it off']);
	expect(selected(host)).toBe('5 minutes');
	choose(host, '900');
	expect(selected(host)).toBe('15 minutes');
	const buttons = [...host.querySelectorAll('button')];
	buttons.find((button) => button.textContent?.trim() === 'Approve')?.click();
	expect(onApprove).toHaveBeenCalledOnce();
	expect(onApprove.mock.calls[0][1]).toBe(900);
	const reject = buttons.find((button) => button.textContent?.trim() === 'Reject')!;
	reject.click();
	expect(onReject).toHaveBeenCalledOnce();
	// Approve is the one solid action; Reject is today's secondary button, the same size, right beside it.
	const approve = buttons.find((button) => button.textContent?.trim() === 'Approve')!;
	expect(approve.classList.contains('primary')).toBe(true);
	expect(reject.classList.contains('secondary')).toBe(true);
	expect(reject.classList.contains('md') && approve.classList.contains('md')).toBe(true);
	expect(reject.nextElementSibling).toBe(approve);
	expect(buttons.filter((button) => button.classList.contains('primary'))).toHaveLength(1);
	await unmount(component);
});

it('draws its own head in the Activity pane: the kind, the agent and the status, with nothing to dismiss it', async () => {
	const { host, component } = pending(fill(), { inPane: true });
	const head = host.querySelector('.decision-head')!;
	expect(head.querySelector('.head-label')?.textContent).toBe('Sign in with a saved login');
	expect(head.querySelector('h2')?.textContent).toBe('Bookkeeper');
	expect(head.querySelector('.status')?.textContent).toBe('Needs approval');
	// The pane closes by its own list, so the sheet draws no Done; a drawer's own head carries it.
	expect(head.querySelector('button')).toBeNull();
	expect([...host.querySelectorAll('button')].some((button) => button.textContent?.trim() === 'Done')).toBe(false);
	await unmount(component);
});

it('in a drawer draws no head: the drawer\'s own head carries the kind, and the sheet opens on the agent\'s name', async () => {
	const { host, component } = pending(fill());
	expect(host.querySelector('.decision-head')).toBeNull();
	expect(host.textContent).not.toContain('Needs approval');
	expect([...host.querySelectorAll('button')].some((button) => button.textContent?.trim() === 'Done')).toBe(false);
	// The agent's name heads the body, as the host-access sheet's body does.
	expect(host.querySelector('.decision-body > .lease-heading .lease-owner')?.textContent).toBe('Bookkeeper');
	await unmount(component);
});

it('in a drawer shows a long agent name in full, with no ellipsis', async () => {
	const long = 'Quarterly supplier reconciliation and accounts payable follow-up for the regional cooperative';
	const { host, component } = pending(fill({ agent: long, root_agent: long }));
	const name = host.querySelector('.decision-body > .lease-heading .lease-owner')!;
	expect(name.textContent).toBe(long);
	expect(name.textContent).not.toContain('…');
	await unmount(component);
});

it('draws the duration as one select named Duration, in the sheet\'s nested field', async () => {
	const { host, component, onApprove } = pending(fill());
	const select = durationSelect(host)!;
	expect(select.closest('.field')?.classList.contains('nested')).toBe(true);
	// The select's name is its own label; the drawn label is the sheet's section label, like Site and Username.
	expect(host.querySelector(`label[for="${select.id}"]`)?.textContent?.trim()).toBe('Duration');
	expect(select.closest('section')?.querySelector('.section-label')?.textContent).toBe('Duration');
	choose(host, '1800');
	[...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Approve')?.click();
	expect(onApprove.mock.calls[0][1]).toBe(1800);
	await unmount(component);
});

it('offers nothing above the cap the server sends', () => {
	expect(fillDurations(1800)).toEqual([300, 900, 1800]);
	expect(fillDurations(900)).toEqual([300, 900]);
	expect(fillDurations(0)).toEqual([]);
});

it('cannot be approved when incomplete, and says why', async () => {
	// Without its decision fields neither decision can be sent (the control disables Reject too).
	const incomplete = pending(fill({ decision_capability: '' }), { rejectDisabled: true });
	expect(incomplete.host.querySelector('.blocked-line')?.textContent?.trim()).toBe('This request is missing details CORSIA needs to check it, so you can’t approve or reject it. It clears when CORSIA restarts.');
	const buttons = [...incomplete.host.querySelectorAll<HTMLButtonElement>('.decision-buttons button')];
	// Approve is shown disabled, never hidden, so Reject keeps its place; reading again won't help, so no Retry.
	expect(buttons.map((button) => [button.textContent?.trim(), button.disabled])).toEqual([['Reject', true], ['Approve', true]]);
	expect([...incomplete.host.querySelectorAll('button')].map((button) => button.textContent?.trim())).not.toContain('Retry');
	await unmount(incomplete.component);
	// Below the shortest duration there is nothing to pick: Approve is off, and the drawer says why.
	const short = pending(fill({ max_duration_seconds: 120 }));
	expect(short.host.querySelector('.blocked-line')?.textContent?.trim()).toBe('This request is missing details CORSIA needs to check it, so you can’t approve it. Reject it and the agent can ask again.');
	expect([...short.host.querySelectorAll<HTMLButtonElement>('button')].find((button) => button.textContent?.trim() === 'Approve')?.disabled).toBe(true);
	await unmount(short.component);
	expect(approvalReady(fill({ max_duration_seconds: 299 }))).toBe(false);
	expect(approvalReady(fill({ max_duration_seconds: 300 }))).toBe(true);
	expect(approvalReady(fill({ site: '' }))).toBe(false);
	expect(approvalReady(fill({ state: 'active' }))).toBe(false);
});

it('keeps today’s request card for host access, with its duration badge', () => {
	const lease = { id: 'lease-1', kind: 'lease', state: 'awaiting_user', root_thread_id: 'agent',
		root_thread_title: 'Bookkeeper', requested_duration_seconds: 900 } as unknown as HostAccessItem;
	const host = target();
	const component = mount(HostAccessPendingTrigger, { target: host, props: { request: lease, open: false, onclick: vi.fn() } });
	flushSync();
	expect(host.querySelector('.eyebrow')?.textContent).toBe('Temporary host access');
	expect(host.querySelector('.pending-owner')?.textContent).toBe('Bookkeeper');
	expect(host.querySelector('.pill')?.textContent?.trim()).toBe('15 minutes');
	expect(host.querySelector('.pending-action')?.textContent).toBe('Review →');
	void unmount(component);
});

it('shows a pending fill as one more request in the same card: its kind, the agent and the site', async () => {
	const host = target();
	const onclick = vi.fn();
	const component = mount(HostAccessPendingTrigger, { target: host, props: {
		request: fill(), open: false, onclick,
	} });
	flushSync();
	const button = host.querySelector('button')!;
	expect(button.getAttribute('aria-label')).toBe('Review a request to sign in with a saved login');
	expect(pendingLabel(fill())).toBe('Review a request to sign in with a saved login');
	expect(button.classList.contains('pending-request-trigger')).toBe(true);
	expect(button.querySelector('.eyebrow')?.textContent).toBe('Saved login');
	expect(button.querySelector('.pending-owner')?.textContent).toBe('Bookkeeper');
	expect(button.querySelector('.pending-site')?.getAttribute('title')).toBe(fill().site);
	// The entry shows the site without its scheme; the title and the drawer keep the full address.
	expect(button.querySelector('.pending-site')?.textContent).toBe(fill().site.replace(/^https:\/\//, ''));
	expect(button.querySelector('.pending-site')?.textContent).not.toContain('://');
	// It asks for no duration (the person picks one), so there is no duration badge.
	expect(host.querySelector('.pill')).toBeNull();
	expect(button.querySelector('.pending-action')?.textContent).toBe('Review →');
	button.click();
	expect(onclick).toHaveBeenCalledOnce();
	await unmount(component);
	expect(owner(fill({ agent: ' ' }))).toBe('An agent');
});

it('shows a live grant with its time left and revokes it', async () => {
	const host = target();
	const onRevoke = vi.fn();
	const active = fill({
		state: 'active', revision: 2, duration_seconds: 900, expires_at: '2026-01-01T00:15:00Z',
	});
	const component = mount(HostAccessActiveLeaseDrawer, { target: host, props: {
		lease: active, nowMs: Date.parse('2026-01-01T00:05:00Z'), disabled: false, deciding: false, onRevoke,
	} });
	flushSync();
	const text = host.textContent ?? '';
	expect(text).toContain('CORSIA fills in the password on this site for the agent. The agent never sees it.');
	expect(text).not.toContain('can sign in to');
	expect(text).toContain('15 minutes');
	expect(text).toContain('10:00');
	expect(text).not.toContain('Reviewer');
	const revoke = [...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Revoke approval');
	expect(revoke?.classList.contains('secondary')).toBe(true);
	revoke?.click();
	expect(onRevoke).toHaveBeenCalledOnce();
	await unmount(component);
});

it('labels a live grant chip as a saved login, not host access', async () => {
	const host = target();
	const component = mount(HostAccessActiveLeaseChip, { target: host, props: {
		lease: fill({ state: 'active', revision: 2, duration_seconds: 300, expires_at: '2026-01-01T00:05:00Z' }),
		nowMs: Date.parse('2026-01-01T00:00:00Z'), open: false, deciding: false, disabled: false,
		onOpen: vi.fn(), onClose: vi.fn(), onRevoke: vi.fn(),
	} });
	flushSync();
	const trigger = host.querySelector('.active-chip-trigger')!;
	// Today's chip: its kind is its name, the countdown beside the icon; the padlock tells it from host access's shield.
	expect(trigger.getAttribute('aria-label')).toBe('Saved login');
	expect(trigger.querySelector('.countdown')?.textContent).toBe('5:00');
	expect(trigger.querySelector('.countdown')?.getAttribute('aria-hidden')).toBe('true');
	const icon = trigger.querySelector('svg.host-access-icon')!;
	expect(icon.getAttribute('aria-hidden')).toBe('true');
	expect(icon.querySelector('path')?.getAttribute('d')).toBe('M7 11V8a5 5 0 0 1 10 0v3M6 11h12v10H6z');
	await unmount(component);
});

it('posts a fill decision to the fill route with the picked duration only on approve', async () => {
	const { apiFetch } = await import('$lib/api/request');
	const fetch = vi.mocked(apiFetch);
	fetch.mockResolvedValue(new Response(JSON.stringify({}), { status: 200 }));
	await decideHostAccessLease(fill(), 'approve', 900);
	expect(fetch.mock.calls[0][0]).toBe('/api/host-access/leases/fills/fill-1/approve');
	const init = fetch.mock.calls[0][1] as RequestInit;
	expect(JSON.parse(init.body as string)).toEqual({
		revision: 1, application_hash: 'a'.repeat(64), duration_seconds: 900,
	});
	expect((init.headers as Record<string, string>)['X-CORSIA-User-Decision']).toBe('capability');
	fetch.mockResolvedValue(new Response(JSON.stringify({}), { status: 200 }));
	await decideHostAccessLease(fill({ state: 'active', revision: 2 }), 'revoke');
	expect(fetch.mock.calls[1][0]).toBe('/api/host-access/leases/fills/fill-1/revoke');
	expect(JSON.parse((fetch.mock.calls[1][1] as RequestInit).body as string)).toEqual({
		revision: 2, application_hash: 'a'.repeat(64),
	});
});

// --- The duration the agent asks for, and "Until I turn it off" --------------------------------

function checked(host: HTMLElement): string | undefined {
	return selected(host);
}

function approve(host: HTMLElement): void {
	[...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Approve')?.click();
}

it('shows the full visible agent name only when a temporary worker is given standing access', async () => {
	const name = 'InternationalAccountsReconciliationAndReportingCoordinator';
	const { host, component } = pending(fill({ thread_id: 'child', root_thread_id: 'root', agent: 'Worker', root_agent: name }));
	expect(optionTexts(host)).toContain('Until I turn it off');
	expect(host.textContent).not.toContain(`Approving also lets ${name} use this login.`);
	choose(host, 'until_revoked');
	expect(host.querySelector('.hint')?.textContent).toBe(`Approving also lets ${name} use this login.`);
	choose(host, '300');
	expect(host.querySelector('.hint')).toBeNull();
	await unmount(component);
});

it.each([[false, 'login'], [true, 'login'], [false, 'item'], [true, 'item']] as const)(
	'describes the first standing choice to root or helper (helper=%s, kind=%s)', async (helper, kind) => {
	const { host, component } = pending(fill({ choice_unset: true, fill_kind: kind, ...(helper ? { thread_id: 'child', root_thread_id: 'root' } : {}) }));
	expect(host.textContent).not.toContain(`Other agents ask you each time; their scripts and commands can’t use this ${kind === 'item' ? 'saved item' : 'login'} until you add them in Credentials.`);
	choose(host, 'until_revoked');
	const select = durationSelect(host)!;
	const hint = host.querySelector('.hint')!;
	expect(hint.textContent).toContain(`Other agents ask you each time; their scripts and commands can’t use this ${kind === 'item' ? 'saved item' : 'login'} until you add them in Credentials.`);
	expect(select.getAttribute('aria-describedby')).toBe(hint.id);
	if (helper) expect(hint.textContent).toContain(`Approving also lets Bookkeeper use this ${kind === 'item' ? 'saved item' : 'login'}.`);
	choose(host, '300');
	expect(select.hasAttribute('aria-describedby')).toBe(false);
	await unmount(component);
});

it('names the saved item when a helper is given standing access', async () => {
	const { host, component } = pending(fill({ fill_kind: 'item', thread_id: 'child', root_thread_id: 'root', root_agent: 'Planner' }));
	choose(host, 'until_revoked');
	expect(host.querySelector('.hint')?.textContent).toBe('Approving also lets Planner use this saved item.');
	await unmount(component);
});

it('uses the plain label if a malformed request has no root agent', async () => {
	const { host, component } = pending(fill({ thread_id: 'child', root_thread_id: 'root', root_agent: undefined }));
	expect(optionTexts(host)).toContain('Until I turn it off');
	await unmount(component);
});

it('starts on the duration the agent asked for, and never on Until I turn it off', async () => {
	const { host, component, onApprove } = pending(fill({ requested_duration_seconds: 900 }));
	expect(optionTexts(host)).toEqual(['5 minutes', '15 minutes', '30 minutes', 'Until I turn it off']);
	expect(checked(host)).toBe('15 minutes');
	const standing = [...durationSelect(host)!.options].find((option) => option.value === 'until_revoked')!;
	expect(standing.selected).toBe(false);
	approve(host);
	expect(onApprove.mock.calls[0][1]).toBe(900);
	await unmount(component);
});

it('adds the asked-for time when it is not one of the usual choices, within the cap only', async () => {
	const asked = pending(fill({ requested_duration_seconds: 600 }));
	expect(optionTexts(asked.host))
		.toEqual(['5 minutes', '10 minutes', '15 minutes', '30 minutes', 'Until I turn it off']);
	expect(checked(asked.host)).toBe('10 minutes');
	await unmount(asked.component);
	expect(fillDurations(1800, 600)).toEqual([300, 600, 900, 1800]);
	expect(fillDurations(900, 1800)).toEqual([300, 900]);
	expect(fillDurations(1800, 0)).toEqual([300, 900, 1800]);
	expect(fillDurations(1800, 90.5)).toEqual([300, 900, 1800]);
	// Below the shortest time there is no choice at all, Until I turn it off included.
	const none = pending(fill({ max_duration_seconds: 120 }));
	expect(durationSelect(none.host)).toBeNull();
	expect(none.host.textContent).not.toContain('Until I turn it off');
	await unmount(none.component);
	// Over the cap or not a whole number of seconds: today's default, the shortest.
	for (const requested of [3600, 0, -1, 90.5, null]) {
		const view = pending(fill({ requested_duration_seconds: requested as number | null, max_duration_seconds: 1800 }));
		expect(checked(view.host)).toBe('5 minutes');
		await unmount(view.component);
	}
});

it('approves until revoked only when the person picks it', async () => {
	const { host, component, onApprove } = pending(fill({ requested_duration_seconds: 900 }));
	choose(host, 'until_revoked');
	expect(checked(host)).toBe('Until I turn it off');
	approve(host);
	expect(onApprove.mock.calls[0][1]).toBe('until_revoked');
	await unmount(component);
});

it('says nothing about revoking under any choice, so nothing moves when the choice changes', async () => {
	const { host, component } = pending(fill({ requested_duration_seconds: 900 }));
	const explainer = 'CORSIA fills in the password on this site for the agent. The agent never sees it.';
	for (const choice of ['900', 'until_revoked', '1800']) {
		choose(host, choice);
		expect(host.querySelector('.explainer')?.textContent).toBe(explainer);
		expect(host.querySelector('.field .hint')).toBeNull();
		expect(host.textContent).not.toContain('revoke');
	}
	await unmount(component);
});

it('posts until revoked, and no duration, when the person picks it', async () => {
	const { apiFetch } = await import('$lib/api/request');
	const fetch = vi.mocked(apiFetch);
	fetch.mockReset();
	fetch.mockResolvedValue(new Response(JSON.stringify({}), { status: 200 }));
	await decideHostAccessLease(fill(), 'approve', 'until_revoked');
	expect(JSON.parse((fetch.mock.calls[0][1] as RequestInit).body as string)).toEqual({
		revision: 1, application_hash: 'a'.repeat(64), until_revoked: true,
	});
});

it('shows a saved item by its label, with its own head and first line, and approves it the same way', async () => {
	const item = fill({ fill_kind: 'item', username: '', item_label: 'GitHub webhook secret' });
	expect(approvalReady(item)).toBe(true);
	expect(pendingLabel(item)).toBe('Review a request to use a saved item');
	// The kind's words live in one place: the sheet's head here, and the drawer's head in the chat.
	expect(fillKindLabel(item)).toBe('Use a saved item');
	expect(fillKindLabel(fill())).toBe('Sign in with a saved login');
	const { host, component, onApprove } = pending(item, { inPane: true });
	const text = host.textContent ?? '';
	expect(text).toContain('Use a saved item');
	expect(text).not.toContain('Sign in with a saved login');
	expect(host.querySelector('.explainer')?.textContent)
		.toBe('CORSIA fills it in on this site for the agent. The agent never sees it.');
	const labels = [...host.querySelectorAll('.section-label')].map((label) => label.textContent?.trim());
	expect(labels).toContain('Saved item');
	expect(labels).not.toContain('Username');
	expect(text).toContain('GitHub webhook secret');
	approve(host);
	expect(onApprove).toHaveBeenCalledOnce();
	await unmount(component);
});

it('names a saved item on its pending chip, its live grant and the grant chip', async () => {
	const item = fill({ fill_kind: 'item', username: '', item_label: 'GitHub webhook secret' });
	const chipHost = target();
	const chip = mount(HostAccessPendingTrigger, { target: chipHost, props: {
		request: item, open: false, onclick: vi.fn(),
	} });
	flushSync();
	expect(chipHost.querySelector('.eyebrow')?.textContent?.trim()).toBe('Saved item');
	expect(chipHost.querySelector('button')?.getAttribute('aria-label')).toBe('Review a request to use a saved item');
	await unmount(chip);
	const live = { ...item, state: 'active' as const, revision: 2, duration_seconds: 300, expires_at: '2026-01-01T00:05:00Z' };
	const drawerHost = target();
	const drawer = mount(HostAccessActiveLeaseDrawer, { target: drawerHost, props: {
		lease: live, nowMs: Date.parse('2026-01-01T00:00:00Z'), disabled: false, deciding: false,
		onRevoke: vi.fn(),
	} });
	flushSync();
	const text = drawerHost.textContent ?? '';
	// The drawer's own head carries the kind (pinned through the control); the body opens on the agent's name.
	expect(drawerHost.querySelector('.active-drawer-body > .lease-heading .lease-owner')?.textContent).toBe('Bookkeeper');
	expect(text).toContain('CORSIA fills it in on this site for the agent. The agent never sees it.');
	expect(text).toContain('Saved item');
	expect(text).toContain('GitHub webhook secret');
	expect(text).not.toContain('Username');
	await unmount(drawer);
	const grantHost = target();
	const grant = mount(HostAccessActiveLeaseChip, { target: grantHost, props: {
		lease: live, nowMs: Date.parse('2026-01-01T00:00:00Z'), open: false, deciding: false, disabled: false,
		onOpen: vi.fn(), onClose: vi.fn(), onRevoke: vi.fn(),
	} });
	flushSync();
	expect(grantHost.querySelector('.active-chip-trigger')?.getAttribute('aria-label')).toBe('Saved item');
	await unmount(grant);
});

it('does not offer Approve for a fill that lacks what its kind names', () => {
	expect(approvalReady(fill({ username: '', item_label: null }))).toBe(false);
	expect(approvalReady(fill({ fill_kind: 'item', username: '', item_label: null }))).toBe(false);
	// The kind, not which name happens to be present, decides what is shown and checked.
	expect(approvalReady(fill({ username: '', item_label: 'GitHub webhook secret' }))).toBe(false);
	expect(approvalReady(fill({ fill_kind: 'item', username: 'me@example.com', item_label: null }))).toBe(false);
});

it('shows a login as a login even when an item label is present', () => {
	const login = fill({ item_label: 'GitHub webhook secret' });
	expect(pendingLabel(login)).toBe('Review a request to sign in with a saved login');
});
