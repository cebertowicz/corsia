#!/usr/bin/env python3
"""Start a disposable setup proof backend only after checking its actual paths."""
from __future__ import annotations

import argparse
import json

from proof_start_checks import checked_runtime_paths


def main() -> None:
    """Verify imported runtime configuration before any listener can answer health."""
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--mock', action='store_true')
    args = parser.parse_args()
    paths = checked_runtime_paths('SETUP_PROOF', args.root, args.port)
    print('SETUP_PROOF_RUNTIME ' + json.dumps(paths), flush=True)

    import uvicorn
    uvicorn.run('e2e_app:app' if args.mock else 'main:app', host='127.0.0.1', port=args.port)


if __name__ == '__main__':
    main()
