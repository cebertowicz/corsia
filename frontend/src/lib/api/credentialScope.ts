import { apiFetch } from '$lib/api/request';
import { placeLine } from '$lib/placeLine';

export type CredentialKind = 'login' | 'item';
export interface CredentialSelection {
	everyone: boolean;
	projects: string[];
	outside: boolean;
	agents: string[];
}
export interface CredentialChoice {
	selection: CredentialSelection | null;
	/** Opaque revision; send back exactly as received. */
	revision: number;
}

export function scopeSummary(choice: CredentialChoice | undefined, names: ScopeNames, loading = false): string {
	if (loading) return 'Loading…';
	if (!choice) return 'Unavailable';
	if (!choice.selection) return 'Not chosen';
	const projectNames = choice.selection.projects.map((id) => names.project_names[id]);
	const agentNames = choice.selection.agents.map((id) => names.agent_names[id]);
	const sorted = (values: (string | undefined)[]) => values.filter((name): name is string => Boolean(name)).sort((a, b) => a.localeCompare(b));
	const known = [...sorted(projectNames), ...(choice.selection.outside ? ['Outside projects'] : []), ...sorted(agentNames)];
	const unknown = [...projectNames, ...agentNames].filter((name) => !name).length;
	return placeLine({ all: choice.selection.everyone, names: known, unknown, empty: 'No one' });
}

export interface ScopeProject { id: string; name: string; status: string }
export interface ScopeAgent { id: string; title: string; project_id: string | null; project_status: string | null; active: number }
export interface ScopeOptions { projects: ScopeProject[]; agents: ScopeAgent[]; hidden_matched_agents: Pick<ScopeAgent, 'id' | 'project_id'>[] }
export interface ScopeNames { project_names: Record<string, string>; agent_names: Record<string, string> }
export interface AppKeyReach { id: string; name: string; state: string; revision: number; reach: { mode: 'all' | 'selected'; project_ids: string[]; outside_projects: boolean } }
export interface CredentialChoices extends ScopeNames { logins: Record<string, CredentialChoice>; items: Record<string, CredentialChoice>; app_keys: Record<string, AppKeyReach>; app_projects: ScopeProject[] }

export function appReachSummary(app: AppKeyReach, names: ScopeNames): string {
	const projects = app.reach.project_ids.map((id) => names.project_names[id]);
	const known = projects.filter((name): name is string => Boolean(name)).sort((a, b) => a.localeCompare(b));
	const unknown = projects.length - known.length;
	if (app.reach.outside_projects) known.push('Outside projects');
	return placeLine({ all: app.reach.mode === 'all', names: known, unknown, empty: 'No one' });
}

export async function loadCredentialChoices(): Promise<CredentialChoices> {
	const response = await apiFetch('/api/credential-scope/choices');
	if (!response.ok) throw new Error('Couldn’t load who can use these. Try again.');
	const body = await response.json() as Partial<CredentialChoices>;
	if (!body.logins || !body.items || !body.app_keys || !body.app_projects || !body.project_names || !body.agent_names) throw new Error('Couldn’t load who can use these. Try again.');
	return body as CredentialChoices;
}

export async function loadScopeOptions(kind: CredentialKind, id: string): Promise<ScopeOptions> {
	const response = await apiFetch(`${path(kind, id)}/options`);
	if (!response.ok) throw new Error('Couldn’t load agents and projects. Try again.');
	return await response.json() as ScopeOptions;
}

function path(kind: CredentialKind, id: string): string {
	return `/api/credential-scope/${kind}/${encodeURIComponent(id)}`;
}

export async function loadCredentialChoice(kind: CredentialKind, id: string): Promise<CredentialChoice> {
	const response = await apiFetch(path(kind, id));
	if (!response.ok) throw new Error('Couldn’t load who can use this. Try again.');
	return await response.json() as CredentialChoice;
}

export class CredentialChoiceConflict extends Error {}

export async function saveCredentialChoice(kind: CredentialKind, id: string, choice: CredentialChoice & { signs_out: boolean }): Promise<CredentialChoice> {
	const response = await apiFetch(path(kind, id), {
		method: 'PUT',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(choice),
	});
	if (response.status === 409) throw new CredentialChoiceConflict('The choice or the agents it covers changed. Close and open it again to review the latest choice.');
	if (!response.ok) throw new Error('Couldn’t save this choice. Try again.');
	return await response.json() as CredentialChoice;
}
