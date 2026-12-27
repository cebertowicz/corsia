<script lang="ts">
	import { setContext, untrack } from 'svelte';
	import { REVIEW_ANSWERED, REVIEW_REPLIES } from '$lib/reviewBarState.svelte';
	import { EMAIL_DRAFT_SETTLED } from '$lib/emailDraft';
	import ActivityFallback from './ActivityFallback.svelte';
	import UnopenableDocument from './UnopenableDocument.svelte';
	import { openActivityBrowser, openActivityDocument } from './activityDocumentOpen';
	import { Button } from '$lib/components/ui';
	import { keepInView } from '$lib/actions/keepInView';
	import ErrorReference from '$lib/components/ui/ErrorReference.svelte';
	import { ANCHOR_MOVED } from '$lib/components/ui/Popover.svelte';
	import ArtifactLeaf from '$lib/components/ArtifactLeaf.svelte';
	import ReviewBarShell, { ASKER_AT_REST } from '$lib/components/ReviewBarShell.svelte';
	import ActivityKindPanel from './ActivityKindPanel.svelte';
	import ActivityApprovalPanel from './ActivityApprovalPanel.svelte';
	import ActivityDocumentBar from './ActivityDocumentBar.svelte';
	import { selectingKeepsChoice } from './optionPress';
	import { createDecisionChoice } from './decisionChoice.svelte';
	import { createReplyPlace } from './replyPlace.svelte';
	import { hasUnsentComment } from './itemThreads';
	import ItemComments from './ItemComments.svelte';
	import { isPickAny, OTHER_OPTION_ID, type DecisionDetail } from '$lib/api/attentionQueue';
	import type { ActivityQueueItem } from '$lib/api/activityQueue';
	import { docComments, commentLoads } from '$lib/stores/docComments';
	import { threadWorkspaces } from '$lib/stores/artifactWorkspace';
	import { connectionState } from '$lib/stores/connection';
	import { unreadReplyCount } from '$lib/docUnread';
	import type { HeldVerb } from '$lib/api/heldReplies';
	import { newMutationId, sendAnswer } from '$lib/stores/attentionAnswer.svelte';
	import {
		agentsLabel, answeredReceipt, decisionOf, documentDetailOf, documentOf, heldOf, recommendedOptionId, reviewOf, taskOf, taskSteps,
		type DecisionDraft, type DocumentLookup,
	} from './activityItems';
	import {
		answerPressed, decideHeldPress, emitActed, keepingFocus, markDocumentsReadPress, markTaskDonePress,
		wontDoTaskPress, SUCCEEDED, type PressAction, type Pressed,
	} from './activityPress';

	/**
	 * The open item, in the pane the chat uses for documents. A document opens in Activity's own workspace (never a
	 * chat's), read for the chat it came from; every other kind gets the same frame. Each control settles the item
	 * through the call its own surface already uses; the list then re-reads, and the item leaves only when the server
	 * stops returning it. Every outcome of a press is reported here; nothing here writes the attention queue's state.
	 */
	let { item, workspaceKey, phone = false, onScreen = true, draft, onDraft, onClearDraft, noLonger = false, stale = false, allRead = false, closed = false, surface = 'activity', onActed, onKeep, onRead = () => {}, onOpenChat }: {
		item: ActivityQueueItem;
		workspaceKey: string;
		phone?: boolean;
		/** Off while a phone shows the list: the item's browser and its half-typed comment wait until the person opens it. */
		onScreen?: boolean;
		draft?: DecisionDraft;
		/** The choice to keep, or undefined to keep none. */
		onDraft: (draft: DecisionDraft | undefined, key: string) => void;
		onClearDraft: (key: string) => void;
		noLonger?: boolean;
		stale?: boolean;
		/** The open document's replies were all read while it stayed open (elsewhere, or by Mark all read). */
		allRead?: boolean;
		/** The item had already closed when it was opened: it shows as it was, with nothing to act on it with. */
		closed?: boolean;
		/** Where this pane is shown, so an act beside a chat (`lane`) is counted apart from one in Activity. */
		surface?: 'activity' | 'lane';
		/** Re-read the queue after an act landed. */
		onActed: () => Promise<void> | void;
		/** Keep the item open until the person moves on: the server let it go without doing what was pressed, or a comment on it is written and not sent. */
		onKeep: () => void;
		/** An answer to a comment on the item was read. */
		onRead?: () => Promise<void> | void;
		onOpenChat: (threadId: string) => void;
	} = $props();

	// Every band here, the document's own review band included, names the agent asking at rest.
	setContext(ASKER_AT_REST, true);
	setContext(REVIEW_ANSWERED, () => void onActed());
	setContext(EMAIL_DRAFT_SETTLED, untrack(() => item.kind === 'draft') ? () => void onActed() : undefined);

	const decision = $derived(decisionOf(item));
	const held = $derived(heldOf(item));
	const task = $derived(taskOf(item));
	const document = $derived(documentDetailOf(item));
	const doc = $derived(documentOf(item));
	const sourceThread = $derived(item.source.thread_id);
	const browserThread = untrack(() => task?.browser_thread_id ?? null);
	$effect(() => { if (browserThread && onScreen) openActivityBrowser(workspaceKey, browserThread); });
	// The browser shows while its tab is open here, even with no page in it yet, as in a chat; closing the tab
	// (tab strip or phone sheet) returns to the task.
	const browserShown = $derived(!!browserThread && onScreen
		&& ($threadWorkspaces[workspaceKey]?.tabs ?? []).some((tab) => tab.kind === 'browser' && tab.threadId === browserThread));
	// What this pane was opened on, read once: an answer can land after the person moved on, when the prop is another's.
	const { key: ownKey, source: { thread_id: documentThread } } = untrack(() => item);
	const who = $derived({ name: item.source.thread_label, id: item.source.thread_id ?? item.key });

	let sending = $state(false);
	let acting = $state<PressAction | null>(null); // the press now running: only its own button shows pending
	const offline = $derived($connectionState !== 'connected');
	let failure = $state<{ text: string; reference?: string; retry: PressAction | null; final: boolean } | null>(null);
	/** The decision answer's retry key: kept across Try again so a retry can't answer twice. */
	let answerMutation: string | null = null;

	const choice = untrack(() => createDecisionChoice(draft, (next) => onDraft(next, ownKey)));
	let fieldFocused = $state(false);
	const rationaleOptionId = $derived(recommendedOptionId(decision));
	let lookup = $state<DocumentLookup | { status: 'resolving' } | null>(null);

	// A document item opens in Activity's workspace as its only tab; the item it replaces is closed through the
	// ordinary close (which saves a pending edit and sends the open comment batch).
	// Primitive inputs only: a re-read hands over new item objects, and the document must not reopen for that.
	const docArtifactId = $derived(doc?.artifactId ?? null);
	const docPath = $derived(doc?.path);
	// A document row lands on its newest unread reply. Fixed when the pane opens: an approved review that stays open as
	// its document must not land again.
	const landsOnReplies = untrack(() => item.kind === 'document');
	const replyThread = untrack(() => doc?.commentId);
	$effect(() => {
		if (browserThread) return;
		return openActivityDocument(
			workspaceKey, docArtifactId, documentThread, landsOnReplies, replyThread,
			(value) => { lookup = value; }, docPath,
		);
	});

	/**
	 * Runs one press: busy while it runs, then the list re-reads, or the reason shows under the buttons. A refusal
	 * re-reads too, since the item changed or left; one that left stays open here until the person moves on. The last
	 * press's line stays while the next runs (Try again included), so the band never shrinks and grows under the buttons.
	 */
	const press = keepingFocus(async (action: PressAction, verb: string, run: () => Promise<Pressed>) => {
		if (sending) return;
		sending = true;
		acting = action;
		let pressed: Pressed;
		try {
			pressed = await run();
		} catch {
			pressed = { outcome: 'failed', text: `Couldn’t ${verb}. Try again.` };
		}
		emitActed(surface, item.kind, action, pressed.outcome, pressed.outcome === 'refused' ? pressed.reason : undefined);
		try {
			if (pressed.outcome === 'failed') {
				failure = { text: pressed.text, reference: pressed.reference, retry: action, final: false };
				return;
			}
			if (pressed.outcome === 'refused') {
				failure = pressed.text ? { text: pressed.text, retry: null, final: pressed.final ?? false } : null;
				if (pressed.final) onKeep();
			}
			if (pressed.outcome === 'succeeded') keepForComment();
			await onActed();
			if (pressed.outcome === 'succeeded') failure = null;
		} finally {
			sending = false;
		}
	});

	/** This pane's press settled the item while a comment on it was still unsent, so the pane stays for the comment. */
	let settledHere = $state(false);
	function keepForComment() {
		if (settledHere || !hasUnsentComment(ownKey)) return;
		settledHere = true;
		onKeep();
	}
	// A line above the text moves the text with no scroll or resize, so a comment box open on it is told to follow.
	$effect(() => { void [noLonger, stale, settledHere]; window.dispatchEvent(new Event(ANCHOR_MOVED)); });

	function answer(d: DecisionDetail) {
		return press('answer', 'save your answer', async () => {
			answerMutation ??= newMutationId();
			const outcome = await sendAnswer(d, choice.body(d), answerMutation);
			if (outcome.status === 'ok') { keepForComment(); onClearDraft(ownKey); }
			if (outcome.status === 'ok' || outcome.status === 'gone') answerMutation = null;
			return answerPressed(outcome);
		});
	}

	const decide = (verb: HeldVerb) => verb === 'approve'
		? press('send', 'send this message', async () => (held ? decideHeldPress(held.id, verb) : SUCCEEDED))
		: press('dont_send', 'decline this message', async () => (held ? decideHeldPress(held.id, verb) : SUCCEEDED));
	// A task's two closes. Each names its own action, so a failure reads against the button that was pressed.
	const markTaskDone = () => press('done', 'mark this task done', async () => (task ? markTaskDonePress(task) : SUCCEEDED));
	const wontDo = () => press('wont_do', 'close this task', async () => (task ? wontDoTaskPress(task) : SUCCEEDED));
	/** Done marks the document read up to the latest reply its row showed; one that lands after stays unread. */
	function markDocumentRead() {
		if (!document) return;
		return press('done', 'mark these replies read', async () => markDocumentsReadPress(document));
	}

	const liveUnread = $derived(docArtifactId && $commentLoads[docArtifactId]?.state === 'ready' ? unreadReplyCount($docComments[docArtifactId] ?? []) : null);
	const replies = createReplyPlace({ server: () => document?.unread ?? reviewOf(item)?.unread_replies ?? 0, live: () => liveUnread, allRead: () => allRead });
	// A review with unread replies says where the person is in them beside its ask.
	setContext(REVIEW_REPLIES, () => (item.kind === 'review' || item.kind === 'draft' ? replies.count : ''));

	/** The button whose press failed reads Try again; after a refusal or a final outcome, every button keeps its name. */
	const RETRY = 'Try again', labelFor = (action: PressAction, label: string) => (failure?.retry === action ? RETRY : label);
	/** An item the server has let go can't be acted on again. */
	const settled = $derived(settledHere || (failure?.final ?? false));
	const fixed = $derived(sending || offline || closed || settledHere);
	const lookupFailed = $derived(lookup?.status === 'missing' || lookup?.status === 'failed');
</script>

{#snippet itemNotice()}
	{#if stale}<p class="no-longer" role="status">Showing last known items.</p>{/if}
	{#if noLonger || settledHere}<p class="no-longer" role="status">No longer waiting on you.</p>{/if}
{/snippet}

{#snippet documentNotice()}
	{@render itemNotice()}
	{#if document}
		<ActivityDocumentBar who={agentsLabel(document.agents)} label={replies.lines.bar} busy={sending}>
			{#snippet action()}{#if !replies.read}<Button size="sm" variant="primary" loading={sending} onclick={() => void markDocumentRead()}>{labelFor('done', 'Done')}</Button>{/if}{/snippet}
			{#snippet problem()}{#if failure}{#key failure}<p class="act-failure" class:past={sending} role="alert">{failure.text}</p>{/key}{/if}{/snippet}
		</ActivityDocumentBar>
	{/if}
{/snippet}

{#snippet failureLine()}
	<!-- One flex item, so the reference sits under its line on the band's wrapping row, not beside the buttons. It grows in, so the band never jumps up over what the person is reading. The row stays across a retry, its line greyed while the retry runs; each new outcome's line is a new alert, so a second failure is announced and seen too. The reference's room is kept whether or not this outcome has one, so a retry that ends another way leaves the band's height, and the buttons, where they were. -->
	{#if failure}<div class="act-failure-row"><div class="act-failure-in">{#key failure}<p class="act-failure" class:past={sending} role="alert">{failure.text}</p>{/key}<ErrorReference reference={failure.reference} space /></div></div>
	{:else if held?.error}<!-- Why the last Send didn't go, shown here until the next press. --><div class="act-failure-row"><div class="act-failure-in"><p class="act-failure">{held.error}</p>{#if held.error_ref}<ErrorReference reference={held.error_ref} />{/if}</div></div>{/if}
{/snippet}

<!-- The task's instructions and its Done: one set, whether the task shows alone or beside its browser. -->
{#snippet taskInstructions(description: string)}
	{@const steps = taskSteps(description)}
	{#key description}{#if steps.kind === 'text'}<p class="body pre">{steps.text}</p>
	{:else}<svelte:element this={steps.kind === 'numbered' ? 'ol' : 'ul'} class="body steps" start={steps.kind === 'numbered' ? steps.start : undefined}>{#each steps.items as step, i (i)}<li>{step}</li>{/each}</svelte:element>{/if}{/key}
{/snippet}

<!-- With a browser the bar sits in the flow under it, its steps collapsed into the bar, and its line names the task (nothing else on a phone does while the steps are folded); alone, it docks to the canvas's bottom edge under the task's own title. -->
{#snippet taskBand(browser: boolean)}
	<ReviewBarShell view="ask" {who} full={browser ? item.title : 'A step only you can do'} askLabel="Task for you" detailsLabel="steps" docked shortStatus={!browser} placement={browser ? 'inline' : 'dock'} busy={sending} details={browser && task?.description ? stepsDetails : undefined}>
		{#snippet actions()}
			{#if offline}<p class="act-failure-row above offline-notice" role="status">Closing this task is paused until this reconnects.</p>{/if}<div class="rb-actions closes">
				<Button size="sm" variant="ghost" loading={sending && acting === 'wont_do'} disabled={sending || settled || offline} onclick={() => void wontDo()}><span class="close-label" data-widest={RETRY}><span>{labelFor('wont_do', 'Won’t do')}</span></span></Button>
				<Button size="sm" variant="primary" loading={sending && acting === 'done'} disabled={sending || settled || offline} onclick={() => void markTaskDone()}><span class="close-label" data-widest={RETRY}><span>{labelFor('done', 'Done')}</span></span></Button>
			</div>
			{@render failureLine()}
		{/snippet}
	</ReviewBarShell>
{/snippet}

<!-- Beside the browser the steps collapse into the bar under it, so nothing of the task sits above the browser. -->
{#snippet stepsDetails()}
	{#if task?.description}{@render taskInstructions(task.description)}{/if}
{/snippet}
{#snippet taskBottom()}{@render taskBand(true)}{/snippet}

{#if browserShown}
	<div class="doc-pane"><ArtifactLeaf threadId={workspaceKey} notice={noLonger || stale || settledHere ? itemNotice : undefined} bottom={task && !settledHere ? taskBottom : undefined} collapsible={false} mode={phone ? 'compact' : 'expanded'} /></div>
{:else if doc}
	{#if lookupFailed}
		<ActivityKindPanel notice={noLonger || stale ? itemNotice : undefined} label={item.title}>
			{#snippet body()}
				<UnopenableDocument failed={lookup?.status === 'failed'} thread={sourceThread} threadLabel={item.source.thread_label} {onOpenChat} />
			{/snippet}
		</ActivityKindPanel>
	{:else if lookup?.status !== 'found'}
		<div class="doc-pane" aria-busy="true"></div>
	{:else}
		<div class="doc-pane">
			<ArtifactLeaf threadId={workspaceKey} targetThreadId={documentThread} notice={document || noLonger || stale ? documentNotice : undefined} protectReplyLanding={landsOnReplies} collapsible={false} mode={phone ? 'compact' : 'expanded'} />
		</div>
	{/if}
{:else if decision}
	<ActivityKindPanel notice={noLonger || stale ? itemNotice : undefined} label="Decision">
		{#snippet body()}
			<ItemComments item={item.key} threadId={sourceThread} {onScreen} {onRead}>
				{#key decision.title}<h1 class="dh" tabindex="-1">{decision.title}</h1>{/key}
				{#if !decision.source.parent_reviewed}<p class="dctx">Raised directly — no parent review.</p>{/if}
				{#if decision.context}{#key decision.context}<p class="dctx">{decision.context}</p>{/key}{/if}
				{#if decision.tradeoff}{#key decision.tradeoff}<p class="dctx">{decision.tradeoff}</p>{/key}{/if}
				{#if !rationaleOptionId && decision.rationale}{#key decision.rationale}<dl class="decision-reason"><div><dt>Why</dt><dd>{decision.rationale}</dd></div></dl>{/key}{/if}
				<fieldset class="options" aria-label={isPickAny(decision) ? 'Choose any' : 'Choose one'} use:selectingKeepsChoice={{ remember: choice.remember }}>
					{#each decision.options as option (option.id)}
						{@const recommended = Array.isArray(decision.recommendation) ? decision.recommendation.includes(option.id) : decision.recommendation === option.id}
						{@const rationaleId = option.id === rationaleOptionId && decision.rationale ? `decision-${decision.id}-${option.id}-rationale` : undefined}
						<label class="opt">
							{#if isPickAny(decision)}
								<input type="checkbox" checked={choice.picked.includes(option.id)} aria-describedby={rationaleId} onchange={() => choice.toggle(option.id)} disabled={fixed} />
							{:else}
								<input type="radio" name="decision-{decision.id}" value={option.id} checked={choice.selected === option.id} aria-describedby={rationaleId} onchange={() => choice.select(option.id)} disabled={fixed} />
							{/if}
							{#key `${option.label}\n${option.detail}\n${recommended}\n${rationaleId && decision.rationale}`}<span><b>{option.label}</b>{#if recommended} <em>Recommended</em>{/if}{#if option.detail}<span class="opt-detail">{option.detail}</span>{/if}{#if rationaleId}<span class="option-rationale" id={rationaleId}><span>Why</span>{decision.rationale}</span>{/if}</span>{/key}
						</label>
					{/each}
					{#if decision.other_enabled && !isPickAny(decision)}
						<label class="opt">
							<input type="radio" name="decision-{decision.id}" value={OTHER_OPTION_ID} checked={choice.selected === OTHER_OPTION_ID} onchange={() => choice.select(OTHER_OPTION_ID)} disabled={fixed} />
							<span><b>Something else</b></span>
						</label>
					{/if}
					{#if decision.other_enabled && (choice.selected === OTHER_OPTION_ID || isPickAny(decision))}
						<textarea class="other" rows="3" use:keepInView={{ enabled: fieldFocused }} onfocus={() => { fieldFocused = true; }} onblur={() => { fieldFocused = false; }} bind:value={() => choice.other, choice.write} disabled={fixed}
							placeholder={isPickAny(decision) ? 'Add a note (optional)' : 'Say what you want instead'}
							aria-label={isPickAny(decision) ? 'Note' : 'Your answer'}></textarea>
					{/if}
				</fieldset>
			</ItemComments>
		{/snippet}
		{#snippet band()}
			<!-- Answered here with a comment still unsent, the pane stays for the comment and the band says what was answered. -->
			{#if !closed}<ReviewBarShell view={settledHere ? 'receipt' : 'ask'} receipt={answeredReceipt(decision, { selected: choice.selected, picked: [...choice.picked], other: choice.other })} {who} full="Waiting for your answer" askLabel="Decision" docked shortStatus busy={sending}>
				{#snippet actions()}
					<div class="rb-actions">
						<Button size="sm" variant="primary" loading={sending} disabled={!choice.ready(decision) || settled || offline} onclick={() => void answer(decision)}>{labelFor('answer', 'Answer')}</Button>
					</div>
					{@render failureLine()}
					{#if offline}<p class="act-failure-row offline-notice" role="status">Answering is paused until this reconnects.</p>{/if}
				{/snippet}
			</ReviewBarShell>{/if}
		{/snippet}
	</ActivityKindPanel>
{:else if task}
	<ActivityKindPanel notice={noLonger || stale || settledHere ? itemNotice : undefined} label="Task">
		{#snippet body()}
			<ItemComments item={item.key} threadId={sourceThread} {onScreen} {onRead}>
				{#key item.title}<h1 class="dh" tabindex="-1">{item.title}</h1>{/key}
				{#if task.description}{@render taskInstructions(task.description)}{/if}
			</ItemComments>
		{/snippet}
		{#snippet band()}
			{#if !closed && !settledHere}{@render taskBand(false)}{/if}
		{/snippet}
	</ActivityKindPanel>
{:else if item.kind === 'approval'}
	<ActivityApprovalPanel {item} {press} {sending} {settled} {offline} failure={sending ? undefined : failure?.text} {noLonger} notice={noLonger || stale ? itemNotice : undefined} />
{:else if held}
	<ActivityKindPanel notice={noLonger || stale ? itemNotice : undefined} label="Message">
		{#snippet body()}
			<h1 class="dh" tabindex="-1">{item.title}</h1>
			<p class="dctx">To: {held.provider ? `${held.recipient} on ${held.provider}` : held.recipient}</p>
			<blockquote class="pre">{held.text}</blockquote>
		{/snippet}
		{#snippet band()}
			<ReviewBarShell view="ask" {who} full="Waiting for your yes before it’s sent" askLabel="Message waiting for your yes" docked shortStatus busy={sending}>
				{#snippet actions()}
					<div class="rb-actions">
						<Button size="sm" variant="ghost" disabled={sending || settled || offline} onclick={() => void decide('decline')}>{labelFor('dont_send', 'Don’t send')}</Button>
						<Button size="sm" variant="primary" loading={sending} disabled={settled || offline} onclick={() => void decide('approve')}>{labelFor('send', 'Send')}</Button>
					</div>
					{@render failureLine()}
					{#if offline}<p class="act-failure-row offline-notice" role="status">Sending and declining are paused until this reconnects.</p>{/if}
				{/snippet}
			</ReviewBarShell>
		{/snippet}
	</ActivityKindPanel>
{:else}
	<ActivityKindPanel notice={noLonger || stale ? itemNotice : undefined} label={item.title}>
		{#snippet body()}
			<ActivityFallback {item} {offline} {onActed} {onOpenChat} />
		{/snippet}
	</ActivityKindPanel>
{/if}

<style>
	.no-longer { margin: 0; padding: var(--space-2) var(--space-5); color: var(--text-secondary); font-size: var(--text-subhead); }
	.doc-pane { position: relative; height: 100%; display: flex; flex-direction: column; min-width: 0; min-height: 0; --comment-jump-margin: var(--space-8); }
	/* The document bar is in the leaf's notice slot, just below its tab strip. */
	/* The document's bar: who replied, then where the person is in the replies with Done on the same line. Done's
	   place keeps its height once the replies are read, so the document does not jump. */
	.dh { margin: 0 0 var(--space-3); font-size: var(--text-title3); line-height: 1.35; color: var(--text-primary); } .dh:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-xs); }
	/* Every kind's body reads at the document body's size and spacing (cm/theme.ts: 15px = --text-body; --text-input on a phone). */
	.dctx, .body, blockquote, .opt { font-size: var(--text-body); line-height: var(--lh-relaxed); }
	:global(.activity.phone) :is(.dctx, .body, blockquote, .opt) { font-size: var(--text-input); }
	.dctx { margin: 0 0 var(--space-3); color: var(--text-secondary); }
	.body { margin: 0 0 var(--space-3); color: var(--text-primary); }
	.steps { padding-left: var(--space-5); }
	.steps li + li { margin-top: var(--space-1); }
	.pre { white-space: pre-wrap; }
	blockquote {
		margin: var(--space-4) 0; padding: 0 0 0 var(--space-4); border-left: 1px solid var(--border-subtle);
		color: var(--text-primary);
	}
	.options { margin: var(--space-3) 0 0; padding: 0; border: 0; }
	.opt { display: flex; gap: var(--space-3); padding: var(--space-3) 0; cursor: pointer; }
	.opt input { flex: none; margin: var(--space-px-2) 0 0; accent-color: var(--accent); }
	.opt b { font-weight: var(--fw-semibold); color: var(--text-primary); }
	.opt em { margin-left: var(--space-2); font-style: normal; color: var(--accent-text); font-size: var(--text-footnote); }
	.opt-detail { display: block; margin-top: var(--space-1); color: var(--text-secondary); }
	.option-rationale { display: flex; gap: var(--space-1); margin: 0; color: var(--text-secondary); font-size: var(--text-footnote); line-height: var(--lh-snug); }
	.option-rationale span { flex: none; color: var(--text-tertiary); font-weight: var(--fw-semibold); }
	.decision-reason { display: grid; gap: var(--space-2); margin: 0; }
	.decision-reason div { padding: var(--space-2) var(--space-3); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-secondary); }
	.decision-reason dt { margin-bottom: var(--space-1); color: var(--text-tertiary); font-size: var(--text-footnote); font-weight: var(--fw-semibold); }
	.decision-reason dd { margin: 0; color: var(--text-secondary); font-size: var(--text-footnote); line-height: var(--lh-normal); }
	.other {
		width: 100%; box-sizing: border-box; margin-top: var(--space-1); padding: var(--space-2); border: 1px solid var(--border-subtle);
		border-radius: var(--radius-sm); background: var(--bg-primary); color: var(--text-primary); font: inherit; font-size: var(--text-subhead); resize: vertical;
	}
	.act-failure-row { flex: 1 0 100%; order: 10; text-align: right; } /* Above the closes: the band hangs from its bottom edge, so a line below them would drop both as it leaves, and stacked, Won't do would land where Done was. */ .act-failure-row.above { order: 0; }
	/* The line's height grows from nothing (through the grid row, clipped only while it moves); its margin cancels the band's row gap until it has height. */
	div.act-failure-row { display: grid; grid-template-rows: 1fr; animation: act-grow var(--dur-standard) var(--ease-entrance) backwards; } .act-failure-in { min-height: 0; animation: act-clip var(--dur-standard) step-end; }
	@keyframes act-grow { from { grid-template-rows: 0fr; margin-top: calc(var(--space-1) * -1); opacity: 0; } }
	@keyframes act-clip { from, to { overflow: hidden; } }
	/* A task's two closes have different outcomes, so with any pointer they sit two targets apart: further than either close is wide, whichever label each shows (Won’t do, Done, Try again). Where the pane has no room for that they stack. On touch each is 44px tall and wider than that, so its tap area is its own box. Each close is as wide as the wider of its own name and Try again, at rest too, so a failed press renames it in place: neither close moves, and the row wraps at the same pane width in every state. */
	:global(.rb-dock) .rb-actions.closes { column-gap: calc(2 * var(--touch-target)); } .close-label { display: inline-grid; justify-items: center; } .close-label > span, .close-label::after { grid-area: 1 / 1; } .close-label::after { content: attr(data-widest); visibility: hidden; }
	@media (any-pointer: coarse), (max-width: 48rem) { :global(.rb-dock) .rb-actions.closes :global(.btn::after) { left: 0; right: 0; } }
	/* A pressed close keeps its size while it is pending, so nothing beside it moves: the spinner stands in for the label, at the button's centre, at once (the button's own fade would show the label through it). */ .rb-actions.closes :global(.btn.loading) { -webkit-text-fill-color: transparent; transition: none; } .rb-actions.closes :global(.btn.loading .spinner) { position: absolute; }
	.offline-notice, .act-failure { margin: 0; font-size: var(--text-footnote); } .offline-notice, .act-failure.past { color: var(--text-secondary); } .act-failure { color: var(--red-text); }
</style>
