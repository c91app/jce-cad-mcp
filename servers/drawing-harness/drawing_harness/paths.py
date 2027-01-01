"""Bundle-relative locations, overridable through environment variables."""
from __future__ import annotations

import os
from pathlib import Path

BUNDLE_ROOT = Path(__file__).resolve().parent.parent
EXPORTS_DIR = Path(os.environ.get("DRAWING_HARNESS_EXPORT_DIR") or BUNDLE_ROOT / "exports").expanduser().resolve()
_LOG = os.environ.get("DRAWING_HARNESS_LOG")
# An empty DRAWING_HARNESS_LOG disables logging.
LOG_PATH: Path | None = (EXPORTS_DIR / "runs.jsonl") if _LOG is None else (Path(_LOG).expanduser() if _LOG else None)
