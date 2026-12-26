#!/usr/bin/env python3
"""Start a disposable setup proof backend only after checking its actual paths."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

_LIVE_PORTS = {1956, 3000, 3001}


def _refuse_unless(ok: bool, why: str) -> None:
    """Stop before serving; a real check, kept under ``python -O`` where ``assert`` is stripped."""
    if not ok:
        raise SystemExit(f"SETUP_PROOF_REFUSED {why}")


def main() -> None:
    """Verify imported runtime configuration before any listener can answer health."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--mock', action='store_true')
    args = parser.parse_args()
    root = Path(args.root).resolve()
    _refuse_unless(root.is_relative_to(Path('/tmp').resolve()), 'proof root must be under /tmp')
    _refuse_unless(args.port not in _LIVE_PORTS, 'live port refused')
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
    from infra import config, database
    paths = {'state_root': str(config.STATE_ROOT.resolve()), 'database': str(Path(database.DB_PATH).resolve()), 'workspace': str(config.WORKSPACE.resolve())}
    _refuse_unless(all(Path(value).is_relative_to(root) for value in paths.values()), 'runtime isolation failed')
    print('SETUP_PROOF_RUNTIME ' + json.dumps(paths), flush=True)

    import uvicorn
    uvicorn.run('e2e_app:app' if args.mock else 'main:app', host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
