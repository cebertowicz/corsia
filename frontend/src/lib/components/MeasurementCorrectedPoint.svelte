<script lang="ts">
 import { clipFade } from '$lib/actions/clipFade';
 import { dayLabel } from '$lib/time';
 import ErrorReference from './ui/ErrorReference.svelte';
 import { factsOf, num, placeOf, wentWrongText, type ListId, type Opens, type Point } from './correctedPoints';

 /** `all`: whether it shows every name. `opener`: its first link's own name, by which a return finds it; a link under it adds its place. `opening`, `failed`: the link, here or in another row, being opened or that did not open. `comes`, `goes`: how the row enters and leaves its list. */
 let { item, list, all = $bindable(), opener, opening, failed, comes, goes, onopen }: {
  item: Point; list: ListId; all: boolean | undefined; opener: string; opening: string | null; failed: { at: string; why: string; reference?: string } | null;
  comes: (node: HTMLElement) => { duration?: number }; goes: (node: HTMLElement) => { duration?: number }; onopen: (event: MouseEvent, opens?: Opens) => void;
 } = $props();

 /** The lines a label shows first. One more is shown without a button, which would take its place. */
 const FIRST = 3;
 const day = $derived(dayLabel(item.made_at));
 const place = $derived(placeOf(item));
</script>

{#snippet busy(link: string)}{#if opening === link}<span class="busy" role="status">{' '}· Opening…</span>{/if}{/snippet}
{#snippet problem(link: string)}{#if failed?.at === link}<div transition:clipFade><p class="error-text" role="alert">{failed.why}</p>{#if failed.reference}<ErrorReference reference={failed.reference} />{/if}</div>{/if}{/snippet}

<li class="point" tabindex="-1" in:comes out:goes>
 <p class="made">{day}{item.agent_name ? ` · ${item.agent_name}` : ''} · <button class="link press-tint" type="button" data-opener={opener} aria-label={[place, item.agent_name, day].filter(Boolean).join(', ')} aria-disabled={opening !== null} onclick={(event) => onopen(event)}>{place}</button>{#if item.point !== null && (item.points ?? 1) > 1}{' '}· point {num(item.point)} of {num(item.points!)}{/if}{@render busy(opener)}</p>
 {@render problem(opener)}
 {#if item.private}<p class="muted">Open it to read it.</p>
 {:else if list === 'sorted'}
  <p class:muted={!item.went_wrong}>{wentWrongText(item)}</p>
  <dl>{#each factsOf(item) as fact, row (fact.label)}{@const folds = fact.lines.length > FIRST + 1}<div><dt>{fact.label}</dt><dd>{#each folds && !all ? fact.lines.slice(0, FIRST) : fact.lines as { text, opens }, index (index)}{@const link = `${opener}/${row}.${index}`}<div class="name" class:opens transition:clipFade>{#if opens}<button class="link press-tint" type="button" data-opener={link} aria-disabled={opening !== null} onclick={(event) => onopen(event, opens)}>{text}</button>{@render busy(link)}{@render problem(link)}{:else}{text}{/if}</div>{/each}{#if folds}<button class="link press-tint" type="button" onclick={() => (all = !all)}>{all ? 'Show fewer' : `Show all ${num(fact.lines.length)}`}</button>{/if}</dd></div>{/each}</dl>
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
 .name + :is(.name,button){margin-top:var(--space-1)} .busy{color:var(--text-secondary)}
 /* Links on lines this close share the space between them, so no tap area reaches onto the next one. A finger needs a whole one each, so there the lines move apart. */
 dl :global(button.link)::after{height:calc(1lh + var(--space-1))}
 @media (pointer:coarse){
  dl :global(button.link)::after{height:var(--touch-target)}
  .opens + :is(.opens,button){margin-top:calc(var(--touch-target) - 1lh)}
  dl > div:has(dd > :is(.opens,button):last-child) + div:has(.opens) > *{margin-top:calc(var(--touch-target) - 1lh - var(--space-1))}
 }
</style>
