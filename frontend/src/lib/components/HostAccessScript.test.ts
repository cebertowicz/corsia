import { flushSync, mount, unmount } from 'svelte';
import { expect, it, vi } from 'vitest';
import HostAccessPendingRequestDrawer from './HostAccessPendingRequestDrawer.svelte';
import HostAccessPendingTrigger from './HostAccessPendingTrigger.svelte';
import { approvalReady, cadence, ruleTests } from '$lib/hostAccess/leaseFormat';
import type { HostAccessScript } from '$lib/api/hostAccess';

it('reads label alternatives with or, leaving other tests unchanged', () => {
	const trigger = { connector: 'github', event_type: 'issue.labeled', written_by: null, match: [] };
	for (const [values, expected] of [
		[['daily'], 'it has the label daily'],
		[['daily', 'urgent'], 'it has the label daily or urgent'],
		[['daily', 'urgent', 'later'], 'it has the label daily, urgent or later'],
	] as const) {
		expect(ruleTests({ ...trigger, match: [{ field: 'labels', op: 'in', value: [...values] }] })).toEqual([expected]);
	}
	for (const [values, expected] of [
		[['one'], 'repo is one'], [['one', 'two'], 'repo is one or two'],
		[['one', 'two', 'three'], 'repo is one, two or three'],
	] as const) {
		expect(ruleTests({ ...trigger, match: [{ field: 'repo', op: 'in', value: [...values] }] })).toEqual([expected]);
	}
	expect(ruleTests({ ...trigger, field_labels: { author_association: 'the author’s role in the repository' },
		value_labels: { author_association: { OWNER: 'the owner', MEMBER: 'a member of the organization that owns it' } },
		match: [{ field: 'author_association', op: 'in', value: ['OWNER', 'MEMBER'] }] }))
		.toEqual(['the author’s role in the repository is the owner or a member of the organization that owns it']);
});

it('shows the script, trigger, purpose and request with approve and reject', async () => {
	const lease: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const approve = vi.fn();
	const reject = vi.fn();
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(HostAccessPendingRequestDrawer, { target, props: {
		lease, stale: false, deciding: false, rejectDisabled: false,
		approveDisabled: !approvalReady(lease), onApprove: approve, onReject: reject, onRetry: vi.fn(), onClose: vi.fn(),
	} });
	flushSync();
	expect(target.textContent).toContain('task.py');
	expect(target.querySelector('.script-name')?.textContent).toBe(lease.script_name);
	expect(target.querySelector('.script-stale')).toBeNull();
	// The explainer says what every approved run gets, whichever GitHub sign-in agents use.
	expect(target.querySelector('.explainer')?.textContent).toBe('Each time it runs, it acts as the agent in the unnamed chat where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.');
	expect(target.querySelector('.explainer .sr-only')).toBeNull();
	expect(target.textContent).toContain('Request (as the agent quoted it)');
	expect(target.textContent).not.toContain('Needs approval');
	expect(target.textContent).toContain('When it runs');
	expect(target.textContent).toContain('Every 10 minutes');
	expect(target.textContent).toContain('Check the result');
	expect(target.textContent).toContain('Please check the result');
	expect(target.querySelector('.file-path')?.textContent).toBe(lease.script_path);
	expect(target.querySelectorAll('.file-path wbr')).toHaveLength(2);
	expect(target.textContent).not.toContain('\u200b');
	expect(target.textContent).toContain('Matches the request');
	const buttons = [...target.querySelectorAll('button')];
	buttons.find((button) => button.textContent?.trim() === 'Approve')?.click();
	buttons.find((button) => button.textContent?.trim() === 'Deny')?.click();
	expect(approve).toHaveBeenCalledOnce();
	expect(reject).toHaveBeenCalledOnce();
	await unmount(component);
	target.remove();
});

it('shows the empty triggers and cadence for a scheduled script with saved items', async () => {
	const lease: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', rules: [],
		saved_items: [{ label: 'Weather key', place: 'api.weather.example' }], trigger: { cadence_seconds: 600 },
		purpose: 'Check the result', user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(HostAccessPendingRequestDrawer, { target, props: {
		lease, stale: false, deciding: false, rejectDisabled: false, approveDisabled: false,
		onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
	} });
	flushSync();
	const sections = [...target.querySelectorAll('.decision-body section')];
	const section = (label: string) => sections.find((item) => item.querySelector('.section-label')?.textContent === label);
	expect(section('Triggers')?.querySelector('p')?.textContent).toBe('None. The chat that set it up can add one without asking you. Runs started by a trigger added later don’t get the saved items.');
	expect(section('When it runs')?.querySelector('p')?.textContent).toBe('Every 10 minutes');
	await unmount(component);
	target.remove();
});

it('names a stale script request as the lease names it', async () => {
	const lease: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(HostAccessPendingRequestDrawer, { target, props: {
		lease, stale: true, deciding: false, rejectDisabled: false, approveDisabled: true,
		onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
	} });
	flushSync();
	expect(target.querySelector('.script-stale')?.textContent).toBe('Couldn’t check');
	expect(target.textContent).not.toContain('Needs refresh');
	expect(target.textContent).toContain('Couldn’t check that this request is still current');
	expect(target.querySelector('.pill')).toBeNull();
	await unmount(component);
	target.remove();
});

it('says an incomplete script request cannot be approved, and names Deny', async () => {
	const base = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	} satisfies HostAccessScript;
	const cases = [
		// Its decision fields are whole: Deny still works.
		[{ ...base, purpose: '' }, false, 'This request is missing details CORSIA needs to check it, so you can’t approve it. Deny it and the agent can ask again.'],
		// Without them neither decision can be sent; the control disables Deny too.
		[{ ...base, decision_capability: '' }, true, 'This request is missing details CORSIA needs to check it, so you can’t approve or deny it. It stays here until the agent withdraws it or the agent is stopped.'],
	] as const;
	for (const [lease, rejectDisabled, line] of cases) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale: false, deciding: false, rejectDisabled, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		expect(target.querySelector('.blocked-line')?.textContent?.trim()).toBe(line);
		const buttons = [...target.querySelectorAll<HTMLButtonElement>('.decision-buttons button')];
		expect(buttons.map((button) => [button.textContent?.trim(), button.disabled])).toEqual([['Deny', rejectDisabled], ['Approve', true]]);
		await unmount(component);
		target.remove();
	}
});

it('hides the Purpose label when the purpose is empty, in every state of the script drawer', async () => {
	const base = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	} satisfies HostAccessScript;
	const labels = (target: HTMLElement) =>
		[...target.querySelectorAll('.decision-body .section-label')].map((label) => label.textContent?.trim());
	const cases = [
		// [request, stale, rejectDisabled, Purpose label shown]
		[base, false, false, true],
		[base, true, false, true],
		[{ ...base, purpose: '' }, false, false, false],
		[{ ...base, purpose: '   ' }, false, false, false],
		[{ ...base, purpose: '' }, true, false, false],
		[{ ...base, purpose: '', decision_capability: '' }, false, true, false],
	] as const;
	for (const [lease, stale, rejectDisabled, shown] of cases) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale, deciding: false, rejectDisabled, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		expect(labels(target)).toEqual(shown
			? ['File', 'When it runs', 'Triggers', 'Purpose', 'Request (as the agent quoted it)', 'Reviewer’s reason']
			: ['File', 'When it runs', 'Triggers', 'Request (as the agent quoted it)', 'Reviewer’s reason']);
		expect(target.querySelector('.decision-body .purpose') !== null).toBe(shown);
		await unmount(component);
		target.remove();
	}
});

it('lists named saved items after timing and hides the section when there are none', async () => {
	const base = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	} satisfies HostAccessScript;
	const withItems = { ...base, saved_items: [
		{ label: 'Weather key', place: 'api.weather.example' },
		{ label: 'Bank login', place: null },
	] };
	for (const [lease, lines] of [[base, []], [withItems, [
		'Weather key, sent only to api.weather.example', 'Bank login: the script gets its value and can send it to any site',
	]]] as const) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale: false, deciding: false, rejectDisabled: false, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		const sections = [...target.querySelectorAll('.decision-body section')];
		const labels = sections.map((section) => section.querySelector('.section-label')?.textContent?.trim());
		const index = labels.indexOf('Saved items it uses');
		if (lines.length) {
			expect(labels[index - 1]).toBe('When it runs');
			expect([...sections[index].querySelectorAll('p')].map((p) => p.textContent?.trim())).toEqual(lines);
		} else expect(index).toBe(-1);
		await unmount(component);
		target.remove();
	}
});

it('shows timing when a schedule or rules exist and adds the event suffix', async () => {
	const base: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision', script_name: 'task.py', script_path: '/workspace/task.py',
		rules_hash: 'rules-1', saved_items: [], trigger: { cadence_seconds: null }, purpose: 'Check',
		user_request: 'Check', reviewer_reason: 'Fine', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const rule = { connector: 'github', event_type: 'pr.opened', written_by: null, match: [] };
	for (const [seconds, rules, expected] of [
		[86400, [rule], 'Every day, and when a matching event arrives'],
		[7200, [rule], 'Every 2 hours, and when a matching event arrives'],
		[86400, [], 'Every day'], [null, [rule], 'When a matching event arrives'], [null, [], null],
	] as const) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const lease = { ...base, trigger: { cadence_seconds: seconds }, rules: [...rules] };
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale: false, deciding: false, rejectDisabled: false, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		const section = [...target.querySelectorAll('.decision-body section')].find((s) => s.querySelector('.section-label')?.textContent?.trim() === 'When it runs');
		expect(section?.querySelector('p')?.textContent?.trim() ?? null).toBe(expected);
		await unmount(component);
		target.remove();
	}
});

it('hides timing with no cadence or rules while showing the empty Triggers line', async () => {
	const base: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision', script_name: 'task.py', script_path: '/workspace/task.py',
		rules_hash: 'rules-1', saved_items: [], trigger: { cadence_seconds: null }, rules: [], purpose: 'Check',
		user_request: 'Check', reviewer_reason: 'Fine', created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	for (const seconds of [null, 600]) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease: { ...base, trigger: { cadence_seconds: seconds } }, stale: false, deciding: false, rejectDisabled: false, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		const sections = [...target.querySelectorAll('.decision-body section')];
		const section = (name: string) => sections.find(s => s.querySelector('.section-label')?.textContent?.trim() === name);
		expect(Boolean(section('When it runs'))).toBe(seconds != null);
		expect(section('Triggers')?.textContent).toContain(seconds == null
			? 'None, so it doesn’t run until one is added.'
			: 'None. The chat that set it up');
		await unmount(component);
		target.remove();
	}
});

it('lists the rules that can start a script after its saved items; with none, says what a later rule gets, and only rules start it', async () => {
	const base = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'decision',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1',
		saved_items: [{ label: 'Weather key', place: 'api.weather.example' }],
		trigger: { cadence_seconds: null }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	} satisfies HostAccessScript;
	const withRules = { ...base, rules: [
		{ connector: 'github', event_type: 'pr.opened', written_by: 'Release checks',
			match: [{ field: 'repository', op: 'eq', value: 'example/widgets' }, { field: 'label', op: 'in', value: ['a', 'b'] }] },
		{ connector: 'qa', event_type: 'route', written_by: null, match: [{ field: 'code', op: 'present', value: null }] },
		{ connector: 'gmail', event_type: 'message.received', written_by: null, match: [] },
	] };
	const noRules: HostAccessScript = { ...base, rules: [] };
	const noRulesNoItems: HostAccessScript = { ...base, rules: [], saved_items: [] };
	const timed: HostAccessScript = { ...base, rules: [], trigger: { cadence_seconds: 600 } };
	const later = 'None, so it doesn’t run until one is added. The chat that set it up can add one without asking you';
	const scheduledLater = 'None. The chat that set it up can add one without asking you';
	// Names the source declares read as it declares them; a name it doesn't declare shows as stored.
	const readable: HostAccessScript = { ...base, script_chat: 'Release checks', rules: [
		{ ...withRules.rules[0], connector: 'github', source_label: 'GitHub', event_label: 'a pull request is opened',
			field_labels: { repository: 'the repository' } },
		{ ...withRules.rules[1], source_label: null, event_label: null, field_labels: {} },
		{ connector: 'gmail', event_type: 'email.received', written_by: null, source_label: 'Gmail', event_label: 'an email arrives',
			field_labels: { from_domain: 'the sender’s domain' }, match: [{ field: 'from_domain', op: 'eq', value: 'weather.example' }] },
		// A true/false field the source gives phrases reads as the phrase for the value tested; one it doesn't stays a test.
		...([['eq', false], ['eq', true], ['not_eq', true], ['not_eq', false]] as const).map(([op, value]) => ({
			connector: 'github', event_type: 'pr.opened', written_by: null, source_label: 'GitHub', event_label: 'a pull request is opened',
			field_labels: { draft: 'draft' }, field_phrases: { draft: ['it’s a draft', 'it isn’t a draft'] as [string, string] },
			match: [{ field: 'draft', op, value }] })),
		{ connector: 'github', event_type: 'issue.labeled', written_by: 'Forecast questions', source_label: 'GitHub', event_label: 'an issue gets a label',
			field_labels: { labels: 'any of its labels' }, match: [{ field: 'labels', op: 'in', value: ['daily', 'urgent'] },
				{ field: 'locked', op: 'eq', value: false }] },
		// An event and a field the source doesn't declare: never the raw ids, never a lowercase source it names.
		{ connector: 'github', event_type: 'deployment.created', written_by: '', source_label: 'GitHub', event_label: null,
			field_labels: { repository: 'the repository' }, match: [{ field: 'repository', op: 'eq', value: 'example/widgets' },
				{ field: 'base_sha', op: 'eq', value: '4f2a9c1' }] },
		{ connector: 'microsoft', event_type: 'calendar.moved', written_by: '   ', source_label: 'Outlook', event_label: null,
			field_labels: {}, match: [] },
		// A value the source names reads as it names it; one it doesn't stays as stored.
		{ connector: 'github', event_type: 'issue_comment.created', written_by: null, source_label: 'GitHub',
			event_label: 'a comment is posted on an issue or pull request', field_labels: { author_association: 'the author’s role in the repository' },
			value_labels: { author_association: { OWNER: 'owner' } },
			match: [{ field: 'author_association', op: 'in', value: ['OWNER', 'SOMETHING_NEW'] }] },
		{ connector: 'measurement', event_type: 'measurement.movement_digest', written_by: null, source_label: 'Measurement',
			event_label: 'a measure moves outside its normal range', field_labels: { scope: 'the scope it measures' },
			value_labels: { scope: { p1: 'the project “Weather”' } }, match: [{ field: 'scope', op: 'not_eq', value: 'p1' }] },
		{ connector: 'measurement', event_type: 'measurement.movement_digest', written_by: null, source_label: 'Measurement',
			event_label: 'a measure moves outside its normal range', field_labels: { scope: 'the scope it measures' },
			value_labels: { scope: { workspace: 'the workspace' } }, match: [{ field: 'scope', op: 'eq', value: 'workspace' }] },
	] };
	for (const [lease, lines] of [[base, [`${later}. Runs started by a trigger added later don’t get the saved items.`]],
		[noRules, [`${later}. Runs started by a trigger added later don’t get the saved items.`]], [noRulesNoItems, [`${later}.`]], [timed, [`${scheduledLater}. Runs started by a trigger added later don’t get the saved items.`]], [withRules, [
		'A github event, when repository is example/widgets and label is a or b, set up in the chat “Release checks”',
		'A qa event, when code has any value',
		'A gmail event',
	]], [readable, [
		'GitHub: a pull request is opened, when repository is example/widgets and label is a or b, set up in the chat “Release checks”',
		'A qa event, when code has any value',
		'Gmail: an email arrives, when sender’s domain is weather.example',
		'GitHub: a pull request is opened, when it isn’t a draft',
		'GitHub: a pull request is opened, when it’s a draft',
		'GitHub: a pull request is opened, when it isn’t a draft',
		'GitHub: a pull request is opened, when it’s a draft',
		'GitHub: an issue gets a label, when it has the label daily or urgent and locked is false',
		'A GitHub event, when repository is example/widgets and base sha is 4f2a9c1',
		'An Outlook event',
		'GitHub: a comment is posted on an issue or pull request, when author’s role in the repository is owner or SOMETHING_NEW',
		'Measurement: a measure moves outside its normal range, when what it measures isn’t the project “Weather”',
	]]] as const) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale: false, deciding: false, rejectDisabled: false, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		const sections = [...target.querySelectorAll('.decision-body section')];
		const labels = sections.map((section) => section.querySelector('.section-label')?.textContent?.trim());
		for (const section of sections) {
			const label = section.querySelector('.section-label');
			expect(label?.id).toBeTruthy();
			expect(section.getAttribute('aria-labelledby')).toBe(label?.id);
			expect(label?.textContent?.trim()).toBeTruthy();
		}
		const index = labels.indexOf('Triggers');
		{
			const rules = (lease as HostAccessScript).rules ?? [];
			const hasTiming = lease.trigger?.cadence_seconds != null || rules.length > 0;
			expect(labels[index - 1]).toBe(lease.saved_items?.length ? 'Saved items it uses' : hasTiming ? 'When it runs' : 'File');
			expect(labels.includes('When it runs')).toBe(hasTiming);
			expect(sections[index].querySelectorAll('ul.rules li').length).toBe(rules.length);
			if (!rules.length) expect(sections[index].querySelector('p')?.textContent?.trim()).toBe(lines[0]);
			else {
				const groups = [...sections[index].querySelectorAll('.trigger-group')];
				expect(groups.length).toBe(new Set(rules.map((rule) => rule.connector)).size);
				for (const group of groups) {
					const source = group.querySelector('strong');
					expect(source?.textContent).toBeTruthy();
					expect(group.getAttribute('role')).toBe('group');
					expect(group.getAttribute('aria-labelledby')).toBe(source?.id);
				}
				expect(sections[index].querySelectorAll('.trigger-test').length).toBe(rules.reduce((n, rule) => n + rule.match.length, 0));
				for (const row of sections[index].querySelectorAll('ul.rules li')) {
					const tests = [...row.querySelectorAll('.trigger-test')];
					if (tests.length) expect(row.querySelector('span')?.textContent).toMatch(/,$/);
					tests.forEach((test, i) => {
						expect(test.textContent).toMatch(i === 0 ? /^when / : /^and /);
						expect(test.textContent).not.toContain('\u200b');
						expect(test.textContent).not.toMatch(/\bthe\s+the\b/i);
					});
				}
				if (lease === readable) {
					const github = groups.find((group) => group.querySelector('strong')?.textContent === 'GitHub');
					expect(github?.querySelectorAll('ul.rules').length).toBe(3);
					const caption = github!.querySelector('.named-chat')!;
					expect(caption.getAttribute('title')).toBe('Release checks');
					expect(target.querySelector('.explainer .sr-only')?.textContent).toBe(`Each time it runs, it acts as the agent in the chat “${caption.getAttribute('title')}”, where it was set up, with the same actions as that agent. When it uses GitHub, it signs in with the agents’ account, or with yours if they don’t have one.`);
					expect(target.querySelector('.explainer > span:not(.sr-only)')?.getAttribute('aria-hidden')).toBe('true');
					expect(target.querySelector('.explainer-chat')?.getAttribute('title')).toBe('Release checks');
					expect(caption.querySelector('.sr-only')?.textContent).toBe('Set up in the chat “Release checks”');
					for (const span of caption.querySelectorAll(':scope > span:not(.sr-only)')) {
						expect(span.getAttribute('aria-hidden')).toBe('true');
					}
					expect(github!.querySelectorAll('.trigger-caption')[1].textContent).toBe('Set up in an unnamed chat');
					expect(github!.querySelectorAll('.named-chat .sr-only')[1].textContent).toBe('Set up in the chat “Forecast questions”');
					const writers = [...github!.querySelectorAll('.trigger-writer')];
					expect(writers.map((writer) => [...writer.children].map((child) => child.tagName))).toEqual([
						['P', 'UL'], ['P', 'UL'], ['P', 'UL'],
					]);
					expect(writers[0].querySelector('li')?.textContent).toContain('a pull request is opened');
					expect(writers[0].querySelector('.trigger-test')?.textContent).toContain('when the repository is example/widgets');
					expect(writers[1].querySelector('li')?.textContent).toContain('a pull request is opened');
					expect(writers[2].querySelector('li')?.textContent).toContain('an issue gets a label');
					expect(groups.find((group) => group.querySelector('strong')?.textContent === 'Outlook')
						?.querySelector('.trigger-caption')?.textContent).toBe('Set up in an unnamed chat');
					const content = sections[index].textContent ?? '';
					expect(content).not.toContain('\u200b');
					expect(content).toContain('when the scope it measures is the workspace');
					expect(content).toContain('route');
					expect(content).toContain('code has any value');
					expect(content).toContain('deployment created');
					expect(content).toContain('calendar moved');
					expect(content).not.toContain('A qa event');
				}
			}
		}
		await unmount(component);
		target.remove();
	}
});

it('puts Deny beside Approve as the other drawers do: a secondary button, no red, no spacer between', async () => {
	const lease: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	for (const rejectDisabled of [false, true]) {
		const target = document.createElement('div');
		document.body.appendChild(target);
		const component = mount(HostAccessPendingRequestDrawer, { target, props: {
			lease, stale: false, deciding: false, rejectDisabled, approveDisabled: false,
			onApprove: vi.fn(), onReject: vi.fn(), onRetry: vi.fn(), onClose: vi.fn(),
		} });
		flushSync();
		const row = [...target.querySelector('.decision-buttons')!.children];
		expect(row.map((child) => child.classList.contains('decision-spacer') ? 'spacer' : child.textContent?.trim()))
			.toEqual(['spacer', 'Deny', 'Approve']);
		expect(row[1].classList.contains('secondary')).toBe(true);
		expect(row[1].classList.contains('danger')).toBe(false);
		expect((row[1] as HTMLButtonElement).disabled).toBe(rejectDisabled);
		await unmount(component);
		target.remove();
	}
});

it('says when a script runs in plain words', () => {
	expect(cadence(null)).toBe('When a matching event arrives');
	expect(cadence(1)).toBe('Every second');
	expect(cadence(600)).toBe('Every 10 minutes');
});

it('shows a script chip status as text, not a pill', async () => {
	const request: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const onclick = vi.fn();
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(HostAccessPendingTrigger, { target, props: { request, stale: false, open: false, onclick } });
	flushSync();
	const button = target.querySelector('button')!;
	expect(button.getAttribute('aria-label')).toBe('Script approval');
	expect(button.textContent).toContain('Script approval');
	expect(button.textContent).toContain('task.py');
	expect(button.textContent).toContain('Needs approval');
	expect(target.querySelector('.pill')).toBeNull();
	button.click();
	expect(onclick).toHaveBeenCalledOnce();
	await unmount(component);
	target.remove();
});

it('keeps a submitted script decision visible on the closed chip', async () => {
	const request: HostAccessScript = {
		id: 'script', kind: 'script', state: 'awaiting_user', thread_id: 'owner', root_thread_id: 'owner', script_chat: null,
		application_hash: 'a'.repeat(64), decision_capability: 'capability',
		script_name: 'task.py', script_path: '/workspace/task.py', rules_hash: 'rules-1', saved_items: [],
		trigger: { cadence_seconds: 600 }, purpose: 'Check the result',
		user_request: 'Please check the result', reviewer_reason: 'Matches the request',
		created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
	};
	const target = document.createElement('div');
	document.body.appendChild(target);
	const component = mount(HostAccessPendingTrigger, { target, props: {
		request, stale: false, deciding: true, open: false, onclick: vi.fn(),
	} });
	flushSync();
	const button = target.querySelector('button')!;
	expect(button.textContent).toContain('Saving…');
	expect(button.textContent).not.toContain('Needs approval');
	expect(button.getAttribute('aria-busy')).toBe('true');
	await unmount(component);
	target.remove();
});
