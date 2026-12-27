import DOMPurify, { type Config } from 'dompurify';

/**
 * What drawn text may carry: the one list behind `renderMarkdown` and `renderMentions`.
 *
 * Drawn text carries formatting. It doesn't style the page, stand in for the app's controls, take input, or load
 * anything but a plain picture. A tag that isn't listed is removed and the text inside it stays, except in the tags the
 * library drops whole (`style`, `script` and their like). An attribute that isn't listed for its tag is removed.
 */

const words = (list: string) => new Set(list.toLowerCase().split(' '));

/** Each row's tags may carry that row's attributes, and nothing else. Names are held in lower case. */
const table = (...rows: [tags: string, attributes: string][]) =>
	new Map(rows.flatMap(([tags, attributes]) => [...words(tags)].map((tag) => [tag, words(attributes)] as const)));

const TEXT = table(
	['p br hr h1 h2 h3 h4 h5 h6 strong b em i u s del mark sub sup kbd small blockquote ul li pre summary table thead tbody tfoot tr', ''],
	['ol', 'start'],
	['details', 'open'],
	['a', 'href title target rel'],
	['img', 'src alt title width height'],
	['th td', 'colspan rowspan style'],
	['div span code', 'class'],
	['button', 'class type aria-label'],
	['input', 'type checked disabled'],
);

/** The classes each tag may have, read one word at a time. */
const CLASSES: Record<string, RegExp> = {
	div: /^(code-block|text-code-block|table-wrap)$/,
	span: /^(code-lang|hl-keyword|hl-string|hl-number|hl-comment)$/,
	code: /^language-[\w+#.-]+$/,
	button: /^copy-btn$/,
};

/** The whole of the one style there is: a table cell's alignment, as the renderer writes it. */
const ALIGNMENT = /^text-align:(left|center|right)$/;

const GRADIENT = 'x1 y1 x2 y2 cx cy r fx fy offset stop-color stop-opacity gradientUnits gradientTransform spreadMethod';

/** Tags and attributes inside an `svg`. None of them stands outside one, and no tag of `TEXT` stands inside one. */
const DRAWING = table(
	['svg', 'width height viewBox preserveAspectRatio fill stroke stroke-width aria-label role'],
	['g path rect circle ellipse line polyline polygon text tspan',
		'x y x1 y1 x2 y2 cx cy r rx ry dx dy width height d points transform'
		+ ' fill stroke color opacity fill-opacity stroke-opacity fill-rule clip-rule stroke-width stroke-linecap stroke-linejoin stroke-dasharray stroke-dashoffset stroke-miterlimit'
		+ ' font-size font-family font-weight font-style text-anchor dominant-baseline letter-spacing'
		+ ' marker-start marker-mid marker-end clip-path'],
	['defs', ''],
	['stop', GRADIENT],
	['linearGradient radialGradient', `${GRADIENT} id`],
	['marker clipPath', 'viewBox refX refY markerWidth markerHeight markerUnits orient preserveAspectRatio clipPathUnits id'],
);

// A drawing's values are matched against what they may be. None of these patterns takes a backslash.
const PLAIN = /^[a-z\d\s.,%+-]*$/i;
const COLOUR = /^(?:[a-z]+|#[\da-f]+|(?:rgb|hsl)a?\([\d\s.,%/]+\))$/i;
const TRANSFORM = /^(?:(?:translate|scale|rotate|skewX|skewY|matrix)\s*\([\d\s.,eE+-]+\)[\s,]*)+$/;
const NAME = /^[\w-]+$/;
const POINTER = /^url\(#([\w-]+)\)$/;

const COLOURED = words('fill stroke color stop-color');
/** Attributes whose value may point at a named part of the same drawing. */
const POINTING = words('fill stroke marker-start marker-mid marker-end clip-path');

function mayHold(name: string, value: string): boolean {
	if (POINTING.has(name) && POINTER.test(value)) return true;
	if (name === 'id') return NAME.test(value);
	if (name === 'role') return value === 'img';
	if (name === 'transform' || name === 'gradienttransform') return TRANSFORM.test(value);
	return (COLOURED.has(name) ? COLOUR : PLAIN).test(value);
}

const SVG = 'http://www.w3.org/2000/svg';

function mayStand(element: Element): boolean {
	const tag = element.localName.toLowerCase();
	if (element.namespaceURI === SVG) return DRAWING.has(tag);
	// The one button is a code block's Copy, and the one input is a checklist's box.
	if (tag === 'button') return element.className === 'copy-btn' && element.getAttribute('type') === 'button' && element.hasAttribute('aria-label');
	if (tag === 'input') return element.getAttribute('type') === 'checkbox';
	return TEXT.has(tag);
}

/** A comment's tag of an agent or of the person, which `renderMentions` adds: a class and one of two values, together. */
const isCommentTag = (element: Element) => element.localName === 'span' && element.classList.contains('comment-mention')
	&& (element.hasAttribute('data-agent-id') || element.hasAttribute('data-person-tag'));

/** The part of an attribute's value its element may carry, or null for none of it. */
function keptValue(element: Element, name: string, value: string, inComment: boolean): string | null {
	const tag = element.localName.toLowerCase();
	if (element.namespaceURI === SVG) return DRAWING.get(tag)?.has(name) && mayHold(name, value) ? value : null;
	const commentTag = inComment && isCommentTag(element);
	if (commentTag && (name === 'data-agent-id' || name === 'data-person-tag')) return value;
	if (!TEXT.get(tag)?.has(name)) return null;
	if (name === 'class') {
		return value.split(/\s+/).filter((word) => CLASSES[tag].test(word) || (commentTag && word === 'comment-mention')).join(' ') || null;
	}
	if (name === 'style') return ALIGNMENT.test(value) ? value : null;
	return value;
}

let drawings = 0;

/**
 * Gives every name in a drawing a prefix no other drawing has, and the values that point at it the same one, so a drawing
 * uses its own parts and takes no name the app uses. A value that points at no name in its drawing is removed. This runs
 * after the cleaning, when a part defined later in the drawing is known and a part that was removed is gone.
 */
function nameParts(root: Element) {
	for (const svg of root.querySelectorAll('svg')) {
		if (svg.parentElement?.closest('svg')) continue; // a part of the drawing around it
		const prefix = `drawing-${++drawings}-`;
		const parts = [svg, ...svg.querySelectorAll('*')];
		const names = new Set<string>();
		for (const part of parts) {
			if (!part.id) continue;
			names.add(part.id);
			part.id = prefix + part.id;
		}
		for (const part of parts) {
			for (const attribute of POINTING) {
				const name = POINTER.exec(part.getAttribute(attribute) ?? '')?.[1];
				if (name === undefined) continue;
				if (names.has(name)) part.setAttribute(attribute, `url(#${prefix}${name})`);
				else part.removeAttribute(attribute);
			}
		}
	}
}

/**
 * The library's lists go by name alone, so they start empty here and the two `uponSanitize` hooks answer for each element
 * and each attribute where it stands. `body` is the root the library parses into, not part of the result.
 */
const CONFIG: Config = {
	ALLOWED_TAGS: ['body'],
	ALLOWED_ATTR: [],
	ALLOW_DATA_ATTR: false,
	ALLOW_ARIA_ATTR: false,
	// Words, not addresses, so a colon in one is no scheme.
	ADD_URI_SAFE_ATTR: ['aria-label', 'data-agent-id', 'data-person-tag'],
	// `name` is never kept, and `nameParts` renames every `id`, so none can shadow a property of the page.
	SANITIZE_DOM: false,
};

/** A cleaner on an instance of its own: other code adds its hooks to the library's shared one. */
function cleaner(inComment: boolean): (html: string) => string {
	let purifier: typeof DOMPurify | undefined;
	const create = () => {
		const own = DOMPurify(window);
		own.addHook('uponSanitizeElement', (node, data) => {
			if (node.nodeType !== Node.ELEMENT_NODE || node.nodeName === 'BODY') return;
			data.allowedTags[data.tagName] = mayStand(node as Element);
		});
		own.addHook('uponSanitizeAttribute', (element, data) => {
			const kept = keptValue(element, data.attrName, data.attrValue, inComment);
			data.allowedAttributes[data.attrName] = kept !== null;
			if (kept !== null) data.attrValue = kept;
		});
		own.addHook('afterSanitizeAttributes', (element) => {
			// A page opened in its own tab gets no handle on this one, whatever the text says.
			if (element.nodeName === 'A' && element.getAttribute('target') === '_blank') element.setAttribute('rel', 'noopener noreferrer');
			if (element.nodeName === 'INPUT') element.setAttribute('disabled', '');
		});
		return own;
	};
	return (html) => {
		purifier ??= create();
		const root = purifier.sanitize(html, { ...CONFIG, RETURN_DOM: true }) as HTMLElement;
		nameParts(root);
		return root.innerHTML;
	};
}

/** Markup made from any text, with only what drawn text may carry. Needs a page. */
export const cleanDrawn = cleaner(false);

/** The same for a comment whose text is already clean, with the tags `renderMentions` added to it. */
export const cleanDrawnComment = cleaner(true);
