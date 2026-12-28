import { afterEach, describe, expect, it } from 'vitest';
import { rowMotion } from './correctedRowMotion';

const AT_ONCE = { duration: 0 };

/** Lists of rows by name. As in the section, a row that leaves stays on the page, inert, until its exit ends. */
describe('rowMotion', () => {
	const row = (name: string) => Object.assign(document.createElement('li'), { id: name });
	const list = (...names: string[]) => { const ul = document.body.appendChild(document.createElement('ul')); ul.append(...names.map(row)); return ul; };
	const at = (name: string) => document.getElementById(name) as HTMLElement;
	const leaves = (name: string) => { at(name).inert = true; };
	const motion = () => rowMotion(() => [...document.querySelectorAll('li')]);
	/** How each of `names` comes in once `change` has been made by a press that can take rows away. */
	const arriving = async (names: string[], change: () => void) => {
		const { comes, removing } = motion();
		let how: object[] = [];
		await removing(() => { change(); how = names.map((name) => comes(at(name))); });
		return how.map((one) => JSON.stringify(one) === JSON.stringify(AT_ONCE) ? 'at once' : 'opens');
	};
	afterEach(() => document.body.replaceChildren());

	it('opens a row at the end as the one it replaces closes', async () => {
		const ul = list('a', 'b', 'c');
		expect(await arriving(['d'], () => { leaves('b'); ul.append(row('d')); })).toEqual(['opens']);
	});

	it('opens a row that replaces the last one', async () => {
		const ul = list('a', 'b', 'c');
		expect(await arriving(['d'], () => { leaves('c'); ul.append(row('d')); })).toEqual(['opens']);
	});

	it('shows a row above one that stays at once', async () => {
		const ul = list('a', 'b', 'c');
		expect(await arriving(['new'], () => { leaves('c'); ul.prepend(row('new')); })).toEqual(['at once']);
	});

	it('shows a row at the end at once when none leaves its list, whatever leaves the next one', async () => {
		const above = list('a', 'b');
		list('x', 'y', 'z');
		expect(await arriving(['c'], () => { leaves('y'); above.append(row('c')); })).toEqual(['at once']);
	});

	it('opens no more rows than leave', async () => {
		const ul = list('a', 'b', 'c');
		expect(await arriving(['d', 'e'], () => { leaves('a'); ul.append(row('d'), row('e')); })).toEqual(['opens', 'at once']);
	});

	it('shows every row at once outside such a press', () => {
		const ul = list('a');
		ul.append(row('b'));
		expect(motion().comes(at('b'))).toEqual(AT_ONCE);
	});
});
