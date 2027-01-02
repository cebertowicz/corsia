"""The read-only tool exposes the approved-version lookup."""

import json

import pytest

from tools.approval_record import ApprovalRecordTool
from tests.test_shared_document_ownership import ownership_scope as ownership_scope


@pytest.mark.asyncio
async def test_read_mode_and_validation(isolated_db):
    tool = ApprovalRecordTool()
    named = {"mode": "read", "integration": "github", "type": "pull_request", "external_id": "1"}
    assert tool.validate_params(named) == []
    assert tool.validate_params({**named, "mode": "record"})
    for missing in named:
        assert tool.validate_params({key: value for key, value in named.items() if key != missing})
    assert await tool.execute() == 'Only mode "read" is available.'
    assert await tool.execute(mode="read", integration="github") == (
        "integration, type, and external_id are required strings."
    )
    from infra.database import get_db
    from tests.registry_helpers import make_thread
    db = get_db()
    try:
        thread = make_thread(db, prefix="approval-tool")
        db.commit()
    finally:
        db.close()
    result = json.loads(await tool.execute(mode="read", integration="github", type="pull_request", external_id="unknown", _thread_id=thread))
    assert result == {"read_status": "not registered", "tie_status": None, "owning_node": None, "artifacts": [], "withheld": 0}


@pytest.mark.asyncio
async def test_script_channel_scopes_approved_documents(ownership_scope, monkeypatch):
    import asyncio
    from automation.script_tool_channel import _serve
    from plans import service as plans_service
    from plans.approval_records import record_approval
    from registry import service
    from test_script_github_proxy import Writer
    from tests.registry_helpers import make_thread
    from tests.test_plan_linked_node_for_artifact import PR, _active_task, _registered_from
    from tools import sandbox_config
    from tools.registry import ToolRegistry

    scope = ownership_scope
    db = scope['db']
    beta = scope['workspace'] / 'projects' / 'beta'
    beta.mkdir(parents=True)
    db.execute("INSERT INTO projects (id,name,path,status,created_at,updated_at) VALUES (?,?,?,?,?,?)",
               ('project-beta', 'Beta', 'workspace://workspace-stable-id/projects/beta', 'active', 't', 't'))
    outsider = make_thread(db, project_id='project-beta', prefix='outside')
    path = scope['root'] / '.threads' / scope['owner'] / 'review.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('approved')
    service.register_write_strict(scope['owner'], str(path), db=db)
    artifact = service.find_file_identity(str(path), db=db)
    db.commit()
    plan = plans_service.ensure_plan('thread', scope['owner'], db=db)
    node = _active_task(db, plan.id, 'Review work')
    _registered_from(db, scope['owner'], plan.id, node.id)
    record_approval(db, artifact_id=artifact['id'], node_id=node.id, source='bar', source_id='hold',
                    copy_path="no-copy", doc_sha256='a' * 64, images=[])
    db.commit()
    monkeypatch.setattr(sandbox_config, 'is_path_allowed', lambda *args, **kwargs: True)
    registry = ToolRegistry()
    registry.register(ApprovalRecordTool())

    async def call(thread):
        reader = asyncio.StreamReader()
        reader.feed_data(json.dumps({'name': 'approval_record', 'arguments': {
            'mode': 'read', 'integration': PR[0], 'type': PR[1], 'external_id': PR[2],
        }}).encode() + b'\n')
        reader.feed_eof()
        writer = Writer()
        await _serve(reader, writer, thread_id=thread, registry=registry)
        response = json.loads(bytes(writer.data[8:]))
        assert response['code'] == 0
        return json.loads(response['stdout'])

    whole = await call(scope['other'])
    assert (len(whole['artifacts']), whole['withheld']) == (1, 0)
    hidden = await call(outsider)
    assert hidden['artifacts'] == []
    assert hidden['tie_status'] == 'tied'  # withheld documents never read as "none tied"
    assert hidden['withheld'] == 1
    assert 'review.md' not in json.dumps(hidden) and artifact['id'] not in json.dumps(hidden)

    # Part of the set withheld: the caller learns how many, and nothing else about them.
    second = path.with_name('second.md')
    second.write_text('approved too')
    service.register_write_strict(scope['owner'], str(second), db=db)
    other = service.find_file_identity(str(second), db=db)
    record_approval(db, artifact_id=other['id'], node_id=node.id, source='bar', source_id='hold-2',
                    copy_path="no-copy", doc_sha256='b' * 64, images=[])
    db.commit()
    from tools import filesystem_gate
    real = filesystem_gate.resolve_path

    def refusing(error):
        def resolve(target, *args, **kwargs):
            if str(target).endswith('second.md'):
                raise error
            return real(target, *args, **kwargs)
        return resolve

    for error in (PermissionError('no'), FileNotFoundError('absent here')):
        monkeypatch.setattr(filesystem_gate, 'resolve_path', refusing(error))
        partial = await call(scope['other'])
        assert [item['artifact_id'] for item in partial['artifacts']] == [artifact['id']]
        assert (partial['tie_status'], partial['withheld']) == ('tied', 1)
        assert 'second.md' not in json.dumps(partial) and other['id'] not in json.dumps(partial)

    # Any other failure keeps the one failed shape, never a partial or empty set.
    monkeypatch.setattr(filesystem_gate, 'resolve_path', refusing(RuntimeError('database gone')))
    assert await call(scope['other']) == {
        'read_status': 'lookup failed', 'tie_status': None, 'owning_node': None,
        'artifacts': [], 'withheld': 0}
