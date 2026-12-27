/** The reference the server gives with a failed answer, which a person can quote to find it in the log. */
export async function referenceFrom(response: Response): Promise<string | undefined> {
	const body = await response.json().catch(() => null) as { reference?: unknown } | null;
	return typeof body?.reference === 'string' ? body.reference : undefined;
}
