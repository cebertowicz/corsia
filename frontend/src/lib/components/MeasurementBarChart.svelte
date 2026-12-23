<script lang="ts">
	import { NO_VALUE_HEIGHT, desktopGeometry, drawnBreaks, hasClippedBar, isLow, isWithheld, phoneGeometry, startParts, type BarPoint, type ChartBreak, type ChartGeometry, type ChartItem } from './measurementBarChart';

	let { points, axisTitle, unit = 'week', averageName, caption, minN, minNText, ariaLabel, tickFormat, valueFormat, percent100 = false, showN = true, marks = [], scaleMax, missingText, breaks = [] }: {
		points: BarPoint[];
		/** Names the measure and its unit; it is the y-axis title. */
		axisTitle: string;
		/** What one bar is, for the legend. */
		unit?: string;
		/** The line's name, from the served moving-average length. */
		averageName: string;
		/** One line: definition, source, which direction is good and what n counts. */
		caption: string;
		minN: number;
		/** The rule behind a hollow bar, e.g. "fewer than 20 outcomes". */
		minNText: string;
		ariaLabel: string;
		tickFormat: (value: number, decimals: number) => string;
		valueFormat: (value: number) => string;
		percent100?: boolean;
		showN?: boolean;
		scaleMax?: number;
		/** Why this chart has no bar where the mark stands; without it the legend claims no reason. */
		missingText?: string;
		marks?: { index: number; label: string }[];
		/** Counted-differently boundaries: a dotted line before each drawn bar they name, keyed in the legend and listed under it. */
		breaks?: ChartBreak[];
	} = $props();

	const spec = $derived({ points, axisTitle, tickFormat, valueFormat, minN, percent100, showN, scaleMax, breaks });
	const phone = $derived(phoneGeometry(spec));
	// The desktop plot is drawn at the card's own width, so text keeps its size and the bars fill the card.
	let dskWidth = $state(0);
	function watchWidth(node: HTMLElement) {
		if (typeof ResizeObserver === 'undefined') return;
		const observer = new ResizeObserver(() => { dskWidth = node.clientWidth; });
		observer.observe(node);
		return { destroy: () => observer.disconnect() };
	}
	const plotWidth = $derived(dskWidth > 0 ? Math.max(560, Math.round(dskWidth)) : undefined);
	const desktop = $derived(desktopGeometry(spec, plotWidth));
	// The legend names the two solid colours only where a bar uses them; a hollow latest bar keeps the latest colour.
	const barClasses = $derived(desktop.items.flatMap((item) => (item.kind === 'rect' ? [item.cls] : [])));
	const anySolid = $derived(barClasses.includes('bar'));
	const anyLatest = $derived(barClasses.some((cls) => cls === 'bar cur' || cls === 'bar low cur'));
	const anyLow = $derived(points.some((p) => isLow(p, minN)));
	const anyClip = $derived(!percent100 && hasClippedBar(points, minN));
	const anyWithheld = $derived(points.some(isWithheld));
	const anyPartial = $derived(points.some((p) => p.partial));
	const hasAverage = $derived(points.some((p) => p.ma !== null));
	const visibleMarks = $derived(marks.filter((mark) => Number.isInteger(mark.index) && mark.index >= 0 && mark.index < points.length));
	// Only a break whose line is actually drawn is named: a legend must never claim a line the chart does not show.
	const chartBreaks = $derived(drawnBreaks(points, breaks));
	const breakFor = (start: string) => chartBreaks.find((mark) => mark.before === start);
	const shortDay = (iso: string) => { const { day, monthName } = startParts(iso); return `${monthName} ${day}`; };
	const chartLabel = $derived(visibleMarks.length
		? `${ariaLabel}. Chart marks: ${visibleMarks.map((mark) => `${mark.label}, week starting ${points[mark.index].start}`).join('; ')}.`
		: ariaLabel);
</script>

{#snippet svg(g: ChartGeometry)}
	{@const axisLabels = g.items.filter((item): item is Extract<ChartItem, { kind: 'text' }> => item.kind === 'text' && (item.cls === 'xl' || item.cls === 'xl cur'))}
	{@const zero = g.items.find((item): item is Extract<ChartItem, { kind: 'line' }> => item.kind === 'line' && item.cls === 'zero')!}
	{@const plotTop = g.width === 335 ? 52 : 28}
	{@const band = visibleMarks.length ? 60 : 0}
	<svg viewBox={`0 0 ${g.width} ${Math.trunc(g.height) + band}`} role="img" aria-label={chartLabel}>
		{#each g.items as item}
			{#if item.kind === 'text'}
				{#if !visibleMarks.length || item.cls !== 'vl'}<text class={item.cls} x={item.x} y={item.y} text-anchor={item.anchor} transform={[band && item.cls !== 'at' ? `translate(0 ${band})` : '', item.rotate ? `rotate(${item.rotate.deg ?? -90} ${item.rotate.x} ${item.rotate.y})` : ''].filter(Boolean).join(' ') || undefined} style={item.size ? `font-size: ${item.size}px` : undefined}>{item.text}</text>{/if}
			{:else if item.kind === 'line'}
				<line class={item.cls} x1={item.x1} x2={item.x2} y1={item.y} y2={item.y} transform={`translate(0 ${band})`} />
			{:else if item.kind === 'vline'}
				<line class={item.cls} x1={item.x} x2={item.x} y1={item.y1} y2={item.y2} transform={`translate(0 ${band})`} />
			{:else if item.kind === 'rect'}
				<rect class={item.cls} x={item.x} y={item.y} width={item.width} height={item.height} transform={`translate(0 ${band})`} />
			{:else if item.kind === 'path'}
				<path class={item.cls} d={item.d} transform={`translate(0 ${band})`} />
			{:else if item.kind === 'polyline'}
				<polyline class={item.cls} points={item.points} transform={`translate(0 ${band})`} />
			{:else}
				<circle class={item.cls} cx={item.cx} cy={item.cy} r={item.r} transform={`translate(0 ${band})`} />
			{/if}
		{/each}
		{#each visibleMarks as mark, i}
			<line class="version-mark" x1={axisLabels[mark.index].x} x2={axisLabels[mark.index].x} y1={plotTop + band} y2={zero.y + band - (isWithheld(points[mark.index]) ? NO_VALUE_HEIGHT : 0)} />
			<text class="version-label" x={axisLabels[mark.index].x} y={32 + i * 12} text-anchor={axisLabels[mark.index].x < g.width / 2 ? 'start' : 'end'}>{mark.label}</text>
		{/each}
		{#if visibleMarks.length}
			{#each g.items as item}
				{#if item.kind === 'text' && item.cls === 'vl'}<text class={item.cls} x={item.x} y={item.y} text-anchor={item.anchor} transform={[`translate(0 ${band})`, item.rotate ? `rotate(${item.rotate.deg ?? -90} ${item.rotate.x} ${item.rotate.y})` : ''].filter(Boolean).join(' ')} style={item.size ? `font-size: ${item.size}px` : undefined}>{item.text}</text>{/if}
			{/each}
		{/if}
	</svg>
{/snippet}

<figure class="chart">
	<div class="lg">
		{#if anySolid}<span><i class="b"></i>One {unit}</span>{/if}
		{#if anyLatest}<span><i class="c"></i>Latest {unit}</span>{/if}
		{#if anyPartial}<span><i class="p"></i>Today so far: the day is still running</span>{/if}
		{#if anyLow}<span><i class="h"></i>Hollow bar: {minNText} (low n){anyClip ? '; a bar taller than the axis is cut at the top and keeps its value' : ''}</span>{/if}
		{#if anyWithheld}<span><i class="m"></i>{missingText ?? `No value for that ${unit}`}</span>{/if}
		{#if chartBreaks.length}<span><svg class="d" viewBox="0 0 16 2" aria-hidden="true"><line x1="0.5" x2="15.5" y1="1" y2="1" /></svg>Dotted line: {unit === 'day' ? 'days' : 'weeks'} on each side don't compare</span>{/if}
		{#if hasAverage}<span><i class="l"></i>{averageName}</span>{/if}
	</div>
	{#if chartBreaks.length}
		<div class="break-list">
			{#each chartBreaks as mark}<div class="break-name">{`${shortDay(mark.date)}: ${mark.reason}`}</div>{/each}
		</div>
	{/if}
	<div class="mob">{@render svg(phone)}</div>
	<div class="dsk" use:watchWidth>{@render svg(desktop)}</div>
	<table class="sr-only">
		<caption>{chartLabel}</caption>
		<thead><tr><th scope="col">{unit === 'day' ? 'Day' : 'Week starting'}</th><th scope="col">{axisTitle}</th><th scope="col">n</th>{#if hasAverage}<th scope="col">{averageName}</th>{/if}</tr></thead>
		<tbody>
			{#each points.filter((p) => !p.empty) as point}
				{@const marked = breakFor(point.start)}
				<tr><th scope="row">{point.start}{marked ? `, ${marked.reason} on ${shortDay(marked.date)}` : ''}</th><td>{point.value === null ? (missingText && isWithheld(point) ? `no value (${missingText})` : 'no value') : valueFormat(point.value)}{point.partial ? ', today so far' : isLow(point, minN) ? `, ${minNText}` : ''}</td><td>{point.n}</td>{#if hasAverage}<td>{point.ma === null ? 'none' : valueFormat(point.ma)}</td>{/if}</tr>
			{/each}
		</tbody>
	</table>
	<figcaption>{caption}</figcaption>
</figure>

<style>
	/* The --mm-* tokens are the render's colours, set by MeasurementPage for light and dark; the fallbacks are the light values. */
	.chart {
		--mbc-ink: var(--mm-ink, #1b2430);
		--mbc-muted: var(--mm-muted, #5b6675);
		--mbc-bar: var(--mm-bar, #9aa4b2);
		--mbc-current: var(--mm-current, #2f6fdb);
		--mbc-grid: var(--mm-grid, #e3e8ee);
		--mbc-halo: var(--mm-card, #fff);
		margin: 0; min-width: 0;
	}
	.chart figcaption { font-size: 12px; color: var(--mbc-muted); margin-top: 6px; overflow-wrap: anywhere; }
	.chart svg { display: block; width: 100%; height: auto; }
	.dsk { display: none; }
	.lg { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 11.5px; color: var(--mbc-muted); margin: 0 0 4px; }
	.break-list { display: grid; gap: 2px; margin: 0 0 4px; color: var(--mbc-muted); font-size: 11px; }
	.break-name { min-width: 0; overflow-wrap: anywhere; }
	.lg i { display: inline-block; vertical-align: -1px; margin-right: 5px; }
	.lg .b, .lg .c, .lg .p, .lg .h, .lg .m { width: 10px; height: 10px; }
	.lg .b { background: var(--mbc-bar); }
	.lg .c { background: var(--mbc-current); }
	.lg .p { border: 1.2px dashed var(--mbc-current); }
	.lg .h { border: 1.2px solid var(--mbc-bar); }
	.lg .l { width: 16px; height: 0; border-top: 2px solid var(--mbc-ink); vertical-align: 3px; }
	.lg .d { display: inline-block; width: 16px; height: 2px; margin-right: 5px; vertical-align: 2px; }
	.lg .d line { stroke: var(--mbc-ink); stroke-width: 1; stroke-dasharray: 1 3; stroke-linecap: round; }
	.lg .m { background: linear-gradient(45deg, transparent 45%, var(--mbc-muted) 45% 55%, transparent 55%), linear-gradient(-45deg, transparent 45%, var(--mbc-muted) 45% 55%, transparent 55%); }
	.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
	svg text { fill: var(--mbc-muted); font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }
	svg .tk, svg .xl, svg .xm, svg .nn { font-size: 11px; }
	svg .vl { font-size: 11.5px; fill: var(--mbc-ink); font-weight: 650; paint-order: stroke; stroke: var(--mbc-halo); stroke-width: 4.5px; stroke-linejoin: round; }
	svg .at { font-size: 11px; fill: var(--mbc-ink); font-weight: 650; }
	svg .grid { stroke: var(--mbc-grid); stroke-width: 1; }
	svg .zero { stroke: var(--mbc-ink); stroke-width: 1; }
	svg .bar { fill: var(--mbc-bar); }
	svg .bar.cur { fill: var(--mbc-current); }
	svg .bar.low { fill: none; stroke: var(--mbc-bar); stroke-width: 1.2; }
	svg .bar.part { fill: none; stroke: var(--mbc-current); stroke-width: 1.4; stroke-dasharray: 3 2; }
	svg .bar.low.cur { stroke: var(--mbc-current); }
	svg .ma { fill: none; stroke: var(--mbc-ink); stroke-width: 1.6; }
	svg .xl.cur { font-weight: 750; fill: var(--mbc-ink); }
	svg .brk { fill: none; stroke: var(--mbc-halo); stroke-width: 1.6; }
	svg .none { fill: none; stroke: var(--mbc-muted); stroke-width: 1.2; }
	svg .cmp-break { stroke: var(--mbc-ink); stroke-width: 1; stroke-dasharray: 1 3; stroke-linecap: round; }
	svg .version-mark { stroke: var(--mbc-current); stroke-width: 1; }
	svg .version-label { fill: var(--mbc-current); font-size: var(--text-caption); font-weight: var(--fw-semibold); }
	@media (min-width: 900px) {
		.mob { display: none; }
		.dsk { display: block; }
		svg .at { font-size: 10.5px; }
		svg .tk, svg .xl, svg .vl { font-size: 10.5px; }
		svg .xm, svg .nn { font-size: 9.5px; }
	}
</style>
