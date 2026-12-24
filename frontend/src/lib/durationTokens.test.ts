// @vitest-environment node
import { readdirSync, readFileSync } from 'node:fs';
import { join, relative, resolve } from 'node:path';
import { expect, it } from 'vitest';

const src = resolve(__dirname, '..');
const READER = 'lib/popoverMotion.ts';

/**
 * A duration token's unit depends on the build: `120ms` on the dev server, `.12s` once the production build minifies it.
 * A script that parses one itself gets 0.12 there and its movement looks instant, which no dev-server test can see.
 * So a script that names a `--dur-*` token reads it through `ms()` and never through `cssVar` or `getPropertyValue`.
 */
it('reads every duration token through the shared reader', () => {
	const offenders = readdirSync(src, { recursive: true, encoding: 'utf8' })
		.filter((file) => /\.(ts|svelte)$/.test(file) && !/\.test\.ts$/.test(file) && relative(READER, file) !== '')
		.flatMap((file) => {
			const text = readFileSync(join(src, file), 'utf8');
			if (!/['"`]--dur-/.test(text)) return [];
			return text.split('\n').flatMap((line, index) => (/cssVar\([^)\w]--dur-|getPropertyValue\((['"`]--dur-|[A-Za-z_$])/.test(line) && !line.includes('setProperty(') ? [`${file}:${index + 1}`] : []));
		});
	expect(offenders, `read these with ms() from ${READER}`).toEqual([]);
}, 30_000); // reads every source file, which takes seconds on a busy machine
