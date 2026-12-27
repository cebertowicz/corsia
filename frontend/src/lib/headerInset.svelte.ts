/**
 * The width of the document or item column beside the chat or list, which the app header lines up with.
 * The view in front publishes it. A view on its way out can finish leaving after the next one has published, so each
 * gets back a release that clears only the width it set itself.
 */
export function createHeaderInset() {
	let shown = $state.raw<{ width: number | null }>({ width: null });
	return {
		get width() { return shown.width; },
		publish(width: number | null): () => void {
			const own = { width };
			shown = own;
			return () => { if (shown === own) shown = { width: null }; };
		},
	};
}
