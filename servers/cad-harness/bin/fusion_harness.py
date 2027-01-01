#!/usr/bin/env python3
"""Standalone CLI entrypoint for Fusion 3D CAD Harness."""
from __future__ import annotations

import os
import sys

BUNDLE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BUNDLE_ROOT not in sys.path:
    sys.path.insert(0, BUNDLE_ROOT)

from cad_harness.runner import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
