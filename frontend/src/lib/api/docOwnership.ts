import { apiFetch } from '$lib/api/request';

export interface DocOwnership {
	owner: { kind: 'agent' | 'person' | 'none'; id: string | null; name: string | null; /** The word every person-facing surface shows for this owner. */ label: string; recorded_viewer?: boolean };
	supervisor: { id: string; name: string; source: string; status: string } | null;
	can_act: boolean;
	multi_person: boolean;
	multi_person_refusal: string | null;
	/** Where the picker's agents come from; null when the server couldn't resolve the document's scope. */
	scope: 'project' | 'workspace' | null;
	choices: { id: string; name: string; status: string; responsibility: string }[];
	/** The ids among `choices` the Owner picker offers beside the person; null or absent when it offers them all. */
	owner_choices?: string[] | null;
}

/** Carries the server's refusal sentence, when it sent one, so the control can show why, and the document's ownership as the server now sees it, when it sent that, so the picker offers what may be picked now. */
export class OwnershipChangeError extends Error {
	constructor(readonly status: number, readonly detail: string | null, readonly ownership: DocOwnership | null = null) { super(detail ?? 'Ownership change failed'); }
}

/** Sends only the field being changed; the server keeps the other as it is. */
export async function changeOwnership(artifactId: string, change: { owner: string } | { supervisor: string }): Promise<DocOwnership> {
	const body = 'owner' in change ? { owner: change.owner } : { supervisor_thread_id: change.supervisor };
	const response = await apiFetch(`/api/artifacts/${encodeURIComponent(artifactId)}/ownership`, {
		method: 'PUT',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify(body),
	});
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		const detail = typeof body?.detail === 'string' ? body.detail : null;
		throw new OwnershipChangeError(response.status, detail, body?.ownership && typeof body.ownership === 'object' ? body.ownership : null);
	}
	return (await response.json()).ownership;
}

/** The document's ownership as the server sees it now, so a picker offers only what the server will take. */
export async function readOwnership(artifactId: string): Promise<DocOwnership> {
	const response = await apiFetch(`/api/artifacts/${encodeURIComponent(artifactId)}/ownership`);
	if (!response.ok) throw new Error(`Ownership read failed: ${response.status}`);
	return (await response.json()).ownership;
}
