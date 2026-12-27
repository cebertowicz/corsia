import type { DecisionDetail } from '$lib/api/attentionQueue';
import { answerBody, answerIsReady, type DecisionDraft } from './activityItems';

/**
 * What the person has chosen on an open decision, and its draft, saved as they choose. Nothing is chosen until they
 * choose, even where an agent recommends an option.
 */
export function createDecisionChoice(draft: DecisionDraft | undefined, save: (draft: DecisionDraft | undefined) => void) {
	let now = $state.raw<DecisionDraft>(draft ?? { selected: null, picked: [], other: '' });
	let saved = draft;
	function choose(next: Partial<DecisionDraft>) {
		now = saved = { ...now, ...next };
		save(saved);
	}
	return {
		get selected() { return now.selected; },
		get picked() { return now.picked; },
		get other() { return now.other; },
		select(id: string) { choose({ selected: id }); },
		toggle(id: string) { choose({ picked: now.picked.includes(id) ? now.picked.filter((x) => x !== id) : [...now.picked, id] }); },
		write(text: string) { choose({ other: text }); },
		ready: (decision: DecisionDetail | null) => answerIsReady(decision, now.selected, now.other),
		body: (decision: DecisionDetail) => answerBody(decision, now.selected, [...now.picked], now.other),
		/** Notes the choice and its saved draft as they stand; the returned call puts both back. */
		remember() {
			const [choice, kept] = [now, saved];
			return () => {
				if (now === choice && saved === kept) return;
				now = choice;
				saved = kept;
				save(kept);
			};
		},
	};
}
