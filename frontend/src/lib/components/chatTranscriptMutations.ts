import { COMMENT_BODY, messageBody } from './chatUnreadTargets';

/** A row whose text carries comments: a chat message, or an item's own words. */
const ROW = '.message[data-message-id], [data-comment-row]';

/** Whether a batch of mutations changed message text or rows, so chat comment highlights must be painted again; a highlight dot's own churn never counts. */
export function transcriptTextChanged(records: MutationRecord[]): boolean {
	return records.some(record => {
		const target = record.target instanceof Element ? record.target : record.target.parentElement;
		if (target?.closest('[data-highlight-dot]')) return false;
		const nodes = [...record.addedNodes, ...record.removedNodes];
		const row = target?.closest(ROW) ?? null;
		if (target && messageBody(row)?.contains(target)) {
			return record.type === 'characterData' || nodes.some(node => !(node instanceof Element && node.matches('[data-highlight-dot]')));
		}
		return nodes.some(node => node instanceof Element && (
			node.matches(ROW) || !!node.querySelector(ROW) ||
			(!!row && (node.matches(COMMENT_BODY) || !!node.querySelector(COMMENT_BODY)))
		));
	});
}
