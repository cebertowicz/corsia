import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const { fetchSkills } = vi.hoisted(() => ({ fetchSkills: vi.fn() }));
vi.mock('$lib/api/skills', () => ({ fetchSkills, createSkill: vi.fn() }));

import SkillScopePanel from './SkillScopePanel.svelte';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
/** Each load waits here until the test answers it, in whatever order it likes. */
let loads: { threadId: string; answer: (names: string[]) => void; fail: (message: string) => void }[];

const skill = (name: string) => ({
	name, description: '', scope: 'thread', scope_id: 't', path: `/x/skills/${name}/SKILL.md`,
	body_path: '', metadata: {}, status: 'included', errors: [],
});

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	loads = [];
	fetchSkills.mockReset().mockImplementation(({ threadId }: { threadId: string }) =>
		new Promise((resolve, reject) => {
			loads.push({
				threadId,
				answer: (names) => resolve({ skills: names.map(skill) }),
				fail: (message) => reject(new Error(message)),
			});
		}));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
});

function open(threadId: string) {
	const props = $state({ scope: 'thread' as const, scopeLabel: 'this chat', inheritanceHint: '', threadId: threadId as string | null });
	component = mount(SkillScopePanel, { target: host, props });
	flushSync();
	return props;
}

async function settle() {
	await tick();
	await new Promise((resolve) => setTimeout(resolve));
	flushSync();
}

const names = () => [...host.querySelectorAll('[data-settings-row]')].map((row) => row.getAttribute('data-settings-row'));
const alert = () => host.querySelector('[role="alert"]')?.textContent ?? null;
const isLoading = () => host.textContent?.includes('Loading skills...');

describe('SkillScopePanel shows only the skills of the chat it is open on', () => {
	it('drops the first chat’s skills at once, and a failed load leaves none of them', async () => {
		const props = open('first');
		loads[0].answer(['first-skill']);
		await settle();
		expect(names()).toEqual(['first-skill']);

		props.threadId = 'second';
		flushSync();
		expect(names()).toEqual([]);
		expect(isLoading()).toBe(true);

		loads[1].fail('No answer');
		await settle();
		expect(loads.map((load) => load.threadId)).toEqual(['first', 'second']);
		expect(names()).toEqual([]);
		expect(alert()).toBe('No answer');
		expect(isLoading()).toBe(false);
	});

	it.each([
		['a list', () => loads[0].answer(['first-skill'])],
		['an error', () => loads[0].fail('Too late')],
	])('ignores the first chat’s load when it ends with %s, before or after the second’s', async (_what, endFirst) => {
		const props = open('first');
		props.threadId = 'second';
		flushSync();

		endFirst();
		await settle();
		expect(isLoading()).toBe(true); // the second chat's load is still running
		expect(alert()).toBeNull();

		loads[1].answer(['second-skill']);
		await settle();
		expect(names()).toEqual(['second-skill']);
		expect(alert()).toBeNull();

		unmount(component!);
		loads = [];
		open('first').threadId = 'second';
		flushSync();
		loads[1].answer(['second-skill']);
		await settle();
		endFirst();
		await settle();
		expect(names()).toEqual(['second-skill']);
		expect(alert()).toBeNull();
	});

	it('stops loading, with no error, when the panel is left with no chat', async () => {
		const props = open('first');
		props.threadId = null;
		flushSync();
		expect(isLoading()).toBe(false);

		loads[0].fail('Too late');
		await settle();
		expect(alert()).toBeNull();
		expect(names()).toEqual([]);
	});

	it('drops the first chat’s error when the panel is left with no chat', async () => {
		const props = open('first');
		loads[0].fail('No answer');
		await settle();
		expect(alert()).toBe('No answer');

		props.threadId = null;
		flushSync();
		expect(alert()).toBeNull();
	});

	it('keeps the rows when a Refresh of the same chat fails', async () => {
		open('first');
		loads[0].answer(['first-skill']);
		await settle();

		[...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Refresh')!.click();
		loads[1].fail('No answer');
		await settle();
		expect(names()).toEqual(['first-skill']);
		expect(alert()).toBe('No answer');
	});
});
