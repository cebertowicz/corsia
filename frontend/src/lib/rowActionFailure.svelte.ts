type Row = { key: string; reference?: string };

/** What a row's extra action said when it failed, for the failure (its reference) it was pressed on.
 * It stays until the next press is answered; each answer is a new object, so the same words are announced again. */
export function createRowActionFailure() {
	let failed = $state.raw<(Row & { text: string }) | null>(null);
	return {
		async run(row: Row, action: () => void | Promise<string>) {
			const text = await action();
			failed = text ? { key: row.key, reference: row.reference, text } : null;
		},
		of: (row: Row) => (failed?.key === row.key && failed.reference === row.reference ? failed : null),
	};
}
