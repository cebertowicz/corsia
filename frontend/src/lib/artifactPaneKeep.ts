import { setArtifactKept } from '$lib/api/artifactKeep';

/**
 * Keep one artifact, then reload the pane.
 *
 * The same save path as pinning (`artifactPanePin`), with no message of its own:
 * the approved design gives Keep no pending, success or failure state, because
 * the row already carries the truth. The pane re-reads whether or not the save
 * landed, so the row always shows the server's answer: no leave date once kept,
 * the same leave date if the save failed. A failed save is logged for whoever
 * reads the console; the row itself is never left stale.
 */
export async function keepArtifact(
	artifactId: string,
	threadId: string,
	reload: () => void | Promise<void>,
): Promise<void> {
	try {
		await setArtifactKept(artifactId, threadId);
	} catch (error) {
		console.error('Keep failed', error);
	}
	await reload();
}
