/**
 * The Keep verb for one artifact row.
 *
 * The pane's other HTTP calls live in `docs.ts`; this one has its own module
 * because `docs.ts` sits at its code-health limit and could not take it. The
 * call itself is pinning's shape: the session in the address, one JSON body
 * naming the thread, the artifact row back.
 */

import type { ArtifactRow } from './docTypes';
import { ok } from './docs';
import { apiFetch } from './request';

/** Mark one artifact kept, restarting the period before cleanup takes it. */
export async function setArtifactKept(artifactId: string, threadId: string): Promise<ArtifactRow> {
	const data = await ok(await apiFetch(`/api/artifacts/${artifactId}/keep`, {
		sessionInAddress: true,
		method: 'PATCH',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ thread_id: threadId })
	}));
	return data.artifact;
}
