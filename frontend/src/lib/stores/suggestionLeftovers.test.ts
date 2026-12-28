import { beforeEach, describe, expect, it } from 'vitest';
import { get } from 'svelte/store';

import { recordLeftover, suggestionLeftovers } from './suggestionLeftovers';
import { recordRefusal, suggestionRefusals } from './suggestionRefusals';
import { docComments, type DocComment } from './docComments';
import { SuggestionRefused } from '$lib/api/commentSuggestions';

const kept = (reference: string | null) => new SuggestionRefused('kept words', 409, 'unrecorded_kept', reference, ['c1', 'c2']);
const loaded = (decisions: Record<string, string | undefined>) =>
	Object.entries(decisions).map(([id, decision]) => ({ id, decision }) as DocComment);

beforeEach(() => {
	suggestionLeftovers.set({});
	suggestionRefusals.set({});
	docComments.set({});
});

describe('suggestion leftovers', () => {
	it('keeps the words and the reference per suggestion, and the reference through a later refusal without one', () => {
		expect(recordLeftover('art-1', kept('AB0123'))).toBe(true);
		expect(recordLeftover('art-1', kept(null))).toBe(true);
		const entry = { message: 'kept words', reference: 'AB0123' };
		expect(get(suggestionLeftovers)).toEqual({ 'art-1': { c1: entry, c2: entry } });
	});

	it('records nothing for any other failure', () => {
		expect(recordLeftover('art-1', new SuggestionRefused('try again', 409, 'unrecorded'))).toBe(false);
		expect(recordLeftover('art-1', new Error('offline'))).toBe(false);
		expect(get(suggestionLeftovers)).toEqual({});
	});

	it('replaces an earlier refusal that said the text had changed', () => {
		recordRefusal('art-1', 'c1', 'The text changed', 'stale');
		recordLeftover('art-1', kept('AB0123'));
		expect(get(suggestionRefusals)['art-1']).toEqual({});
	});

	it('goes when a load of the comments shows the suggestion decided, and stays otherwise', () => {
		recordLeftover('art-1', kept('AB0123'));
		docComments.set({ 'art-1': loaded({ c1: undefined, c2: undefined }) });
		expect(Object.keys(get(suggestionLeftovers)['art-1'])).toEqual(['c1', 'c2']);
		docComments.set({ 'art-1': loaded({ c1: 'rejected', c2: undefined }) });
		expect(Object.keys(get(suggestionLeftovers)['art-1'])).toEqual(['c2']);
	});
});
