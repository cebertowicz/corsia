// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { expect, it } from 'vitest';

const src = resolve(__dirname, '..');
/** Icons and marks, which DESIGN-SYSTEM.md lets take a project's raw colour. Text takes `--accent-text`. */
const MARKS = ['.restart .notice-mark', '.row.current .lead', '.row.done .lead, .row.busy .lead', '.switching-icon'];

it('paints text with --accent-text, never the raw project colour', () => {
	const offenders = readdirSync(src, { recursive: true, encoding: 'utf8' })
		.filter((file) => /\.(css|svelte)$/.test(file))
		.flatMap((file) => {
			const text = readFileSync(join(src, file), 'utf8');
			const css = file.endsWith('.css') ? text : text.slice(text.lastIndexOf('<style')).replace(/^<style[^>]*>/, '');
			return css.replace(/\/\*[\s\S]*?\*\//g, '').split('}')
				.filter((rule) => /(^|[\s;{])color:\s*var\(--accent\)/.test(rule))
				.map((rule) => rule.split('{').at(-2)!.trim())
				.filter((selector) => !MARKS.includes(selector))
				.map((selector) => `${file} ${selector}`);
		});
	expect(offenders).toEqual([]);
});
