from __future__ import annotations

from eval.cli import main
from infra.log_locals import drop_traceback_locals

drop_traceback_locals()
raise SystemExit(main())
