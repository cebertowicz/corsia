import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import HostAccessPendingRequestDrawer from './HostAccessPendingRequestDrawer.svelte';
import { approvalReady, duration } from '$lib/hostAccess/leaseFormat';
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

function show(lease: HostAccessLease, stale = false) {
	component = mount(HostAccessPendingRequestDrawer, { target: host, props: {
		// As the control passes them: a stale read blocks Approve, never Reject.
		lease, stale, deciding: false, rejectDisabled: false,
		approveDisabled: stale || !approvalReady(lease),
		onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
	} });
	flushSync();
}

function button(name: string) {
	return Array.from(host.querySelectorAll('button'))
		.find((element) => element.textContent?.trim() === name);
}

it('shows the external warning and exact launch before Plan on a projectless request', () => {
	const lease = externalLease();
	expect(approvalReady(lease)).toBe(true);
	show(lease);
	const section = host.querySelector('.policy-exceptions')!;
	expect(host.querySelector('.purpose')!.nextElementSibling).toBe(section);
	expect(section.nextElementSibling).toBe(host.querySelector('.explainer'));
	expect(section.nextElementSibling!.nextElementSibling).toBe(host.querySelector('.plan'));
	expect(host.querySelector('.external-warning')!.textContent).toBe('This agent runs outside CORSIA’s controls, so CORSIA may not see what it does or what it costs. You approve this yourself, even when Auto-approve is on.');
	const external = lease.requested_policy_exceptions[0];
	if (external.policy !== 'external_agent') throw new Error('Invalid fixture');
	expect(Array.from(section.querySelectorAll('code'), (node) => node.textContent))
		.toEqual([external.command, external.working_directory]);
	expect(button('Approve')?.disabled).toBe(false);
});

it('says what host access is before the request details', () => {
	const lease = externalLease();
	lease.requested_policy_exceptions = [];
	show(lease);
	const explainer = host.querySelector('.decision-body > .explainer')!;
	expect(explainer.textContent).toBe("This agent is asking for temporary access to parts of this computer it can’t normally reach. It cannot use that access unless you approve, and you can revoke it at any time.");
	expect(explainer.nextElementSibling).toBe(host.querySelector('.purpose'));
});

it('shows a long requesting-thread title in full at the top of the body', () => {
	const lease = externalLease();
	lease.root_thread_title = 'External-agent lease mobile-chromium-desktop-1791378425112';
	show(lease);

	const heading = host.querySelector('.decision-body > .lease-heading .lease-owner')!;
	expect(heading.textContent).toBe(lease.root_thread_title);
	expect(host.querySelector('.decision-head')).toBeNull();
});

it('escapes launch text instead of rendering HTML', () => {
	const lease = externalLease();
	const external = lease.requested_policy_exceptions[0];
	if (external.policy !== 'external_agent') throw new Error('Invalid fixture');
	external.command = "claude -p '<img src=x onerror=alert(1)>'";
	show(lease);
	expect(host.querySelector('code')?.textContent).toBe(external.command);
	expect(host.querySelector('.policy-exceptions img')).toBeNull();
});

it('retains repository-only placement and supports mixed entries without inventing a repo', () => {
	const lease = externalLease();
	lease.requesting_project_id = 'project-disposable';
	lease.repo_policy_snapshot = [{ repo_name: 'sample', repo_path: '/tmp/sample',
		pinned_branch: 'dev', protect_base_checkout: true }];
	const repository = { repo_name: 'sample', policy: 'branch_pinning' as const, reason: 'Use a task branch.' };
	lease.requested_policy_exceptions.push(repository);
	expect(approvalReady(lease)).toBe(true);
	show(lease);
	expect(host.querySelector('.policy-exceptions')!.textContent).toContain('sample: Branch pinning');
	expect(host.querySelectorAll('.external-warning')).toHaveLength(1);
});

it('keeps repository-only exceptions after repository context with no external warning', () => {
	const lease = externalLease();
	lease.requesting_project_id = 'project-disposable';
	lease.repo_policy_snapshot = [{ repo_name: 'sample', repo_path: '/tmp/sample',
		pinned_branch: 'dev', protect_base_checkout: true }];
	lease.requested_policy_exceptions = [{ repo_name: 'sample', policy: 'branch_pinning', reason: 'Use a task branch.' }];
	show(lease);
	expect(host.querySelector('.repo-policy-context')!.nextElementSibling)
		.toBe(host.querySelector('.policy-exceptions'));
	expect(host.querySelector('.external-warning')).toBeNull();
});

it('blocks an incomplete launch and shows plain missing-command copy outside code', () => {
	const lease = externalLease();
	const external = lease.requested_policy_exceptions[0];
	if (external.policy !== 'external_agent') throw new Error('Invalid fixture');
	external.command = '';
	expect(approvalReady(lease)).toBe(false);
	show(lease);
	// Approve stays in its place, disabled; Reject keeps its place beside it.
	expect(button('Approve')?.disabled).toBe(true);
	expect(button('Reject')?.disabled).toBe(false);
	const missing = host.querySelector('.launch-missing')!;
	expect(missing.textContent).toBe('Command missing');
	expect(missing.closest('code')).toBeNull();
	expect(host.querySelector('.blocked-line')?.textContent)
		.toBe('This request is missing details CORSIA needs to check it, so you can’t approve it. Reject it and the agent can ask again.');
	expect(button('Retry')).toBeUndefined();
});

it('names a missing working folder and prevents approval', () => {
	const lease = externalLease();
	const external = lease.requested_policy_exceptions[0];
	if (external.policy !== 'external_agent') throw new Error('Invalid fixture');
	external.working_directory = '';
	expect(approvalReady(lease)).toBe(false);
	show(lease);
	expect(host.querySelector('.launch-missing')?.textContent).toBe('Working folder missing');
	expect(button('Approve')?.disabled).toBe(true);
});

it('rejects malformed directory, duplicate launch, extra repo field and excessive duration', () => {
	const invalidDirectory = externalLease();
	const external = invalidDirectory.requested_policy_exceptions[0];
	if (external.policy !== 'external_agent') throw new Error('Invalid fixture');
	external.working_directory = 'relative';
	expect(approvalReady(invalidDirectory)).toBe(false);
	const duplicate = externalLease();
	duplicate.requested_policy_exceptions.push({ ...duplicate.requested_policy_exceptions[0] });
	expect(approvalReady(duplicate)).toBe(false);
	const extra = externalLease();
	Object.assign(extra.requested_policy_exceptions[0], { repo_name: 'invented' });
	expect(approvalReady(extra)).toBe(false);
	const excessive = externalLease();
	excessive.requested_duration_seconds = 1_801;
	expect(approvalReady(excessive)).toBe(false);
	expect(duration(1_800)).toBe('30 minutes');
	expect(duration(1_801)).toBe('Invalid duration');
});

it('preserves the stale Approve guard for an otherwise complete external request', () => {
	show(externalLease(), true);
	expect(button('Approve')?.disabled).toBe(true);
	expect(button('Reject')?.disabled).toBe(false);
	const blocked = host.querySelector('.blocked-line')!;
	expect(blocked.querySelector('span')!.textContent)
		.toBe('Couldn’t check that this request is still current, so you can’t approve it.');
	expect(blocked.querySelector('button')!.textContent?.trim()).toBe('Retry');
	expect(blocked.querySelector('button')!.classList.contains('ghost')).toBe(true);
	expect(host.textContent).not.toContain('Approval is blocked');
	// Pinned in the footer, above the decision, so a disabled Approve always shows why.
	expect(blocked.parentElement!.classList.contains('decision-actions')).toBe(true);
	expect(blocked.nextElementSibling!.classList.contains('decision-buttons')).toBe(true);
	expect(host.querySelector('.lease-heading .lease-stale')!.textContent).toBe('Couldn’t check');
});

it('names the agent, with no state line, and the asked duration in the body', () => {
	show(externalLease());
	expect(host.querySelector('.lease-heading .lease-owner')).not.toBeNull();
	expect(host.querySelector('.lease-stale')).toBeNull();
	expect(host.textContent).not.toContain('Needs approval');
	const durationSection = host.querySelector('.risk-grid section')!;
	expect(durationSection.querySelector('.label')!.textContent).toBe('Duration');
	expect(durationSection.querySelector('p')!.textContent).toBe(duration(externalLease().requested_duration_seconds));
	expect(host.querySelector('.decision-body .blocked-line')).toBeNull();
	// Command and Working folder are section labels; only the exceptions heading is amber.
	const labels = [...host.querySelectorAll('.policy-exceptions .launch-label')];
	expect(labels.map((label) => label.textContent)).toEqual(['Command', 'Working folder']);
	expect(labels.every((label) => label.classList.contains('label'))).toBe(true);
	expect(host.querySelectorAll('.policy-exceptions .exceptions-label')).toHaveLength(1);
});
