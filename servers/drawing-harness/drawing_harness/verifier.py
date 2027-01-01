"""CAD-agnostic PDF verification & dual-gate release controller.

Single source of truth for PDF release promotion:
  - Gate A (`completeness.py`): CAD-agnostic 3D-to-2D feature completeness
    (passed via `extra_gate_ok` and/or `gate_a_report`).
  - Gate B (`pdfcheck/rules.toml`): Visual/layout PDF checks (single pass inside `release_pdf`).

Promotes `staged_pdf` -> `final_pdf` ONLY if BOTH Gate A and Gate B return PASSED.
On any failure, writes `<final_stem>_DRAFT.pdf` without touching any pre-existing `_FINAL` PDF.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .pdfcheck import report as _report
from .pdfcheck.__main__ import draft_path as _draft_path
from .pdfcheck.pdfread import Unreadable as PdfError

from .models import make_release_result, make_verification_report

_STATUS_MAP = {
    _report.PASSED: "PASSED",
    _report.FAILED: "FAILED",
    _report.UNCHECKED: "UNCHECKED",
}


def _norm_status(raw: str) -> str:
    return _STATUS_MAP.get(raw, "UNCHECKED")


def _build_verification_from_raw(res: dict[str, Any], folder: Path, pdf: Path) -> dict[str, Any]:
    marked = sorted(str(p.resolve()) for p in folder.glob("*.png"))
    return make_verification_report(
        result=_norm_status(res["result"]),
        pdf=str(pdf.resolve()),
        pdf_sha256=res.get("pdf_sha256", ""),
        rules_sha256=res.get("rules_sha256", ""),
        sheet_count=int(res.get("sheets", 0)),
        faults=list(res.get("faults") or []),
        report_dir=str(folder.resolve()),
        marked_images=marked,
    )


def verify_pdf(pdf_path: str | Path) -> dict[str, Any]:
    """Run all active rules.toml checks (Gate B) against any 2D drawing PDF."""
    pdf = Path(pdf_path)
    if not pdf.exists():
        raise FileNotFoundError(f"Drawing PDF not found: {pdf}")
    res, folder = _report.run(pdf)
    return _build_verification_from_raw(res, folder, pdf)


def release_pdf(
    staged_pdf: str | Path,
    final_pdf: str | Path,
    *,
    make_editable: bool = True,
    extra_gate_ok: bool = True,
    gate_a_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Promote staged_pdf to final_pdf ONLY if Gate A AND Gate B pass.

    Gate A is `extra_gate_ok`; a supplied `gate_a_report` must also say `ok: true`.

    Runs Gate B (`_report.run`) ONCE and returns both the release record and full
    Gate B `verification` dict (eliminating redundant double PDF parsing).
    On FAILED or UNCHECKED from EITHER gate, writes `<final_stem>_DRAFT.pdf` without
    overwriting any pre-existing passed `final_pdf`.
    """
    src = Path(staged_pdf)
    dst = Path(final_pdf)
    if not src.exists():
        raise FileNotFoundError(f"Staged PDF not found: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)

    staged = _draft_path(dst)
    if src.resolve() != staged.resolve():
        shutil.copyfile(src, staged)

    res, folder = _report.run(staged)
    gate_b_passed = res["result"] == _report.PASSED
    gate_a_ok = bool(extra_gate_ok) and (gate_a_report is None or gate_a_report.get("ok") is True)
    passed = gate_a_ok and gate_b_passed

    final_out: str | None = None
    draft_out: str | None = None
    if passed:
        if dst.exists():
            shutil.copyfile(dst, dst.with_name(f"{dst.stem}_BACKUP{dst.suffix}"))
        staged.replace(dst)
        res["pdf"] = str(dst.resolve())
        (folder / "report.json").write_text(json.dumps(res, indent=1, ensure_ascii=False), encoding="utf-8")
        final_out = str(dst.resolve())
        target_for_editable = dst
    else:
        draft_out = str(staged.resolve())
        target_for_editable = staged

    if gate_a_report is not None:
        (folder / "gate_a_report.json").write_text(
            json.dumps(gate_a_report, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    editable_out: str | None = None
    editable_count = 0
    if make_editable:
        copy_path = target_for_editable.with_name(f"{target_for_editable.stem}_editable{target_for_editable.suffix}")
        try:
            from .pdfcheck.editable import make_editable as _make_editable

            editable_count = int(_make_editable(target_for_editable, copy_path))
            editable_out = str(copy_path.resolve())
        except PdfError:
            editable_out = None
            editable_count = 0

    overall_status = "PASSED" if passed else ("FAILED" if (not gate_a_ok or res["result"] == _report.FAILED) else _norm_status(res["result"]))
    rel = make_release_result(
        released=passed,
        result=overall_status,
        final_pdf=final_out,
        draft_pdf=draft_out,
        editable_pdf=editable_out,
        editable_field_count=editable_count,
        report_dir=str(folder.resolve()),
    )
    rel["gate_a_ok"] = gate_a_ok
    rel["gate_b_ok"] = gate_b_passed
    rel["gate_b_result"] = _norm_status(res["result"])
    rel["verification"] = _build_verification_from_raw(res, folder, target_for_editable)
    return rel
