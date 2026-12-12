import { setArtifactKept } from '$lib/api/artifactKeep';

/**
 * Keep one artifact, then reload the pane.
 *
 * The same save path as pinning (`artifactPanePin`), and deliberately with no
 * message of its own: the approved design gives Keep no error state, no
 * "Keeping…" and no "Kept" label, because the row already carries the truth.
 * While this is in flight the row keeps showing its leave date; after the save
 * lands, the pane re-reads and the server's answer is what the row shows. A
 * save that never landed leaves the leave date standing, which is still true.
 */
export async function keepArtifact(
	artifactId: string,
	threadId: string,
	reload: () => void | Promise<void>,
): Promise<void> {
	try {
		await setArtifactKept(artifactId, threadId);
		await reload();
	} catch {
		// Silent by design: nothing to report that the row's own date does not say.
	}
}
