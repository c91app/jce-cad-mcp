"""Put the bundle on sys.path and send every export and log to a temporary folder."""
import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_TMP = tempfile.mkdtemp(prefix="drawing-harness-tests-")
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
os.environ["DRAWING_HARNESS_EXPORT_DIR"] = _TMP
for _name in ("DRAWING_HARNESS_LOG", "DRAWING_HARNESS_CREATED_BY", "DRAWING_HARNESS_BOM_DB", "SOLIDCRAFT_CLI", "FUSION_MCP_URL"):
    os.environ.pop(_name, None)

sys.path.insert(0, str(ROOT))
sys.path.insert(1, str(ROOT / "tests"))
sys.path.append(str(ROOT / "bin"))  # last: bin/drawing_harness.py must not shadow the package

HAS_POPPLER = all(shutil.which(t) for t in ("pdfinfo", "pdftotext", "pdftocairo", "pdftoppm"))
