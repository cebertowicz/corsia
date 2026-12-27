import { parse, type AST } from 'svelte/compiler';
import { describe, expect, it } from 'vitest';

/**
 * `app.css` shrinks every pressed button. A full-width row that shrinks pulls its ends out from under the
 * pointer, so a press near either end is released outside it and does nothing (corsia#4667). DESIGN-SYSTEM.md,
 * "Pressed states", has rows opt out with `press-tint`; this fails when a new one doesn't.
 */
const sources = import.meta.glob('../components/**/*.svelte', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;

/** Full-width buttons that are right without the class, each with its reason. */
const EXEMPT: Record<string, string> = {
	'CommandPalette.svelte .res': 'turns the shrink off itself; its pressed row takes the accent fill, like its selected row',
	'ImageRegionThumb.svelte .thumb': 'a picture, not a row',
};

const FULL_WIDTH = /(?:^|[;{\s])(?:width:\s*100%|flex:\s*1(?:\s+1\s+0(?:px|%)?)?\s*(?:;|$))/;
const TEXT_AT_START = /text-align:\s*(?:left|start)/;

/** Class names in a `class` attribute or `class:` directive, whatever form it is written in. */
function classesOf(node: AST.RegularElement, source: string): Set<string> {
	const names = new Set<string>();
	for (const attribute of node.attributes) {
		if (attribute.type === 'ClassDirective') names.add(attribute.name);
		if (attribute.type === 'Attribute' && attribute.name === 'class') {
			for (const name of source.slice(attribute.start, attribute.end).match(/[A-Za-z][\w-]*/g) ?? []) names.add(name);
		}
	}
	return names;
}

function buttonsIn(root: AST.Root, source: string): Set<string>[] {
	const found: Set<string>[] = [];
	const visit = (value: unknown): void => {
		if (Array.isArray(value)) return value.forEach(visit);
		if (!value || typeof value !== 'object') return;
		const node = value as AST.RegularElement;
		if (node.type === 'RegularElement' && node.name === 'button') found.push(classesOf(node, source));
		Object.values(value).forEach(visit);
	};
	visit(root.fragment);
	return found;
}

/** Each class's own declarations: rules whose last compound selector names it, joined. */
function declarations(source: string): Map<string, string> {
	const css = (source.match(/<style[^>]*>([\s\S]*)<\/style>/)?.[1] ?? '').replace(/\/\*[\s\S]*?\*\//g, '');
	const byClass = new Map<string, string>();
	for (const [, selectors, body] of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
		for (const selector of selectors.split(',')) {
			const last = selector.trim().split(/[\s>+~]+/).pop() ?? '';
			for (const [, name] of last.matchAll(/\.([\w-]+)/g)) byClass.set(name, `${byClass.get(name) ?? ''};${body}`);
		}
	}
	return byClass;
}

function shrinkingRows(file: string, source: string): string[] {
	if (!source.includes('<button')) return [];
	const css = declarations(source);
	return buttonsIn(parse(source, { modern: true }), source).flatMap((classes) => {
		if (classes.has('press-tint')) return [];
		const row = [...classes].find((name) => FULL_WIDTH.test(css.get(name) ?? '') && TEXT_AT_START.test(css.get(name) ?? ''));
		return row ? [`${file} .${row}`] : [];
	});
}

describe('full-width rows keep their size while pressed', () => {
	const rows = Object.entries(sources).flatMap(([path, source]) => shrinkingRows(path.split('/').pop()!, source));

	it('every full-width row button carries press-tint', () => {
		expect([...new Set(rows)].filter((row) => !(row in EXEMPT))).toEqual([]);
	});

	it('keeps no exemption that no longer applies', () => {
		expect(Object.keys(EXEMPT).filter((row) => !rows.includes(row))).toEqual([]);
	});

	it('sees a row that misses the class', () => {
		const row = '<button class="item">A</button><style>.item { width: 100%; text-align: left; }</style>';
		expect(shrinkingRows('New.svelte', row)).toEqual(['New.svelte .item']);
		expect(shrinkingRows('New.svelte', row.replace('"item"', '"item press-tint"'))).toEqual([]);
	});
});
