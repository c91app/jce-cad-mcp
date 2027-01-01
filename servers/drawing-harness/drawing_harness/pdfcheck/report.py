"""Run the rules on one PDF, decide the result and write the report with marked pictures."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import struct
import subprocess
import tempfile
import tomllib
import zlib
from pathlib import Path

from ..paths import EXPORTS_DIR
from . import pdfread
from .checks import CHECKS, Context

HERE = Path(__file__).resolve().parent
RULES_PATH = HERE / "rules.toml"
OUT_ROOT = EXPORTS_DIR / "drawing_checks"
PASSED, FAILED, UNCHECKED = "Passed", "Failed", "Could not be checked"


def load_rules(path: Path = RULES_PATH) -> dict:
    with path.open("rb") as handle:
        return tomllib.load(handle)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rules_hash() -> str:
    parts = [RULES_PATH] + sorted(HERE.glob("*.py"))
    return hashlib.sha256(b"".join(p.read_bytes() for p in parts)).hexdigest()


def set_name(pdf: Path) -> str:
    return pdf.stem.removesuffix("_DRAFT")


def out_dir(pdf: Path) -> Path:
    key = hashlib.sha256(str(pdf.resolve().parent).encode()).hexdigest()[:6]
    return OUT_ROOT / f"{set_name(pdf)}_{key}"


def _overlay_edits(pages, fields) -> list[dict]:
    """Where a fill-in field was changed, check the new text instead of the covered one."""
    edits = []
    for f in fields:
        if f["value"] == f["original"]:
            continue
        sheet = int(f["name"].split(".")[1])
        page = pages[sheet - 1]
        x0, y0, x1, y1 = (v * pdfread.MM for v in f["rect"])
        box = (x0, page.height - y1, x1, page.height - y0)
        page.runs = [r for r in page.runs if not (box[0] <= r.centre[0] <= box[2] and box[1] <= r.centre[1] <= box[3])]
        for n, text in enumerate(f["value"].splitlines() or [""]):
            page.runs.append(pdfread.Run(text, [], (box[0], box[1] + n * 0.1, box[2], box[3])))
        edits.append({"sheet": sheet, "old": f["original"], "new": f["value"]})
    return edits


def check(pdf: Path, rules: dict | None = None) -> dict:
    pdf = Path(pdf)
    rules = rules or load_rules()
    report = {
        "pdf": str(pdf.resolve()), "date": dt.datetime.now().isoformat(timespec="seconds"),
        "pdf_sha256": None, "rules_sha256": rules_hash(), "result": UNCHECKED, "problems": [],
        "sheets": 0, "examined": {}, "not_applicable": [], "by_eye": [], "faults": [],
        "edits": [], "unused_exceptions": [],
    }
    try:
        report["pdf_sha256"] = sha256(pdf)
        pages = pdfread.read(pdf)
        report["sheets"] = len(pages)
        for page in pages:
            if not any(r.glyphs for r in page.runs) or not page.lines:
                report["problems"].append(f"sheet {page.number}: no readable text or lines")
        report["edits"] = _overlay_edits(pages, pdfread.fields(pdf))
        context = Context(pages)
    except (OSError, pdfread.Unreadable) as exc:
        report["problems"].append(str(exc))
        return report

    exceptions = [e for e in rules.get("exception", []) if e.get("set") == set_name(pdf)]
    used: set[int] = set()
    for rule in rules["rule"]:
        if not rule.get("active", True):
            continue
        if rule["level"] == "eye":
            report["by_eye"].append({"rule": rule["id"], "question": rule["sentence"]})
            continue
        try:
            examined, faults = CHECKS[rule["check"]](context, rule)
        except Exception as exc:  # a broken rule must never look like a pass
            report["problems"].append(f"{rule['id']} could not run: {type(exc).__name__}: {exc}")
            continue
        report["examined"][rule["id"]] = examined
        if not examined and not faults:
            report["not_applicable"].append(rule["id"])
        for sheet, text, box in faults:
            fault = {"rule": rule["id"], "level": rule["level"], "sentence": rule["sentence"],
                     "sheet": sheet, "text": text, "box": [round(v, 1) for v in box], "excepted": None}
            for i, exc_ in enumerate(exceptions):
                if exc_["rule"] == rule["id"] and exc_["sheet"] == sheet and exc_.get("text", "") in text:
                    fault["excepted"] = exc_["reason"]
                    used.add(i)
            report["faults"].append(fault)
    report["unused_exceptions"] = [e for i, e in enumerate(exceptions) if i not in used]
    failing = any(f["level"] == "fail" and not f["excepted"] for f in report["faults"])
    report["result"] = FAILED if failing else UNCHECKED if report["problems"] else PASSED
    return report


def summary(report: dict) -> str:
    live = [f for f in report["faults"] if not f["excepted"]]
    fails = [f for f in live if f["level"] == "fail"]
    out = [f"{report['result']}: {Path(report['pdf']).name} ({report['sheets']} sheets, "
           f"{len(fails)} faults, {len(live) - len(fails)} warnings)"]
    out += [f"  NOT CHECKED  {p}" for p in report["problems"]]
    for f in sorted(report["faults"], key=lambda f: (f["sheet"], f["level"], f["rule"])):
        tag = "EXCEPTED" if f["excepted"] else f["level"].upper()
        out.append(f"  {tag:8} sheet {f['sheet']:>2}  {f['rule']}  {f['text']!r}  at {f['box'][0]:g},{f['box'][1]:g} mm")
    out += [f"  EDITED   sheet {e['sheet']:>2}  {e['old']!r} -> {e['new']!r}" for e in report["edits"]]
    out += [f"  UNUSED EXCEPTION {e['rule']} sheet {e['sheet']}" for e in report["unused_exceptions"]]
    out.append("  Examined: " + ", ".join(f"{k}={v}" for k, v in report["examined"].items()))
    if report["not_applicable"]:
        out.append("  Did not apply: " + ", ".join(report["not_applicable"]))
    if report["by_eye"]:
        out.append("  Still needs your eye: " + " ".join(q["question"] for q in report["by_eye"]))
    return "\n".join(out)


def _png(path: Path, width: int, height: int, rgb: bytes) -> None:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def mark(pdf: Path, report: dict, folder: Path, dpi: int = 110) -> list[Path]:
    """One picture per sheet with faults: red boxes fail, orange boxes warn."""
    made = []
    for old in folder.glob("sheet_*.png"):
        old.unlink()
    for sheet in sorted({f["sheet"] for f in report["faults"] if not f["excepted"]}):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["pdftoppm", "-r", str(dpi), "-f", str(sheet), "-l", str(sheet), "-singlefile",
                            str(pdf), f"{tmp}/p"], check=True, capture_output=True)
            data = Path(f"{tmp}/p.ppm").read_bytes()
        _, size, _, pixels = data.split(b"\n", 3)
        width, height = map(int, size.split())
        image = bytearray(pixels)

        def fill(x0: int, y0: int, x1: int, y1: int, colour: bytes) -> None:
            x0, x1 = max(x0, 0), min(x1, width)
            for y in range(max(y0, 0), min(y1, height)):
                image[(y * width + x0) * 3:(y * width + x1) * 3] = colour * max(x1 - x0, 0)

        for f in report["faults"]:
            if f["sheet"] != sheet or f["excepted"]:
                continue
            x0, y0, x1, y1 = (round(v / 25.4 * dpi) for v in f["box"])
            x0, y0, x1, y1 = x0 - 6, y0 - 6, x1 + 6, y1 + 6
            colour = b"\xe0\x00\x00" if f["level"] == "fail" else b"\xff\x8c\x00"
            for edge in ((x0, y0, x1, y0 + 3), (x0, y1 - 3, x1, y1), (x0, y0, x0 + 3, y1), (x1 - 3, y0, x1, y1)):
                fill(*edge, colour)
        target = folder / f"sheet_{sheet:02d}.png"
        _png(target, width, height, bytes(image))
        made.append(target)
    return made


def run(pdf: Path) -> tuple[dict, Path]:
    """Check, then write report.json, summary.txt and the marked pictures."""
    pdf = Path(pdf)
    report = check(pdf)
    folder = out_dir(pdf)
    folder.mkdir(parents=True, exist_ok=True)
    if report["sheets"]:
        mark(pdf, report, folder)
    (folder / "report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    (folder / "summary.txt").write_text(summary(report) + "\n", encoding="utf-8")
    return report, folder
