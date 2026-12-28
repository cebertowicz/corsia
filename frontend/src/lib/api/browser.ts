import { apiFetch } from './request';
export class BrowserPaneApiError extends Error {
	constructor(readonly status: number, message: string) {
		super(message);
		this.name = 'BrowserPaneApiError';
	}
}

/** The sentence the server gave for refusing, or the caller's own words when it gave none. */
async function refusal(response: Response, fallback: string): Promise<BrowserPaneApiError> {
	let message = fallback;
	try { const detail = (await response.json())?.detail; if (detail && typeof detail === 'string') message = detail; } catch { /* keep the fallback */ }
	return new BrowserPaneApiError(response.status, message);
}

export async function openBrowserUrl(threadId: string, url: string): Promise<void> {
	const response = await apiFetch(`/api/browser/${threadId}/open?url=${encodeURIComponent(url)}`, {
		method: 'POST',
	});
	if (!response.ok) throw await refusal(response, 'request failed');
}

/** Hand the person's picked files to the page field that asked for them; returns the names it now holds. */
export async function attachPaneFiles(threadId: string, chooserId: string, files: File[]): Promise<string[]> {
	const body = new FormData();
	for (const file of files) body.append('files', file, file.name);
	const response = await apiFetch(`/api/browser/${threadId}/file-chooser/${encodeURIComponent(chooserId)}`, { method: 'POST', body });
	if (!response.ok) throw await refusal(response, 'The file couldn’t be attached. Try again.');
	const answer = await response.json() as { attached?: unknown };
	return Array.isArray(answer.attached) ? answer.attached.filter((name): name is string => typeof name === 'string') : [];
}
