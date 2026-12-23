import { describe, expect, it } from 'vitest';
import { openDecisionTab } from './artifactAuxiliaryTabs';
import { applyLoadSignal, emptyWorkspace, getActiveTab, openTab, restoreWorkspace, type ThreadArtifactWorkspace } from './artifactTabs';

let counter = 0;
const nextId = () => `decision-${++counter}`;

function withDocument(): ThreadArtifactWorkspace {
	return openTab(emptyWorkspace(), { path: '/a.md', title: 'a' });
}

describe('a decision opened from its own lane', () => {
	it('opens one tab per decision, dedupes by the queue row, and keeps document tabs', () => {
		let ws = withDocument();
		const documentId = ws.tabs[0].instanceId;
		ws = openDecisionTab(ws, { externalId: 'decision-1', title: 'Which venue?' }, nextId);
		const firstId = ws.activeTabId;

		expect(ws.tabs).toHaveLength(2);
		expect(getActiveTab(ws)).toMatchObject({
			kind: 'decision',
			externalId: 'decision-1',
			title: 'Which venue?',
			path: 'decision:decision-1',
			threadId: null,
			status: 'ready',
		});
		expect(ws.activeSurface).toBe('artifact');
		expect(ws.visible).toBe(true);

		// Pressing the same row again focuses the tab already open rather than adding a second.
		ws = openDecisionTab(ws, { externalId: 'decision-1', title: 'Which venue for the spring meetup?' }, nextId);
		expect(ws.tabs).toHaveLength(2);
		expect(ws.activeTabId).toBe(firstId);
		expect(getActiveTab(ws)?.title).toBe('Which venue for the spring meetup?');
		expect(ws.tabs.some((tab) => tab.instanceId === documentId)).toBe(true);
	});

	it('keeps two different decisions in two tabs', () => {
		let ws = openDecisionTab(emptyWorkspace(), { externalId: 'decision-1', title: 'First' }, nextId);
		ws = openDecisionTab(ws, { externalId: 'decision-2', title: 'Second' }, nextId);
		expect(ws.tabs.map((tab) => tab.externalId)).toEqual(['decision-1', 'decision-2']);
		expect(getActiveTab(ws)?.externalId).toBe('decision-2');
	});

	it('never comes back across a reload: a decision reads a queue row that only exists while it waits', () => {
		const ws = openDecisionTab(withDocument(), { externalId: 'decision-1', title: 'Which venue?' }, nextId);
		const restored = restoreWorkspace(JSON.parse(JSON.stringify(ws)));
		expect(restored?.tabs.map((tab) => tab.kind)).toEqual(['document']);
	});

	it('does not apply document load signals to a decision tab', () => {
		const ws = openDecisionTab(emptyWorkspace(), { externalId: 'decision-1', title: 'Which venue?' }, nextId);
		expect(applyLoadSignal(ws, { instanceId: ws.activeTabId!, status: 'unavailable' })).toBeNull();
		expect(getActiveTab(ws)?.status).toBe('ready');
	});
});