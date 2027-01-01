"""Local zero-CDN Annotated Engineering Verification Sheet PNG renderer.

Produces a high-contrast engineering contact sheet (SVG -> PNG via local `rsvg-convert`
or headless Chrome/Edge fallback, degrading safely to `svg-only`) combining the 3D Fusion
render, PASS/FAIL verification stamp, BOM table, total mass, and registered UserParameters.
"""
from __future__ import annotations

import base64
import datetime
import html
import os
import pathlib
import re
import shutil
import subprocess
from typing import Any


def _esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def _find_rsvg_convert() -> str | None:
    found = shutil.which("rsvg-convert")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/rsvg-convert", "/usr/local/bin/rsvg-convert"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def _find_headless_browser() -> tuple[str, str] | None:
    """Locate a local Chromium-family browser (Edge/Chrome/Chromium) on macOS or Windows."""
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return (name, found)

    candidates: list[tuple[str, str]] = [
        ("chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ("msedge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ("chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ]
    for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        root = os.environ.get(env_key, "").strip()
        if root:
            candidates.append(("msedge", os.path.join(root, "Microsoft", "Edge", "Application", "msedge.exe")))
            candidates.append(("chrome", os.path.join(root, "Google", "Chrome", "Application", "chrome.exe")))

    for name, path in candidates:
        if os.path.isfile(path):
            return (name, path)
    return None


def find_svg_rasterizer() -> dict[str, Any]:
    """Return RasterizerInfo (`kind`, `name`, `path`) for local offline SVG-to-PNG rendering."""
    rsvg = _find_rsvg_convert()
    if rsvg:
        return {"kind": "rsvg-convert", "name": "rsvg-convert", "path": rsvg}
    browser = _find_headless_browser()
    if browser:
        return {"kind": "browser", "name": browser[0], "path": browser[1]}
    return {"kind": None, "name": "svg-only", "path": None}


def _format_part_dims(p: dict[str, Any]) -> str:
    kind = p.get("type")
    d = p.get("dims") or {}
    if kind == "ferrus_profile":
        shp = p.get("shape", "")
        if shp == "SHEET":
            return f"{d.get('length_mm', 0):g}x{d.get('width_mm', 0):g}x{d.get('t_mm', 0):g}"
        if shp in ("CHS", "ROUND_BAR"):
            return f"Ø{d.get('h_mm', 0):g}" + (f"x{d.get('t_mm', 0):g}" if shp == "CHS" else "") + f" L={d.get('length_mm', 0):g}"
        if shp in ("RHS", "SHS", "ANGLE", "TEE", "BEAM", "UPN", "CHANNEL_U"):
            return f"{d.get('h_mm', 0):g}x{d.get('w_mm', 0):g}x{d.get('t_mm', 0):g} L={d.get('length_mm', 0):g}"
        return f"{d.get('h_mm', 0):g}x{d.get('t_mm', 0):g} L={d.get('length_mm', 0):g}"
    if kind == "extrude_profile":
        outer = p.get("outer_mm") or []
        if outer:
            xs = [pt[0] for pt in outer]
            ys = [pt[1] for pt in outer]
            return f"{max(xs)-min(xs):g}x{max(ys)-min(ys):g}x{p.get('height_mm', 0):g} ({len(outer)}v)"
        return f"H={p.get('height_mm', 0):g}"
    if kind in ("plate", "block"):
        return f"{d.get('w_mm', 0):g}x{d.get('d_mm', 0):g}x{d.get('h_mm', 0):g}"
    if kind == "sheet_metal_bend":
        return f"{d.get('l1_mm', 0):g}x{d.get('l2_mm', 0):g} t={d.get('t_mm', 0):g} W={d.get('width_mm', 0):g}"
    return "-"


def _finish_badge_colors(finish: str) -> tuple[str, str, str]:
    f = (finish or "").strip()
    if f == "Inox":
        return ("Inox", "#1e3a5f", "#93c5fd")
    if f == "Galv":
        return ("Galv", "#3f3f46", "#e4e4e7")
    if f == "Aluminio":
        return ("Aluminio", "#164e63", "#67e8f9")
    return ("Steel", "#334155", "#cbd5e1")


def build_engineering_sheet_svg(
    resolved_spec: dict[str, Any],
    build_summary: dict[str, Any],
    shot_png_path: str | None = None,
    verify_summary: dict[str, Any] | None = None,
) -> str:
    """Build a self-contained SVG engineering verification sheet (zero external assets)."""
    parts = resolved_spec.get("parts") or []
    global_params = resolved_spec.get("global_parameters") or []
    build_rep = build_summary.get("report") or {}
    verify_rep = (verify_summary or {}).get("report") or {}
    bodies = build_rep.get("bodies") or {}
    checks = build_rep.get("checks") or {}

    overall_ok = bool(build_summary.get("ok")) and (
        True if verify_summary is None else bool(verify_summary.get("ok"))
    )
    ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    job_name = resolved_spec.get("job_name", "unnamed_job")
    detail_level = resolved_spec.get("detail_level", "simplified")
    units = resolved_spec.get("units", "mm")

    total_mass = 0.0
    total_vol = 0.0
    for p in parts:
        b = bodies.get(p["body_name"]) or {}
        total_mass += float(b.get("mass_kg", p.get("estimated_kg", 0.0)))
        total_vol += float(b.get("volume_cm3", p.get("expected_cm3", 0.0)))

    img_data_uri = ""
    if shot_png_path and os.path.isfile(shot_png_path):
        with open(shot_png_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        img_data_uri = f"data:image/png;base64,{b64}"

    width = 1400
    row_h = 34
    bom_header_y = 620
    bom_table_h = 54 + max(1, len(parts)) * row_h + 16
    height = bom_header_y + bom_table_h + 56

    badge_bg = "#065f46" if overall_ok else "#7f1d1d"
    badge_fg = "#6ee7b7" if overall_ok else "#fca5a5"
    badge_txt = "PASS" if overall_ok else "FAIL"

    build_s = build_summary.get("build_elapsed_s", build_summary.get("elapsed_s", 0.0))
    param_cnt = build_rep.get("parameter_count", 0)
    inter_txt = (
        f"{verify_rep.get('interference_count', 0)} clashes"
        if verify_rep
        else "Run Stage 2 verify"
    )
    sketch_txt = (
        f"{verify_rep.get('sketch_count', 0) - verify_rep.get('unconstrained_sketch_count', 0)}"
        f"/{verify_rep.get('sketch_count', 0)} fully constrained (0 Fix)"
        if verify_rep
        else "Parametric constrained sketches"
    )

    svg: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<defs>',
        '<clipPath id="renderClip"><rect x="32" y="102" width="780" height="490" rx="10" /></clipPath>',
        '<style>',
        '  .sans { font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", Arial, sans-serif; }',
        '  .mono { font-family: Menlo, Monaco, "SF Mono", Consolas, monospace; }',
        '</style>',
        '</defs>',
        f'<rect width="{width}" height="{height}" fill="#0f172a" />',
        # Header bar
        '<rect x="24" y="20" width="1352" height="64" rx="10" fill="#1e293b" stroke="#334155" stroke-width="1" />',
        '<text x="44" y="47" class="sans" font-size="13" font-weight="600" fill="#94a3b8" letter-spacing="1.2">FUSION CAD HARNESS — ENGINEERING VERIFICATION SHEET</text>',
        f'<text x="44" y="71" class="mono" font-size="19" font-weight="700" fill="#f8fafc">{_esc(job_name)}</text>',
        f'<text x="640" y="58" class="mono" font-size="13" fill="#cbd5e1">detail={_esc(detail_level)}  |  units={_esc(units)}  |  {_esc(ts)}</text>',
        f'<rect x="1256" y="34" width="100" height="36" rx="8" fill="{badge_bg}" />',
        f'<text x="1306" y="58" text-anchor="middle" class="mono" font-size="16" font-weight="700" fill="{badge_fg}">{badge_txt}</text>',
        # Left 3D Render Panel
        '<rect x="24" y="96" width="796" height="504" rx="12" fill="#1e293b" stroke="#334155" stroke-width="1" />',
    ]

    if img_data_uri:
        svg.append(
            f'<image x="32" y="102" width="780" height="490" preserveAspectRatio="xMidYMid slice" '
            f'clip-path="url(#renderClip)" href="{img_data_uri}" />'
        )
    else:
        svg.append('<rect x="32" y="102" width="780" height="490" rx="10" fill="#0b1220" />')
        svg.append('<text x="422" y="352" text-anchor="middle" class="mono" font-size="16" fill="#64748b">No 3D screenshot captured</text>')

    svg.extend([
        '<rect x="44" y="114" width="210" height="26" rx="6" fill="#0f172a" fill-opacity="0.82" />',
        '<text x="56" y="132" class="mono" font-size="11" fill="#e2e8f0">ISO-TOP-RIGHT  |  Y-UP XZ FLOOR</text>',
        # Right Engineering Summary Panel
        '<rect x="836" y="96" width="540" height="504" rx="12" fill="#1e293b" stroke="#334155" stroke-width="1" />',
        '<text x="858" y="128" class="sans" font-size="14" font-weight="700" fill="#f1f5f9">ENGINEERING SUMMARY</text>',
        '<line x1="858" y1="140" x2="1354" y2="140" stroke="#334155" stroke-width="1" />',
    ])

    metrics = [
        ("Parts / Bodies", f"{len(parts)} parts  ({build_rep.get('body_count', len(parts))} bodies)"),
        ("Total Mass", f"{total_mass:.3f} kg"),
        ("Total Volume", f"{total_vol:.2f} cm³"),
        ("Build Time", f"{float(build_s):.3f} s  (1 atomic batch)"),
        ("UserParameters", f"{param_cnt} native Fusion parameters"),
        ("3D Interference", inter_txt),
        ("Sketch Audit", sketch_txt),
    ]
    my = 168
    for label, val in metrics:
        svg.append(f'<text x="858" y="{my}" class="sans" font-size="13" fill="#94a3b8">{_esc(label)}</text>')
        svg.append(f'<text x="1010" y="{my}" class="mono" font-size="13" font-weight="600" fill="#f8fafc">{_esc(val)}</text>')
        my += 30

    # Global Parameters box inside right panel
    svg.append('<line x1="858" y1="386" x2="1354" y2="386" stroke="#334155" stroke-width="1" />')
    svg.append('<text x="858" y="412" class="sans" font-size="13" font-weight="700" fill="#f1f5f9">SHARED GLOBAL PARAMETERS (JSON → FUSION)</text>')
    if global_params:
        gy = 438
        for gp in global_params[:6]:
            svg.append(
                f'<text x="858" y="{gy}" class="mono" font-size="12" fill="#38bdf8">{_esc(gp["name"])}</text>'
                f'<text x="1030" y="{gy}" class="mono" font-size="12" fill="#e2e8f0">= {_esc(gp["expression"])}  ({gp["value_units"]:g} {_esc(gp["units"])})</text>'
            )
            gy += 24
        if len(global_params) > 6:
            svg.append(f'<text x="858" y="{gy}" class="mono" font-size="11" fill="#94a3b8">+ {len(global_params) - 6} more global parameters...</text>')
    else:
        svg.append('<text x="858" y="440" class="mono" font-size="12" fill="#64748b">None defined (per-part p_&lt;name&gt;_* parameters active)</text>')

    # BOM Table Panel
    svg.extend([
        f'<rect x="24" y="{bom_header_y}" width="1352" height="{bom_table_h}" rx="12" fill="#1e293b" stroke="#334155" stroke-width="1" />',
        f'<rect x="24" y="{bom_header_y}" width="1352" height="44" rx="12" fill="#0f172a" stroke="#334155" stroke-width="1" />',
        f'<text x="44" y="{bom_header_y + 27}" class="sans" font-size="12" font-weight="700" fill="#94a3b8">TAG</text>',
        f'<text x="114" y="{bom_header_y + 27}" class="sans" font-size="12" font-weight="700" fill="#94a3b8">PART NAME</text>',
        f'<text x="315" y="{bom_header_y + 27}" class="sans" font-size="12" font-weight="700" fill="#94a3b8">FERRUS SKU / SHAPE</text>',
        f'<text x="595" y="{bom_header_y + 27}" class="sans" font-size="12" font-weight="700" fill="#94a3b8">FINISH</text>',
        f'<text x="700" y="{bom_header_y + 27}" class="sans" font-size="12" font-weight="700" fill="#94a3b8">DIMENSIONS (mm)</text>',
        f'<text x="1030" y="{bom_header_y + 27}" text-anchor="end" class="sans" font-size="12" font-weight="700" fill="#94a3b8">VOLUME (cm³)</text>',
        f'<text x="1180" y="{bom_header_y + 27}" text-anchor="end" class="sans" font-size="12" font-weight="700" fill="#94a3b8">MASS (kg)</text>',
        f'<text x="1315" y="{bom_header_y + 27}" text-anchor="middle" class="sans" font-size="12" font-weight="700" fill="#94a3b8">VERIFY</text>',
    ])

    ry = bom_header_y + 52
    for idx, p in enumerate(parts, 1):
        if idx % 2 == 0:
            svg.append(f'<rect x="30" y="{ry - 4}" width="1340" height="{row_h}" rx="4" fill="#162033" />')
        b = bodies.get(p["body_name"]) or {}
        vol = float(b.get("volume_cm3", p.get("expected_cm3", 0.0)))
        mass = float(b.get("mass_kg", p.get("estimated_kg", 0.0)))
        ok_flag = checks.get(p["body_name"], True)
        sku_or_shape = p.get("sku") or f"{p.get('shape', p.get('type', ''))} (custom)"
        flabel, fbg, ffg = _finish_badge_colors(p.get("finish", ""))
        dim_txt = _format_part_dims(p)
        tag_txt = p.get("tag") or f"T{idx:02d}"
        cy = ry + 18

        svg.append(f'<rect x="40" y="{ry + 2}" width="58" height="22" rx="11" fill="#0c4a6e" stroke="#38bdf8" stroke-width="1" />')
        svg.append(f'<text x="69" y="{ry + 17}" text-anchor="middle" class="mono" font-size="11" font-weight="700" fill="#e0f2fe">{_esc(tag_txt[:8])}</text>')
        svg.append(f'<text x="114" y="{cy}" class="mono" font-size="12" font-weight="600" fill="#f8fafc">{_esc(p["name"][:22])}</text>')
        svg.append(f'<text x="315" y="{cy}" class="mono" font-size="12" fill="#e2e8f0">{_esc(sku_or_shape[:30])}</text>')
        svg.append(f'<rect x="595" y="{ry + 3}" width="82" height="20" rx="5" fill="{fbg}" />')
        svg.append(f'<text x="636" y="{ry + 17}" text-anchor="middle" class="mono" font-size="11" fill="{ffg}">{_esc(flabel)}</text>')
        svg.append(f'<text x="700" y="{cy}" class="mono" font-size="12" fill="#cbd5e1">{_esc(dim_txt[:32])}</text>')
        svg.append(f'<text x="1030" y="{cy}" text-anchor="end" class="mono" font-size="12" fill="#e2e8f0">{vol:.2f}</text>')
        svg.append(f'<text x="1180" y="{cy}" text-anchor="end" class="mono" font-size="12" fill="#e2e8f0">{mass:.3f}</text>')
        chk_col = "#34d399" if ok_flag else "#f87171"
        chk_sym = "PASS" if ok_flag else "FAIL"
        svg.append(f'<text x="1315" y="{cy}" text-anchor="middle" class="mono" font-size="12" font-weight="700" fill="{chk_col}">{chk_sym}</text>')
        ry += row_h

    # Footer
    fy = height - 20
    svg.append(f'<text x="32" y="{fy}" class="mono" font-size="11" fill="#64748b">Generated locally by tools/cad_harness/sheet_renderer.py (zero external CDNs)</text>')
    svg.append(f'<text x="1368" y="{fy}" text-anchor="end" class="mono" font-size="11" fill="#64748b">TOTAL MASS: {total_mass:.3f} kg  |  {len(parts)} PARTS</text>')
    svg.append("</svg>")
    return "\n".join(svg) + "\n"


def render_engineering_sheet(
    resolved_spec: dict[str, Any],
    build_summary: dict[str, Any],
    out_png_path: str,
    shot_png_path: str | None = None,
    verify_summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render SVG + convert locally to PNG via `rsvg-convert`."""
    out_png_path = os.path.abspath(out_png_path)
    parent = os.path.dirname(out_png_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    svg_path = os.path.splitext(out_png_path)[0] + ".svg"
    svg_text = build_engineering_sheet_svg(
        resolved_spec=resolved_spec,
        build_summary=build_summary,
        shot_png_path=shot_png_path,
        verify_summary=verify_summary,
    )
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(svg_text)

    rasterizer = find_svg_rasterizer()
    if rasterizer["kind"] == "rsvg-convert":
        try:
            subprocess.run([rasterizer["path"], "-o", out_png_path, svg_path], check=True)
            if os.path.isfile(out_png_path) and os.path.getsize(out_png_path) > 0:
                return {
                    "png_path": out_png_path,
                    "svg_path": svg_path,
                    "size_bytes": os.path.getsize(out_png_path),
                    "renderer": "rsvg-convert",
                }
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "png_path": None,
                "svg_path": svg_path,
                "size_bytes": os.path.getsize(svg_path),
                "renderer": f"svg-only (rsvg-convert failed: {exc})",
            }
    if rasterizer["kind"] == "browser":
        m_h = re.search(r'height="(\d+)"', svg_text)
        vp_h = int(m_h.group(1)) if m_h else 1200
        svg_uri = pathlib.Path(svg_path).resolve().as_uri()
        cmd = [
            rasterizer["path"],
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--window-size=1400,{vp_h}",
            f"--screenshot={out_png_path}",
            svg_uri,
        ]
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if os.path.isfile(out_png_path) and os.path.getsize(out_png_path) > 0:
                return {
                    "png_path": out_png_path,
                    "svg_path": svg_path,
                    "size_bytes": os.path.getsize(out_png_path),
                    "renderer": f"headless-{rasterizer['name']}",
                }
        except (OSError, subprocess.SubprocessError) as exc:
            return {
                "png_path": None,
                "svg_path": svg_path,
                "size_bytes": os.path.getsize(svg_path),
                "renderer": f"svg-only (headless-{rasterizer['name']} failed: {exc})",
            }
    return {
        "png_path": None,
        "svg_path": svg_path,
        "size_bytes": os.path.getsize(svg_path),
        "renderer": "svg-only (no rsvg-convert or headless browser found)",
    }
