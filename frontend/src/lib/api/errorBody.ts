/** What a refused or failed response says: its own reason, and the reference the server logged a failure under. */
export async function errorBody(res: Response): Promise<{ detail?: string; reference?: string }> {
	try {
		const body = (await res.json()) as { detail?: unknown; reference?: unknown } | null;
		const text = (value: unknown) => (typeof value === 'string' && value.trim() ? value : undefined);
		return { detail: text(body?.detail), reference: text(body?.reference) };
	} catch {
		return {};
	}
}

/** The reference of a failure of the server's own (5xx), for the surface that reports it to show. */
export async function failureReference(res: Response): Promise<string | undefined> {
	return res.status >= 500 ? (await errorBody(res)).reference : undefined;
}
