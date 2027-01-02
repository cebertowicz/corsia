/** What "Mistakes you corrected" reads, and the words it says for each part. */
import { shortenMiddle } from '$lib/browserSaveOfferText';

export type ListId = 'waiting' | 'sorted' | 'set_aside';
/** The parts of a period's list, in the order they are shown. */
export const BUCKETS: { id: ListId; label: string }[] = [{ id: 'sorted', label: 'Sorted' }, { id: 'waiting', label: 'Waiting for its agent' }, { id: 'set_aside', label: 'Set aside' }];

export type Counts = {
	/** The earliest retained correction in the selected scope. */
	since: string | null;
	waiting: number;
	sorted_points: number;
	sorted_corrections: number;
	set_aside: number;
	/** Whether any correction is recorded here at all, asked about or not. */
	any_recorded: boolean;
};

export type Source = {
	kind: 'message' | 'chat_comment' | 'doc_comment' | 'decision_answer';
	thread_id?: string | null; message_id?: string | null; seq?: number | null;
	artifact_id?: string | null; external_id?: string | null; path?: string | null; title?: string | null; comment_id?: string | null;
};
export type About = {
	task_id: string; title: string | null; step_id: string | null; step_title: string | null; private?: boolean;
	/** The chat whose plan shows it, its row there, and the step a subagent's plan hangs under, which is what that plan shows. Null when nothing can be opened. */
	plan_target?: { thread_id: string; node_id: string; step_id: string | null; step_title?: string | null } | null;
};
/** What a name under a point opens. */
export type Opens = { kind: 'task'; thread: string; node: string; step: string | null } | { kind: 'file'; path: string };
/** One line beside a label, a link when it opens something. */
export type Line = { text: string; opens?: Opens };
export type Ended = 'fixed' | 'instruction' | 'watch' | 'lesson' | 'workflow' | 'dropped';
type CorrectionFile = { path: string | null; name: string | null; private?: boolean; outside_project?: boolean };

/** One listed point. A private one carries only what the first line needs. */
export type Point = {
	subject_key: string;
	/** Null while it waits: how many points a correction makes is known only once its agent sorts it. */
	point: number | null;
	/** How many points its correction has, set-aside ones included. Null while it waits. */
	points?: number | null;
	made_at: string; agent_id: string; private: boolean;
	/** Null on a private one made in an ordinary chat, whose name its model may have written from what was said there. */
	agent_name: string | null;
	/** A private one's has the kind and the ids that open it, and no path or title. */
	source?: Source;
	/** Null when it was sorted before CORSIA recorded it, or when the person stated a rule and its agent recorded no mistake. */
	went_wrong?: string | null;
	/** Empty: the agent could not tell. Null: sorted before CORSIA recorded it. */
	about?: About[] | null;
	/** `name` is the file's own name, which every skill shares, so `path` is what is shown. A private one has neither. `outside_project`: its agent's chat may not show it. */
	instruction_file?: CorrectionFile | null;
	outcome?: Ended | null;
	/** The file a workflow or lesson ending opens, when exactly one matches. Absent in Local only work. */
	ending_file?: CorrectionFile | null;
	/** Only on the rows of a period: which of the three counts its correction is listed under. */
	bucket?: ListId;
	/** Why the agent dropped it. */
	outcome_reason?: string | null;
};
export type Page = { items: Point[]; next_offset: number | null };

export const num = (value: number) => value.toLocaleString('en-US');
const corrections = (count: number) => `${num(count)} ${count === 1 ? 'correction' : 'corrections'}`;
const points = (count: number) => `${num(count)} ${count === 1 ? 'point' : 'points'}`;

export const keyOf = (item: Point) => `${item.subject_key}#${item.point ?? 0}`;

/** Each count that is above zero: the pressed words, then the rest of its sentence. */
export function countLines(counts: Counts): { id: ListId; total: number; count: string; rest: string }[] {
	const lines: { id: ListId; total: number; count: string; rest: string }[] = [
		{ id: 'waiting', total: counts.waiting, count: corrections(counts.waiting), rest: ` ${counts.waiting === 1 ? 'is' : 'are'} waiting for ${counts.waiting === 1 ? 'its' : 'their'} agent to work out what to change.` },
		{ id: 'sorted', total: counts.sorted_points, count: points(counts.sorted_points), rest: `, from ${corrections(counts.sorted_corrections)}, ${counts.sorted_points === 1 ? 'was' : 'were'} sorted.` },
		{ id: 'set_aside', total: counts.set_aside, count: points(counts.set_aside), rest: ` ${counts.set_aside === 1 ? 'was' : 'were'} set aside by ${counts.set_aside === 1 ? 'its' : 'their'} agent as not a correction: a new request, or a change of mind.` },
	];
	return lines.filter((line) => line.total > 0);
}

/** The longest a name is shown: three lines at most in a phone's column. A longer one gives way in the middle, so its end still tells it apart. */
const NAME = 60;
const named = (name: string) => shortenMiddle(name, NAME);

/** Where it was made, as the words that open it. */
export function placeOf(item: Point): string {
	const source = item.source;
	if (item.private) return 'in Local only work';
	if (!source) return 'in chat';
	if (source.kind === 'doc_comment') {
		const name = source.title || source.path?.split('/').pop();
		return name ? `on “${named(name)}”` : 'on a document';
	}
	if (source.kind === 'decision_answer') return source.title ? `on the decision “${named(source.title)}”` : 'on a decision';
	return source.kind === 'chat_comment' ? 'in a chat comment' : 'in chat';
}

const ENDED: Record<Exclude<Ended, 'dropped'>, string> = {
	fixed: 'Fixed.',
	instruction: 'Written into an instruction.',
	workflow: 'Written into a workflow.',
	lesson: 'Saved as a lesson.',
	watch: 'Watched for a repeat.',
};
function endedText(item: Point): string {
	if (!item.outcome) return 'Not recorded.';
	if (item.outcome === 'dropped') return item.outcome_reason ? `Dropped: ${item.outcome_reason}` : 'Dropped.';
	// A later version's ending, which this screen has no words for.
	return ENDED[item.outcome] ?? 'Another resolution.';
}

/** A workflow or lesson ending is a link when its row says which file to open. */
function endingLine(item: Point): Line {
	const file = item.outcome === 'workflow' || item.outcome === 'lesson' ? item.ending_file : null;
	const text = endedText(item);
	if (item.private || !file?.path || file.private) return { text };
	return { text, opens: fileLine(file).opens };
}

/** The sentence under a sorted point's first line. */
export function wentWrongText(item: Point): string {
	if (item.went_wrong) return `What went wrong: “${item.went_wrong}”`;
	return item.about ? 'You stated a rule. No mistake was recorded.' : 'What went wrong: not recorded';
}

const UNDER = 28;
/** A subagent's task opens as the step it was done under, so its line names the step too, and shortening never takes the words between them. */
function taskText(task: string, step: string | null | undefined): string {
	if (!step) return named(task);
	const under = `, under “${shortenMiddle(step, UNDER)}”`;
	return shortenMiddle(task, NAME - under.length) + under;
}

/** One line for each task. */
function aboutLines(about: About[]): Line[] {
	if (!about.length) return [{ text: 'not known' }];
	const shown = about.filter((task) => !task.private).map((task): Line => {
		const title = task.title ?? 'a task with no name';
		const at = task.plan_target;
		return {
			text: taskText(task.step_title ? `${title} (${task.step_title})` : title, at?.step_title),
			...(at ? { opens: { kind: 'task', thread: at.thread_id, node: at.node_id, step: at.step_id } } : {}),
		};
	});
	const hidden = about.length - shown.length;
	if (hidden) shown.push({ text: `${num(hidden)} ${hidden === 1 ? 'task' : 'tasks'} in Local only work` });
	return shown;
}

/** A file its agent's chat may not show is no link: the line says why. */
function fileLine(file: NonNullable<Point['instruction_file']>): Line {
	if (!file.path) return { text: 'a file in Local only work' };
	return file.outside_project ? { text: `${named(file.path)}, which this agent’s chat can’t open` } : { text: named(file.path), opens: { kind: 'file', path: file.path } };
}

/** The labelled lines under a sorted point. */
export function factsOf(item: Point): { label: string; lines: Line[] }[] {
	const file = item.instruction_file;
	return [
		...(item.about ? [{ label: 'About', lines: aboutLines(item.about) }] : []),
		...(file ? [{ label: 'Instruction written in', lines: [fileLine(file)] }] : []),
		{ label: 'Resolution', lines: [endingLine(item)] },
	];
}
