"""Start checks shared by the disposable proof backends in this folder."""
from __future__ import annotations

from pathlib import Path
import sys

_LIVE_PORTS = {1956, 3000, 3001}


def _refuse_unless(ok: bool, prefix: str, why: str) -> None:
    """Stop before serving; a real check, kept under ``python -O`` where ``assert`` is stripped."""
    if not ok:
        raise SystemExit(f"{prefix}_REFUSED {why}")


def checked_runtime_paths(prefix: str, root: str, port: int) -> dict[str, str]:
    """Refuse a start that is not disposable, else return the paths the backend resolved.

    The root and port are checked before the backend is imported.
    """
    proof_root = Path(root).resolve()
    _refuse_unless(proof_root.is_relative_to(Path('/tmp').resolve()), prefix, 'proof root must be under /tmp')
    _refuse_unless(port not in _LIVE_PORTS, prefix, 'live port refused')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
    from infra import config, database
    paths = {'state_root': str(config.STATE_ROOT.resolve()), 'database': str(Path(database.DB_PATH).resolve()),
             'workspace': str(config.WORKSPACE.resolve())}
    _refuse_unless(all(Path(value).is_relative_to(proof_root) for value in paths.values()), prefix,
                   'runtime isolation failed')
    return paths
