"""python3 -m drawing_harness.pdfcheck <command>"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import report as R
from .pdfread import Unreadable as PdfError

CODES = {R.PASSED: 0, R.FAILED: 1, R.UNCHECKED: 2}


def check(pdf: Path) -> int:
    result, folder = R.run(pdf)
    print(R.summary(result))
    print(f"  Report: {folder}")
    return CODES[result["result"]]


def draft_path(final: Path) -> Path:
    return final.with_name(f"{final.stem}_DRAFT{final.suffix}")


def export(pdf: Path, final: Path) -> int:
    """Save a checked set under its real name, or as DRAFT without touching an earlier good file."""
    pdf, final = Path(pdf), Path(final)
    staged = draft_path(final)
    if pdf.resolve() != staged.resolve():
        shutil.copyfile(pdf, staged)
    result, folder = R.run(staged)
    print(R.summary(result))
    if result["result"] == R.PASSED:
        staged.replace(final)
        result["pdf"] = str(final.resolve())
        (folder / "report.json").write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"  Saved: {final}")
    else:
        note = " (an older passed version is still there)" if final.exists() else ""
        print(f"  Saved as DRAFT: {staged}{note}")
    saved = final if result["result"] == R.PASSED else staged
    copy = saved.with_name(f"{saved.stem}_editable{saved.suffix}")
    for old in (final.with_name(f"{final.stem}_editable.pdf"), staged.with_name(f"{staged.stem}_editable.pdf")):
        if old != copy and (result["result"] == R.PASSED or old == copy):
            old.unlink(missing_ok=True)
    try:
        from .editable import make_editable

        print(f"  Editable copy ({make_editable(saved, copy)} fields): {copy}")
    except PdfError as exc:
        print(f"  No editable copy: {exc}")
    if result["result"] == R.PASSED:
        staged.unlink(missing_ok=True)
    return CODES[result["result"]]


def status(pdf: Path) -> int:
    saved = R.out_dir(Path(pdf)) / "report.json"
    if not saved.exists():
        print("Not checked")
        return 1
    data = json.loads(saved.read_text(encoding="utf-8"))
    current = data["pdf_sha256"] == R.sha256(Path(pdf)) and data["rules_sha256"] == R.rules_hash()
    print(f"{data['result']} ({'current' if current else 'OUT OF DATE'}, checked {data['date']})")
    return 0 if current else 1


def find_sets(folders: list[Path]) -> list[Path]:
    """The combined PDF of each set, or every PDF where a folder has no combined one."""
    found: list[Path] = []
    for folder in folders:
        if folder.is_file():
            found.append(folder)
            continue
        for sub in sorted({p.parent for p in folder.rglob("*.pdf")}):
            pdfs = [p for p in sorted(sub.glob("*.pdf")) if not p.stem.endswith("_editable")]
            found += [p for p in pdfs if "_Drawings" in p.stem] or pdfs
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="harness")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check").add_argument("pdf", type=Path)
    commands.add_parser("status").add_argument("pdf", type=Path)
    commands.add_parser("check-all").add_argument("paths", type=Path, nargs="+")
    for name in ("export", "editable"):
        sub = commands.add_parser(name)
        sub.add_argument("pdf", type=Path)
        sub.add_argument("out", type=Path)
    commands.add_parser("rules")
    args = parser.parse_args(argv)

    if args.command == "check":
        return check(args.pdf)
    if args.command == "status":
        return status(args.pdf)
    if args.command == "check-all":
        codes = [check(p) for p in find_sets(args.paths)]
        return max(codes, default=2)
    if args.command == "export":
        return export(args.pdf, args.out)
    if args.command == "editable":
        from .editable import make_editable

        print(f"{make_editable(args.pdf, args.out)} fill-in fields: {args.out}")
        return 0
    for rule in R.load_rules()["rule"]:
        if rule.get("active", True):
            print(f"{rule['id']:7} {rule['level']:5} {rule['sentence']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
