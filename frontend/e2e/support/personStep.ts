import { execFileSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');
const backendDir = path.join(repoRoot, 'backend');
const python = () => process.env.CORSIA_E2E_BACKEND_PYTHON ?? path.join(repoRoot, '.venv/bin/python');

/** Gives the person a step whose instructions are this document, through the plan service as the owning agent thread. */
export function addPersonStep(threadId: string, artifactId: string): void {
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (process.env.CORSIA_E2E_MOCK !== '1' || !state) throw new Error('The person-step fixture requires isolated E2E mock state');
	execFileSync(python(), ['-c', [
		'import sys, uuid',
		'from infra.database import get_db',
		'from plans import service',
		'from plans.boundary import PlanActor, mutate',
		'from infra.db_fts import _init_messages_fts',
		'from infra.input_admission import accept_thread_input',
		'thread, artifact = sys.argv[1:]',
		'db = get_db()',
		'user = db.execute("SELECT user_id FROM threads WHERE id=?", (thread,)).fetchone()["user_id"]',
		'intent = "Set up the workspace from the instructions."',
		'if db.execute("SELECT 1 FROM sqlite_master WHERE type=\'table\' AND name=\'messages_fts\'").fetchone() is None: _init_messages_fts(db)',
		'message_id, turn_id = uuid.uuid4().hex, uuid.uuid4().hex',
		'accept_thread_input(thread, role="user", content=intent, intent="apply_now", message_id=message_id, db=db)',
		'db.execute("UPDATE messages SET active_turn_id=? WHERE id=?", (turn_id, message_id))',
		'plan = service.ensure_plan("thread", thread, db=db)',
		'params = {"kind": "task", "title": "Set up the workspace", "acceptance_criteria": "It is ready.", "size": "unknown", "assignee": "user", "description": "Follow the document. Already tried: I opened the instructions.", "instructions_artifact_id": artifact, "intent": intent}',
		'mutate(plan.id, "add", params, actor=PlanActor(thread, user, None, turn_id=turn_id), provenance="e2e.person_step", mutation_id=uuid.uuid4().hex, db=db)',
		'db.commit()',
	].join('\n'), threadId, artifactId], {
		cwd: backendDir, encoding: 'utf8',
		env: { ...process.env, CORSIA_TEST_MODE: '1', CORSIA_STATE_DIR: state, CORSIA_WORKSPACE: process.env.CORSIA_E2E_WORKSPACE ?? '' },
	});
}

/** The agent answers every open comment thread on the document, which opens the document's own comment task. */
export function agentReplies(threadId: string, artifactId: string): void {
	const state = process.env.CORSIA_E2E_STATE_DIR;
	if (process.env.CORSIA_E2E_MOCK !== '1' || !state) throw new Error('The reply fixture requires isolated E2E mock state');
	execFileSync(python(), ['-c', [
		'import sys',
		'from doc_feedback_helpers import add_comment',
		'from infra.database import get_db, write_transaction',
		'from plans import person_comment_task',
		'thread, artifact = sys.argv[1:]',
		'db = get_db()',
		'roots = [row[0] for row in db.execute("SELECT id FROM doc_comments WHERE artifact_id=? AND parent_id IS NULL AND author_kind=\'user\'", (artifact,))]',
		'assert roots',
		'for root in roots: add_comment(db, artifact, author_id=thread, author="Agent", parent_id=root, body="Changed as you asked.")',
		'with write_transaction(db, scope="e2e_agent_replies") as connection: assert person_comment_task.reconcile(connection, artifact)',
	].join('\n'), threadId, artifactId], {
		cwd: backendDir, encoding: 'utf8',
		env: { ...process.env, PYTHONPATH: `${backendDir}:${path.join(backendDir, 'tests')}`, CORSIA_TEST_MODE: '1', CORSIA_ANALYTICS_DISABLE: '1', CORSIA_STATE_DIR: state, CORSIA_WORKSPACE: process.env.CORSIA_E2E_WORKSPACE ?? '' },
	});
}
