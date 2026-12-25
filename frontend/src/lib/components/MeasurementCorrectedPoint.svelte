<script lang="ts">
 import { clipFade } from '$lib/actions/clipFade';
 import { dayLabel } from '$lib/time';
 import ErrorReference from './ui/ErrorReference.svelte';
 import { factsOf, num, placeOf, wentWrongText, type ListId, type Point } from './correctedPoints';

 /** `all`: whether it shows every name. `opener`: this row's own name, by which a return finds it. `opening`: this row, or another, is being opened. `goes`: how the row leaves its list. */
 let { item, list, all = $bindable(), opener, opening, failed, goes, onopen }: {
  item: Point; list: ListId; all: boolean | undefined; opener: string; opening: 'this' | 'another' | null; failed: { why: string; reference?: string } | null;
  goes: (node: HTMLElement) => { duration?: number }; onopen: (event: MouseEvent) => void;
 } = $props();

 /** The lines a label shows first. One more is shown without a button, which would take its place. */
 const FIRST = 3;
 const day = $derived(dayLabel(item.made_at));
 const place = $derived(placeOf(item));
</script>

<li class="point" tabindex="-1" out:goes>
 <p class="made">{day}{item.agent_name ? ` · ${item.agent_name}` : ''} · <button class="link press-tint" type="button" data-opener={opener} aria-label={[place, item.agent_name, day].filter(Boolean).join(', ')} aria-disabled={opening !== null} onclick={onopen}>{place}</button>{#if item.point !== null && (item.points ?? 1) > 1}{' '}· point {num(item.point)}{/if}{#if opening === 'this'}<span role="status">{' '}· Opening…</span>{/if}</p>
 {#if failed}<div transition:clipFade><p class="error-text" role="alert">{failed.why}</p>{#if failed.reference}<ErrorReference reference={failed.reference} />{/if}</div>{/if}
 {#if item.private}<p class="muted">Open it to read it.</p>
 {:else if list === 'sorted'}
  <p class:muted={!item.went_wrong}>{wentWrongText(item)}</p>
  <dl>{#each factsOf(item) as fact (fact.label)}{@const folds = fact.lines.length > FIRST + 1}<div><dt>{fact.label}</dt><dd>{#each folds && !all ? fact.lines.slice(0, FIRST) : fact.lines as line, index (index)}<div class="name" transition:clipFade>{line}</div>{/each}{#if folds}<button class="link press-tint" type="button" onclick={() => (all = !all)}>{all ? 'Show fewer' : `Show all ${num(fact.lines.length)}`}</button>{/if}</dd></div>{/each}</dl>
 {/if}
</li>

<style>
 /* The link's own look is the section's (MeasurementCorrectedMistakes), which draws its counts with it too. */
 p,dl,dd{margin:0;overflow-wrap:anywhere} p{color:var(--text-primary);font-size:var(--text-subhead)}
 /* The first and last line's middles sit half a touch target inside the row, so no link's tap area reaches into the next row's. */
 .point :global(.reference){font-size:var(--text-footnote)}
 .point{font-size:var(--text-footnote);padding-block:calc((var(--touch-target) - 1lh) / 2);max-width:46rem} .point:focus{outline:none} .point:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
 .point > :is(p,dl,div):not(:first-child){margin-top:var(--space-1)}
 p.made{color:var(--text-secondary);font-size:var(--text-footnote)} p.muted{color:var(--text-secondary)} p.error-text{color:var(--red-text);font-size:var(--text-footnote)}
 /* "Show all" brings the rest in as one group. */
 .point:nth-child(n+6){animation:arrive var(--dur-tight) var(--ease-snap)} @keyframes arrive{from{opacity:0}}
 /* Labels are one column and values the next, so a value that wraps hangs under itself. The label column holds the longest label, so values line up from row to row. */
 dl{display:grid;grid-template-columns:10em minmax(0,1fr);gap:var(--space-1) var(--space-3);font-size:var(--text-footnote)} dl > div{display:contents} dt{color:var(--text-secondary)} dd{color:var(--text-primary)}
 .name + :is(.name,button){margin-top:var(--space-1)}
</style>
