"""Keep marks and cleanup removal records."""

from registry.identity_bridge import OWNER_REGISTRATION_STATES

KEEP_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS file_keeps (
    path TEXT PRIMARY KEY,
    kept_at TEXT NOT NULL,
    kept_by_kind TEXT NOT NULL CHECK (kept_by_kind IN ('person','agent','shown')),
    kept_by_id TEXT,
    source TEXT NOT NULL CHECK (source IN ('manual','pane_open','message','comment','review','migrated_marker'))
);
CREATE TABLE IF NOT EXISTS file_keep_entry_facts (
    path TEXT PRIMARY KEY,
    root TEXT,
    in_work_area INTEGER NOT NULL,
    kept INTEGER NOT NULL,
    kept_at TEXT,
    source TEXT,
    newest REAL,
    computed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_keep_paths (
    path TEXT PRIMARY KEY,
    entry_path TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_file_keep_paths_entry ON file_keep_paths(entry_path);
CREATE TABLE IF NOT EXISTS file_keep_generation (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    value INTEGER NOT NULL
);
INSERT OR IGNORE INTO file_keep_generation(singleton,value) VALUES (1,0);
CREATE TABLE IF NOT EXISTS file_cleanup_rollout (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1),
    rolled_out_at TEXT NOT NULL
);
INSERT OR IGNORE INTO file_cleanup_rollout(singleton, rolled_out_at)
    VALUES (1, strftime('%Y-%m-%dT%H:%M:%fZ','now'));
CREATE TABLE IF NOT EXISTS file_removals (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    removed_at TEXT NOT NULL,
    owner_thread_id TEXT,
    is_folder INTEGER NOT NULL CHECK (is_folder IN (0,1)),
    artifact_id TEXT REFERENCES artifact_identities(id)
);
CREATE INDEX IF NOT EXISTS idx_file_removals_removed_at ON file_removals(removed_at);
CREATE TABLE IF NOT EXISTS file_removal_panes (
    removal_id INTEGER NOT NULL REFERENCES file_removals(id) ON DELETE CASCADE,
    thread_id TEXT NOT NULL,
    PRIMARY KEY (removal_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_file_removal_panes_thread ON file_removal_panes(thread_id, removal_id);
CREATE INDEX IF NOT EXISTS idx_artifact_identities_keep_path ON artifact_identities(path)
    WHERE state='active' AND path IS NOT NULL;
"""

def _drop_covering(source: str) -> str:
    """Indexed entry lookups for each path component plus one descendant range."""
    return f'''DELETE FROM file_keep_entry_facts WHERE path IN (
      WITH RECURSIVE prefixes(prefix, rest) AS (
        SELECT '', ltrim({source}, '/')
        UNION ALL
        SELECT prefix || '/' || CASE WHEN instr(rest, '/')=0 THEN rest
                                    ELSE substr(rest,1,instr(rest,'/')-1) END,
               CASE WHEN instr(rest, '/')=0 THEN '' ELSE substr(rest,instr(rest,'/')+1) END
          FROM prefixes WHERE rest <> ''
      ) SELECT prefix FROM prefixes WHERE prefix <> ''
    ) OR (path >= ({source}) || '/' AND path < ({source}) || '0')'''


# Every effect is in the source transaction. Recursive prefixes use the entry
# primary key. Pinning changes owner-active to owner-pinned without changing Keep.
_owner_states = ','.join(repr(state) for state in OWNER_REGISTRATION_STATES)
_old_owner = f"(OLD.retired_at IS NULL AND OLD.relationship_state IN ({_owner_states}))"
_new_owner = f"(NEW.retired_at IS NULL AND NEW.relationship_state IN ({_owner_states}))"
KEEP_INVALIDATION_TRIGGERS = ('''CREATE TRIGGER IF NOT EXISTS keep_facts_delete_paths
    AFTER DELETE ON file_keep_entry_facts BEGIN
      DELETE FROM file_keep_paths WHERE entry_path=OLD.path;
    END''',) + tuple(
    f'''CREATE TRIGGER IF NOT EXISTS keep_repo_{operation.split()[0].lower()}
        AFTER {operation} ON project_repo_policies
        {"WHEN OLD.project_id IS NOT NEW.project_id OR OLD.repo_name IS NOT NEW.repo_name OR OLD.repo_path IS NOT NEW.repo_path" if operation.startswith('UPDATE') else ''}
        BEGIN
          UPDATE file_keep_generation SET value=value+1 WHERE singleton=1;
          DELETE FROM file_keep_paths;
          DELETE FROM file_keep_entry_facts;
        END'''
    for operation in ('INSERT', 'UPDATE OF project_id, repo_name, repo_path', 'DELETE')
) + tuple(
    f'''CREATE TRIGGER IF NOT EXISTS keep_registration_{name}
        AFTER {operation} ON artifact_registrations {condition} BEGIN
          UPDATE file_keep_generation SET value=value+1 WHERE singleton=1;
          {_drop_covering(f'(SELECT path FROM artifact_identities WHERE id={row}.artifact_id)')};
          {(_drop_covering('(SELECT path FROM artifact_identities WHERE id=NEW.artifact_id)') + ';') if name == 'update' else ''}
        END'''
    for name, operation, row, condition in (
        ('insert', 'INSERT', 'NEW', ''),
        ('delete', 'DELETE', 'OLD', ''),
        ('update', 'UPDATE OF artifact_id, relationship_state, retired_at', 'OLD',
         f'WHEN OLD.artifact_id IS NOT NEW.artifact_id OR {_old_owner} IS NOT {_new_owner}'),
    )
) + (
    f'''CREATE TRIGGER IF NOT EXISTS keep_identity_change
       AFTER UPDATE OF state, path, retention ON artifact_identities
       WHEN OLD.state IS NOT NEW.state OR OLD.path IS NOT NEW.path OR OLD.retention IS NOT NEW.retention BEGIN
         UPDATE file_keep_generation SET value=value+1 WHERE singleton=1;
         {_drop_covering('OLD.path')};
         {_drop_covering('NEW.path')};
       END''',
)
