import DOMPurify from 'dompurify';
import { describe, expect, it, vi } from 'vitest';
import { renderMentions } from './components/comments/mentionMarkup';
import { renderMarkdown } from './markdown';

// What drawn text may carry, read through the two functions that draw it.

function parsed(html: string): HTMLElement {
	const root = document.createElement('template');
	root.innerHTML = `<div>${html}</div>`;
	return root.content.firstElementChild as HTMLElement;
}
const drawn = (text: string) => parsed(renderMarkdown(text));
const attributes = (element: Element | null | undefined) =>
	Object.fromEntries([...(element?.attributes ?? [])].map(({ name, value }) => [name, value]));
const shape = (attribute: string) => drawn(`<svg width="10" height="10"><rect width="10" height="10" ${attribute}/></svg>`).querySelector('rect');

const agent = { id: 'agent-1', name: 'Quiet Garden' };
const ADDRESS = 'http://127.0.0.1:9/x';

describe('drawn text: tags', () => {
	it.each([
		['form', `<form action="${ADDRESS}">Name <input type="password" name="p"><button>Send</button></form>`, 'form, input, button', ['Name', 'Send']],
		['dialog', '<dialog open>Words</dialog>', 'dialog', ['Words']],
		['select', '<select><option>One</option></select>', 'select, option', ['One']],
		['textarea', '<textarea>Words</textarea>', 'textarea', ['Words']],
		['section', '<section>Words</section>', 'section', ['Words']],
	])('has no %s, and keeps the text around and inside it', (_tag, text, selector, words) => {
		const root = drawn(text);
		expect(root.querySelector(selector)).toBeNull();
		for (const word of words) expect(root.textContent).toContain(word);
	});

	it.each([
		['style', 'before <style>p{color:red}</style> after', 'style'],
		['video', `before <video src="${ADDRESS}" autoplay>inside</video> after`, 'video'],
		['audio', `before <audio src="${ADDRESS}" controls>inside</audio> after`, 'audio'],
		['math', 'before <math><mi>x</mi></math> after', 'math, mi'],
	])('has no %s and nothing that was inside it, and keeps the text around it', (_tag, text, selector) => {
		const root = drawn(text);
		expect(root.querySelector(selector)).toBeNull();
		expect(root.textContent?.trim()).toBe('before  after');
	});

	it('has a picture only as a plain img', () => {
		const root = drawn(`<picture><source srcset="${ADDRESS}"><img src="/plain.png" srcset="${ADDRESS} 2x" alt="Plain"></picture>`);
		expect(root.querySelector('picture, source')).toBeNull();
		expect(attributes(root.querySelector('img'))).toEqual({ src: '/plain.png', alt: 'Plain' });
	});

	it('has only the Copy button of a code block as a button', () => {
		const root = drawn('<button type="button" aria-label="Copy code">One</button> <button class="copy-btn primary" type="button" aria-label="Copy code">Two</button> <button class="copy-btn" type="submit" aria-label="Copy code">Three</button> <button class="copy-btn" type="button">Four</button>');
		expect(root.querySelector('button')).toBeNull();
		expect(root.textContent?.trim()).toBe('One Two Three Four');
	});

	it('has only a checkbox as an input, and never one that can be pressed', () => {
		const root = drawn('Name <input type="text" value="x"> <input> <input type="radio"> <input type="checkbox" name="n" value="v" checked> end');
		expect([...root.querySelectorAll('input')].map(attributes)).toEqual([{ type: 'checkbox', checked: '', disabled: '' }]);
		expect(root.textContent).toContain('Name');
		expect(root.textContent).toContain('end');
	});

	it('shows the words of a drawing tag that stands outside a drawing', () => {
		const root = drawn('a <text x="1">Words</text> b');
		expect(root.querySelector('text')).toBeNull();
		expect(root.textContent).toContain('Words');
	});

	it('has no script, and no link that runs one', () => {
		const root = drawn('a <script>window.x = 1</script> [b](javascript:window.x=1)');
		expect(root.querySelector('script')).toBeNull();
		expect(root.querySelector('a')?.getAttribute('href') ?? null).toBeNull();
	});
});

describe('drawn text: attributes, tag by tag', () => {
	it.each([
		['style on a div', '<div style="position:fixed;inset:0">x</div>', 'div'],
		['style on a p', '<p style="text-align:center">x</p>', 'p'],
		['width on a p', '<p width="10">x</p>', 'p'],
		['title on a span', 'a <span title="t">x</span>', 'span'],
		['an app class', '<div class="modal-overlay">x</div>', 'div'],
		['a class of another tag', 'a <span class="code-block">x</span>', 'span'],
		['an id', '<div id="app">x</div>', 'div'],
		['a name', 'a <a name="top">x</a>', 'a'],
		['a data value', 'a <span data-agent-id="agent-1">x</span>', 'span'],
		['a label', 'a <span aria-label="l" role="alert" tabindex="0">x</span>', 'span'],
		['a table background', `<table background="${ADDRESS}"><tr><td>x</td></tr></table>`, 'table'],
		['a cell background', `<table><tr><td background="${ADDRESS}" bgcolor="red">x</td></tr></table>`, 'td'],
		['a cell style with more than its alignment', '<table><tr><td style="text-align:center;position:fixed">x</td></tr></table>', 'td'],
		['a cell style that is not an alignment', '<table><tr><th style="color:red">x</th></tr></table>', 'th'],
	])('does not carry %s', (_case, text, selector) => {
		const element = drawn(text).querySelector(selector);
		expect(element?.textContent).toBe('x');
		expect(attributes(element)).toEqual({});
	});

	it('keeps the listed classes of a tag and drops the others beside them', () => {
		expect(attributes(drawn('```js modal-overlay\nx\n```').querySelector('code'))).toEqual({ class: 'language-js' });
		expect(attributes(drawn('<div class="modal table-wrap open">x</div>').querySelector('div'))).toEqual({ class: 'table-wrap' });
	});
});

describe('drawn text: what the renderer and plain formatting use', () => {
	it('keeps checklists, ticked and unticked', () => {
		const boxes = [...drawn('- [x] done\n- [ ] open').querySelectorAll('li input')];
		expect(boxes.map(attributes)).toEqual([{ checked: '', disabled: '', type: 'checkbox' }, { disabled: '', type: 'checkbox' }]);
	});

	it('keeps where a numbered list starts', () => {
		expect(attributes(drawn('4. four\n5. five').querySelector('ol'))).toEqual({ start: '4' });
	});

	it('keeps an aligned table', () => {
		const root = drawn('| A | B | C |\n|:-:|--:|:--|\n| x | y | z |');
		const styles = ['text-align:center', 'text-align:right', 'text-align:left'];
		expect([...root.querySelectorAll('th')].map((cell) => cell.getAttribute('style'))).toEqual(styles);
		expect([...root.querySelectorAll('td')].map((cell) => cell.getAttribute('style'))).toEqual(styles);
		expect(root.querySelector('div.table-wrap > table')).not.toBeNull();
	});

	it('keeps a code block whole: its label, its Copy button and its colours', () => {
		const root = drawn('```js\nconst a = "b"; // 1\nlet c = 2;\n```');
		expect(attributes(root.querySelector('div'))).toEqual({ class: 'code-block' });
		expect(root.querySelector('.code-lang')?.textContent).toBe('js');
		expect(attributes(root.querySelector('button'))).toEqual({ class: 'copy-btn', type: 'button', 'aria-label': 'Copy code' });
		expect(root.querySelector('code.language-js')?.textContent).toBe('const a = "b"; // 1\nlet c = 2;');
		for (const part of ['keyword', 'string', 'number', 'comment']) expect(root.querySelector(`span.hl-${part}`)).not.toBeNull();
	});

	it.each(['c++', 'c#', 'objective-c', 'asp.net', 'mermaid', 'my_lang'])('keeps the language of a %s block', (lang) => {
		expect(drawn(`\`\`\`${lang}\nx\n\`\`\``).querySelector('code')?.className).toBe(`language-${lang}`);
	});

	it('keeps a list of terms, a table caption and inserted text', () => {
		const root = drawn('<dl><dt>Term</dt><dd>Meaning</dd></dl>\n\n<table><caption>Name</caption><tr><td>x</td></tr></table>\n\n<ins>New</ins>');
		expect(['dl > dt', 'dl > dd', 'table > caption', 'ins'].map((part) => root.querySelector(part)?.textContent)).toEqual(['Term', 'Meaning', 'Name', 'New']);
	});

	it('has no attribute on a list of terms, a table caption or inserted text', () => {
		const root = drawn('<dl class="modal"><dt id="app">T</dt><dd style="color:red">M</dd></dl>\n\n<table><caption align="bottom">N</caption></table>\n\n<ins cite="/a">New</ins>');
		expect([...root.querySelectorAll('dl, dt, dd, caption, ins')].map(attributes)).toEqual([{}, {}, {}, {}, {}]);
	});

	it('keeps links in and out of the app', () => {
		const [out, inside, raw] = drawn('[out](https://example.com "Title") [in](#connected-apps/work) <a href="https://example.com" target="_blank" rel="opener">raw</a>').querySelectorAll('a');
		expect(attributes(out)).toEqual({ href: 'https://example.com', title: 'Title', target: '_blank', rel: 'noopener noreferrer' });
		expect(attributes(inside)).toEqual({ href: '#connected-apps/work' });
		expect(attributes(raw)).toEqual({ href: 'https://example.com', target: '_blank', rel: 'noopener noreferrer' });
	});

	it.each(['_blank', '_BLANK', 'other'])('gives a page opened in %s no handle on this one', (target) => {
		const link = drawn(`<a href="https://example.com" target="${target}" rel="opener">a</a>`).querySelector('a');
		expect(attributes(link)).toEqual({ href: 'https://example.com', target, rel: 'noopener noreferrer' });
	});

	it('keeps a picture and its size', () => {
		expect(attributes(drawn('![Alt: one](/a.png "Title")').querySelector('img'))).toEqual({ src: '/a.png', alt: 'Alt: one', title: 'Title' });
		expect(attributes(drawn('<img src="/a.png" width="20" height="10">').querySelector('img'))).toEqual({ src: '/a.png', width: '20', height: '10' });
	});

	it('keeps plain formatting', () => {
		const tags = ['h1', 'h6', 'strong', 'b', 'em', 'i', 'u', 's', 'del', 'mark', 'sub', 'sup', 'kbd', 'small', 'blockquote'];
		for (const tag of tags) expect(drawn(`<${tag}>Words</${tag}>`).querySelector(tag)?.textContent, tag).toBe('Words');
		const details = drawn('<details open><summary>More</summary>Words</details>').querySelector('details');
		expect(attributes(details)).toEqual({ open: '' });
		expect(details?.querySelector('summary')?.textContent).toBe('More');
		const cell = drawn('<table><tfoot><tr><td colspan="2" rowspan="3">x</td></tr></tfoot></table>').querySelector('tfoot td');
		expect(attributes(cell)).toEqual({ colspan: '2', rowspan: '3' });
	});
});

describe('drawn text: coloured labels', () => {
	const LABEL = 'background:#c62828;color:#ffffff;padding:1px 8px;border-radius:9px;white-space:nowrap';
	const label = (style: string) => drawn(`a <span style="${style}">19</span> b`).querySelector('span');

	it('keeps a label as the documents write it, in a table and in a comment', () => {
		const text = `| Stage | Severity |\n|---|---|\n| Set up | <span style="white-space:nowrap"><span style="${LABEL}">0</span>&nbsp;<span style="${LABEL}">19</span></span> |`;
		for (const root of [drawn(text), parsed(renderMentions(text, []))]) {
			expect([...root.querySelectorAll('td span')].map((span) => span.getAttribute('style'))).toEqual(['white-space:nowrap', LABEL, LABEL]);
		}
	});

	it.each([
		'background:rgb(1, 2, 3)', 'color:hsl(1 2% 3% / 4%)', 'color:teal', 'padding:0 0', 'padding:2px 8px', 'border-radius:0', 'border-radius:99px',
	])('keeps %s', (style) => {
		expect(attributes(label(style))).toEqual({ style });
	});

	it.each([
		['an address', `background:url(${ADDRESS})`],
		['an escaped address', `background:\\75rl(${ADDRESS})`],
		['a colour and an address', `background:red url(${ADDRESS})`],
		['a colour from the app', 'background:var(--accent)'],
		['a position', 'position:fixed;inset:0'],
		['a display', 'display:none'],
		['a colour marked important', 'background:red !important'],
		['a quoted value', "content:'a;color:red'"],
		['padding over the limit up and down', 'padding:3px 8px'],
		['padding over the limit sideways', 'padding:1px 9px'],
		['padding of one value', 'padding:2px'],
		['padding of four values', 'padding:1px 8px 1px 8px'],
		['padding in another unit', 'padding:1em 8px'],
		['padding below nothing', 'padding:-1px 8px'],
		['part of a pixel', 'padding:1.5px 8px'],
		['rounding over the limit', 'border-radius:100px'],
		['rounding of two values', 'border-radius:9px 9px'],
		['another way to wrap', 'white-space:pre'],
	])('drops %s and keeps the good colour beside it', (_case, declaration) => {
		expect(attributes(label(`${declaration};color:#ffffff`))).toEqual({ style: 'color:#ffffff' });
		expect(attributes(label(declaration))).toEqual({});
	});

	it('reads a value of many spaces and a line break at once', () => {
		const text = `<span style="color:${' '.repeat(80_000)}x&#10;y">Words</span>`;
		const began = performance.now();
		const span = drawn(text).querySelector('span');
		expect(performance.now() - began).toBeLessThan(1000); // a few ms; trying every split takes seconds
		expect(attributes(span)).toEqual({});
	});

	it.each([
		['inside a link', `<a href="https://example.com"><span style="${LABEL}">Words</span></a>`],
		['inside a link written in markdown', `[<b><span style="${LABEL}">Words</span></b>](https://example.com)`],
		['that holds a link', `<span style="${LABEL}"><b><a href="https://example.com">Words</a></b></span>`],
		['around a label that holds a link', `<span style="white-space:nowrap"><span style="${LABEL}">[Words](https://example.com)</span></span>`],
	])('has no style on a label %s, and keeps the text and the link', (_case, text) => {
		for (const root of [drawn(text), parsed(renderMentions(text, []))]) {
			expect(root.querySelector('span')).not.toBeNull();
			expect(root.querySelector('[style]')).toBeNull();
			expect(root.querySelector('a')?.getAttribute('href')).toBe('https://example.com');
			expect(root.textContent?.trim()).toBe('Words');
		}
	});
});

describe('drawn text: drawings', () => {
	it.each(['fill', 'stroke', 'mask', 'clip-path', 'marker-start', 'marker-mid', 'marker-end', 'filter', 'cursor'])('has no address in %s', (name) => {
		expect(attributes(shape(`${name}="url(${ADDRESS}#a)"`))).toEqual({ width: '10', height: '10' });
	});

	it.each([
		['an escaped address', `fill="\\75rl(${ADDRESS}#a)"`],
		['a backslash in a plain value', 'stroke-width="1\\30"'],
		['a colour after a name', 'fill="url(#g) red"'],
		['a quoted name', `fill="url('#g')"`],
		['a function that is not a colour', 'fill="var(--accent)"'],
		['a function in a plain value', 'x="calc(1px + 2px)"'],
		['a transform of another kind', 'transform="translate(1) url(#g)"'],
		['a style', 'style="fill:red"'],
		['a class', 'class="modal"'],
		['an id on a shape', 'id="app"'],
		['a handler', 'onclick="x()"'],
		['an app attribute', 'data-agent-id="a" tabindex="0" role="button" aria-label="l"'],
	])('does not carry %s', (_case, attribute) => {
		const root = drawn(`<svg width="10" height="10"><defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs><rect width="10" height="10" ${attribute}/></svg>`);
		expect(attributes(root.querySelector('rect'))).toEqual({ width: '10', height: '10' });
	});

	it('has no tag that loads, reuses, animates or styles', () => {
		const root = drawn(`<svg width="10" height="10"><style>rect{fill:red}</style><defs><filter id="f"><feImage href="${ADDRESS}"/></filter></defs><image href="${ADDRESS}"/><use href="${ADDRESS}#a"/><rect width="10" height="10"><animate attributeName="x" to="5"/><set attributeName="x" to="5"/></rect><foreignObject><div>x</div></foreignObject></svg>`);
		expect([...root.querySelectorAll('svg *')].map((element) => element.localName)).toEqual(['defs', 'rect']);
	});

	it.each(['mask', 'pattern', 'symbol'])('has no %s, nor the shapes in it', (tag) => {
		const root = drawn(`<svg width="10" height="10"><defs><${tag} id="p"><g><circle r="3"/><text>Hidden</text></g></${tag}></defs><rect width="10" height="10"/></svg>`);
		expect([...root.querySelectorAll('svg *')].map((element) => element.localName)).toEqual(['defs', 'rect']);
		expect(root.textContent?.trim()).toBe('');
	});

	it.each(['mask', 'pattern', 'symbol'])('shows the words of a %s outside a drawing', (tag) => {
		const root = drawn(`Ticker <${tag}>AAPL</${tag}> rose`);
		expect(root.querySelector(tag)).toBeNull();
		expect(root.textContent?.trim()).toBe('Ticker AAPL rose');
	});

	it('keeps any words in the label read aloud for it', () => {
		const label = 'Sales: up (5%) \\ "Q3"';
		expect(drawn(`<svg width="10" height="10" aria-label='${label}'><rect width="10" height="10"/></svg>`).querySelector('svg')?.getAttribute('aria-label')).toBe(label);
	});

	it('has no link inside it, and keeps the shapes the link held', () => {
		const root = drawn(`<svg width="10" height="10"><a href="${ADDRESS}" xlink:href="${ADDRESS}"><text x="1" y="5">Words</text></a></svg>`);
		expect(root.querySelector('a')).toBeNull();
		expect(root.querySelector('svg > text')?.textContent).toBe('Words');
	});

	it('holds only its own listed attributes on the svg itself', () => {
		const root = drawn('<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" transform="scale(40)" overflow="visible" x="5" opacity="0.5" class="modal" id="app" style="position:fixed" role="button"><rect width="10" height="10"/></svg>');
		expect(attributes(root.querySelector('svg'))).toEqual({ width: '10', height: '10' });
	});

	it('lets the svg itself set the text and line ends its shapes take', () => {
		const look = { 'font-size': '12', 'font-family': 'Arial, sans-serif', 'text-anchor': 'middle', 'stroke-linecap': 'round', 'stroke-linejoin': 'round' };
		const written = Object.entries(look).map(([name, value]) => `${name}="${value}"`).join(' ');
		expect(attributes(drawn(`<svg width="10" height="10" ${written}><text x="1" y="5">Words</text></svg>`).querySelector('svg'))).toEqual({ width: '10', height: '10', ...look });
	});

	it('gives every kept id a name of its own, and whatever points at it the same one', () => {
		const one = '<svg width="10" height="10"><defs><linearGradient id="app"><stop offset="0" stop-color="red"/></linearGradient></defs><rect width="10" height="10" fill="url(#app)"/></svg>';
		const root = drawn(`${one}\n\n${one}`);
		const ids = [...root.querySelectorAll('linearGradient')].map((element) => element.id);
		expect(new Set([...ids, 'app']).size).toBe(3);
		expect([...root.querySelectorAll('rect')].map((element) => element.getAttribute('fill'))).toEqual(ids.map((id) => `url(#${id})`));
	});

	it('keeps an id that is also the name of something on the page object', () => {
		const root = drawn('<svg width="10" height="10"><defs><marker id="head"><path d="M0 0L5 5"/></marker></defs><path d="M0 0L9 9" marker-end="url(#head)"/></svg>');
		const { id } = root.querySelector('marker')!;
		expect(id).not.toBe('');
		expect(root.querySelector('svg > path')?.getAttribute('marker-end')).toBe(`url(#${id})`);
	});

	it('points only at a name in the same drawing', () => {
		const gradient = '<defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs>';
		const root = drawn(`<svg width="10" height="10">${gradient}</svg>\n\n<svg width="10" height="10"><rect fill="url(#g)"/><circle id="c" fill="url(#c)"/></svg>`);
		expect(attributes(root.querySelector('rect'))).toEqual({});
		expect(attributes(root.querySelector('circle'))).toEqual({});
	});

	it('does not point at a name that was left out with the tag around it', () => {
		const root = drawn('<svg width="10" height="10"><foreignObject><svg><linearGradient id="g"/></svg></foreignObject><rect fill="url(#g)"/></svg>');
		expect(attributes(root.querySelector('rect'))).toEqual({});
	});

	it('keeps a plain drawing as it was written', () => {
		const root = drawn('<svg width="100" height="50" viewBox="0 0 100 50" preserveAspectRatio="xMidYMid meet" fill="none" stroke="currentColor" stroke-width="2" role="img" aria-label="A small chart"><g transform="translate(5, 5) rotate(-45 10 10)" opacity=".5"><path d="M10 10h5.5v-1e1l-3,4a2 2 0 0 1 3 3z" fill="#ff0000" fill-rule="evenodd"/><circle cx="5" cy="5" r="2" fill="rgb(1, 2, 3)" stroke="hsla(120, 50%, 50%, .5)"/><polyline points="0,0 5,5 10,0" stroke-dasharray="4 2" stroke-linecap="round"/><text x="50%" y="1em" font-family="Arial, sans-serif" font-size="12px" text-anchor="middle">Words <tspan dy="2" font-weight="bold">bold</tspan></text></g></svg>');
		expect(attributes(root.querySelector('svg'))).toEqual({ width: '100', height: '50', viewBox: '0 0 100 50', preserveAspectRatio: 'xMidYMid meet', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', role: 'img', 'aria-label': 'A small chart' });
		expect(attributes(root.querySelector('g'))).toEqual({ transform: 'translate(5, 5) rotate(-45 10 10)', opacity: '.5' });
		expect(attributes(root.querySelector('path'))).toEqual({ d: 'M10 10h5.5v-1e1l-3,4a2 2 0 0 1 3 3z', fill: '#ff0000', 'fill-rule': 'evenodd' });
		expect(attributes(root.querySelector('circle'))).toEqual({ cx: '5', cy: '5', r: '2', fill: 'rgb(1, 2, 3)', stroke: 'hsla(120, 50%, 50%, .5)' });
		expect(attributes(root.querySelector('polyline'))).toEqual({ points: '0,0 5,5 10,0', 'stroke-dasharray': '4 2', 'stroke-linecap': 'round' });
		expect(attributes(root.querySelector('text'))).toEqual({ x: '50%', y: '1em', 'font-family': 'Arial, sans-serif', 'font-size': '12px', 'text-anchor': 'middle' });
		expect(root.querySelector('text')?.textContent).toBe('Words bold');
	});

	it.each(['before', 'after'])('keeps a gradient defined %s the shape that uses it', (place) => {
		const gradient = '<defs><linearGradient id="g" x1="0" x2="1" gradientUnits="objectBoundingBox" gradientTransform="rotate(45)" spreadMethod="pad"><stop offset="0%" stop-color="red" stop-opacity=".5"/></linearGradient></defs>';
		const rect = '<rect width="10" height="10" fill="url(#g)"/>';
		const root = drawn(`<svg width="10" height="10">${place === 'before' ? gradient + rect : rect + gradient}</svg>`);
		const { id, ...rest } = attributes(root.querySelector('linearGradient'));
		expect(root.querySelector('rect')?.getAttribute('fill')).toBe(`url(#${id})`);
		expect(rest).toEqual({ x1: '0', x2: '1', gradientUnits: 'objectBoundingBox', gradientTransform: 'rotate(45)', spreadMethod: 'pad' });
		expect(attributes(root.querySelector('stop'))).toEqual({ offset: '0%', 'stop-color': 'red', 'stop-opacity': '.5' });
	});

	it('lets the svg itself point at a name in its drawing', () => {
		const root = drawn('<svg width="10" height="10" fill="url(#g)" stroke="url(#none)"><defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs><rect width="10" height="10"/></svg>');
		expect(attributes(root.querySelector('svg'))).toEqual({ width: '10', height: '10', fill: `url(#${root.querySelector('linearGradient')?.id})` });
	});

	it('keeps an arrow head and a clipped shape', () => {
		const root = drawn('<svg width="20" height="20"><defs><marker id="tip" viewBox="0 0 10 10" refX="5" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z"/></marker><clipPath id="round" clipPathUnits="userSpaceOnUse"><circle cx="5" cy="5" r="5"/></clipPath></defs><line x1="0" y1="0" x2="9" y2="9" stroke="red" marker-end="url(#tip)"/><rect width="10" height="10" clip-path="url(#round)"/></svg>');
		const { id: tip, ...marker } = attributes(root.querySelector('marker'));
		const { id: round, ...clip } = attributes(root.querySelector('clipPath'));
		expect(marker).toEqual({ viewBox: '0 0 10 10', refX: '5', refY: '5', markerWidth: '6', markerHeight: '6', orient: 'auto-start-reverse' });
		expect(clip).toEqual({ clipPathUnits: 'userSpaceOnUse' });
		expect(root.querySelector('line')?.getAttribute('marker-end')).toBe(`url(#${tip})`);
		expect(root.querySelector('rect')?.getAttribute('clip-path')).toBe(`url(#${round})`);
	});
});

describe('drawn text: comments', () => {
	it('tags only who the comment tags, not a tag written into its text', () => {
		const text = 'See <span class="comment-mention" data-agent-id="agent-1">@Quiet Garden</span> <span class="comment-mention" data-person-tag="1">@Sam</span>';
		const root = parsed(renderMentions(text, []));
		expect(root.querySelector('.comment-mention, [data-agent-id], [data-person-tag]')).toBeNull();
		expect(root.textContent).toContain('See @Quiet Garden @Sam');
	});

	it('keeps the tag of an agent and of the person', () => {
		const text = 'Ask @Quiet Garden now';
		const root = parsed(renderMentions(text, [agent], [{ agent_id: agent.id, start: 4, end: 17 }], 'Sam'));
		expect([...root.querySelectorAll('.comment-mention')].map((tag) => [attributes(tag), tag.textContent])).toEqual([
			[{ class: 'comment-mention', 'data-agent-id': 'agent-1' }, '@Quiet Garden'],
			[{ class: 'comment-mention', 'data-person-tag': '1' }, '@Sam'],
		]);
	});

	it('keeps an agent tag whose id has a colon in it', () => {
		const root = parsed(renderMentions('Words', [{ id: 'team:one', name: 'One' }]));
		expect(root.querySelector('.comment-mention')?.getAttribute('data-agent-id')).toBe('team:one');
	});

	it('keeps a drawing beside a tagged agent, with what it points at', () => {
		const drawing = '<svg width="10" height="10" viewBox="0 0 10 10"><rect width="10" height="10" fill="url(#g)"/><defs><linearGradient id="g"><stop offset="0" stop-color="red"/></linearGradient></defs></svg>';
		const text = `@Quiet Garden ${drawing}`;
		const root = parsed(renderMentions(text, [agent], [{ agent_id: agent.id, start: 0, end: 13 }]));
		expect(root.querySelector('.comment-mention')?.textContent).toBe('@Quiet Garden');
		expect(attributes(root.querySelector('svg'))).toEqual({ width: '10', height: '10', viewBox: '0 0 10 10' });
		const { id } = root.querySelector('linearGradient')!;
		expect(id).not.toBe('');
		expect(root.querySelector('rect')?.getAttribute('fill')).toBe(`url(#${id})`);
	});

	it.each([
		['a link address', '[a](https://example.com/@Quiet)', (root: HTMLElement) => root.querySelector('a')?.getAttribute('href'), 'https://example.com/@Quiet'],
		['a link title', '[a](https://example.com "for @Quiet")', (root: HTMLElement) => root.querySelector('a')?.title, 'for @Quiet'],
		['a picture address', '![a](/files/@Quiet.png)', (root: HTMLElement) => root.querySelector('img')?.getAttribute('src'), '/files/@Quiet.png'],
		['a picture description', '![by @Quiet](/a.png)', (root: HTMLElement) => root.querySelector('img')?.alt, 'by @Quiet'],
		['a code fence word', '```@Quiet\nx\n```', (root: HTMLElement) => root.querySelector('.code-lang')?.textContent, '@Quiet'],
		['code', '`@Quiet`', (root: HTMLElement) => root.querySelector('code')?.textContent, '@Quiet'],
		['the text of a drawing', '<svg width="10" height="10"><text x="1" y="5">@Quiet</text></svg>', (root: HTMLElement) => root.textContent?.trim(), '@Quiet'],
	])('shows a tagged name inside %s', (_case, text, read, expected) => {
		const start = text.indexOf('@Quiet');
		const root = parsed(renderMentions(text, [{ id: 'agent-1', name: 'Quiet' }], [{ agent_id: 'agent-1', start, end: start + 6 }]));
		expect(read(root)).toBe(expected);
	});
});

describe('drawn text: its cleaner', () => {
	it.each([
		['the tag alone', '<frameset>'],
		['the tag before words', '<frameset> is obsolete. Use CSS.'],
		['a whole page', '<!doctype html><html><head><title>Old</title></head><frameset cols="50%,50%"><frame src="a.html"></frameset></html>'],
	])('draws nothing for text that opens as a page of frames: %s', (_case, text) => {
		expect(renderMarkdown(text)).toBe('');
		expect(renderMentions(text, [])).toBe('');
	});

	it('draws the same comment the same way each time', () => {
		const text = '<svg width="10" height="10"><defs><linearGradient id="g"><stop offset="0"/></linearGradient></defs><rect width="10" height="10" fill="url(#g)"/></svg>';
		expect(renderMentions(text, [agent])).toBe(renderMentions(text, [agent]));
	});

	it('shares no hook with the copy of the library other code imports', () => {
		const other = vi.fn();
		DOMPurify.addHook('afterSanitizeAttributes', other);
		try {
			renderMarkdown('a cleaner of its own');
			expect(other).not.toHaveBeenCalled();
		} finally {
			DOMPurify.removeHook('afterSanitizeAttributes', other);
		}
		const link = '<a href="https://example.com" target="_blank">a</a>';
		expect(DOMPurify.sanitize(link, { ADD_ATTR: ['target'] })).toBe(link);
	});

	it('does not draw without a page to clean on', () => {
		vi.stubGlobal('document', undefined);
		try {
			expect(() => renderMarkdown('text drawn without a page')).toThrow('requires a DOM');
		} finally {
			vi.unstubAllGlobals();
		}
	});
});
