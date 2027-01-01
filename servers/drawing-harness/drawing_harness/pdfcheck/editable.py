"""Add fill-in fields over the parts table and title block of a SolidCraft-style PDF.

The original text under each field is covered with white and the field draws it in Helvetica, so
readers that redraw fields do not show it twice. Lines and dimensions are left as they are;
dimension numbers get no field.
"""

from __future__ import annotations

import re
from pathlib import Path

from . import pdfread
from .table import parts_table, title_values

INSET = 0.45  # mm, keeps the grid lines visible


class NotSupported(pdfread.Unreadable):
    """This PDF's structure is not one the harness can add fields to."""


def _wanted(page: pdfread.Page) -> list[dict]:
    table = parts_table(page)
    if not table:
        return []
    cells = [(box, [run]) for box, run in table.cells] + title_values(page, table)
    out = []
    for index, (box, runs) in enumerate(cells):
        rows: list[list[pdfread.Run]] = []
        for run in runs:
            if rows and abs(run.centre[1] - rows[-1][0].centre[1]) < 1.5:
                rows[-1].append(run)
            else:
                rows.append([run])
        lines, covers, sizes = [], [], []
        for row in rows:
            row.sort(key=lambda r: r.centre[0])
            glyphs = [g for r in row for g in r.glyphs]
            bottoms = sorted(g.box[3] for g in glyphs)
            baseline = bottoms[len(bottoms) // 2]
            x0, x1 = min(r.box[0] for r in row), max(r.box[2] for r in row)
            y0, y1 = min(r.box[1] for r in row), max(r.box[3] for r in row)
            sizes.append((baseline - y0) / 0.73)
            lines.append((" ".join(r.text for r in row), x0, baseline))
            covers.append((max(x0 - 0.3, box[0] + INSET), max(y0 - 0.3, box[1] + INSET),
                           min(x1 + 0.3, box[2] - INSET), min(y1 + 0.3, box[3] - INSET)))
        size = sorted(sizes)[len(sizes) // 2]
        left, right = min(c[0] for c in covers), max(c[2] for c in covers)
        centred = index < len(table.cells)  # table cells are centred, title values start at the left
        top = min(c[1] for c in covers) - 0.3
        bottom = max(c[3] for c in covers) + 0.3
        rect = (box[0] + INSET if centred else max(left - 0.7, box[0] + INSET), max(box[1] + INSET, top),
                box[2] - INSET, box[3] - INSET if len(rows) > 1 else min(box[3] - INSET, bottom))
        out.append({"text": "\n".join(t for t, _, _ in lines), "lines": lines, "size": size,
                    "box": rect, "covers": covers, "centred": centred})
    return out


def _hex(text: str) -> bytes:
    return b"<FEFF" + text.encode("utf-16-be").hex().upper().encode() + b">"


def _literal(text: str) -> bytes:
    return b"(" + re.sub(rb"([\\()])", rb"\\\1", text.replace("⌀", "Ø").encode("cp1252", "replace")) + b")"


def _stream(header: bytes, content: bytes) -> bytes:
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (header, len(content), content)


def make_editable(source: Path, target: Path) -> int:
    source, target = Path(source), Path(target)
    data = source.read_bytes()
    pages = pdfread.read(source)

    start = data.rfind(b"startxref")
    xref_at = int(data[start + 9:].split()[0]) if start >= 0 else -1
    if xref_at < 0 or not data[xref_at:].startswith(b"xref"):
        raise NotSupported("no plain cross-reference table (Fusion PDFs already hold editable text)")
    trailer = data[data.index(b"trailer", xref_at):start]
    size = int(re.search(rb"/Size\s+(\d+)", trailer)[1])
    root = int(re.search(rb"/Root\s+(\d+)", trailer)[1])

    offsets: dict[int, int] = {}
    lines = data[xref_at:data.index(b"trailer", xref_at)].split(b"\n")[1:]
    number = 0
    for line in lines:
        parts = line.split()
        if len(parts) == 2:
            number = int(parts[0])
        elif len(parts) == 3:
            if parts[2] == b"n":
                offsets[number] = int(parts[0])
            number += 1

    def body(num: int) -> bytes:
        at = offsets[num]
        return data[data.index(b"obj", at) + 3:data.index(b"endobj", at)].strip()

    def kids(num: int) -> list[int]:
        obj = body(num)
        if re.search(rb"/Type\s*/Page(?![s])", obj):
            return [num]
        found = re.search(rb"/Kids\s*\[([^\]]*)\]", obj)
        return [p for k in re.findall(rb"(\d+)\s+0\s+R", found[1]) for p in kids(int(k))]

    catalog = body(root)
    if b"/AcroForm" in catalog:
        raise NotSupported("the PDF already has fill-in fields")
    page_ids = kids(int(re.search(rb"/Pages\s+(\d+)\s+0\s+R", catalog)[1]))
    if len(page_ids) != len(pages):
        raise NotSupported("page tree does not match the page count")

    new: dict[int, bytes] = {}
    next_id = size

    def add(obj: bytes) -> int:
        nonlocal next_id
        new[next_id] = obj
        next_id += 1
        return next_id - 1

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    field_ids: list[int] = []
    for page, page_id in zip(pages, page_ids):
        page_obj = body(page_id)
        if b"/Annots" in page_obj:
            raise NotSupported("a page already has annotations")
        mine, covers = [], []

        def point(x: float, y: float) -> tuple[float, float]:
            return x / pdfread.MM, (page.height - y) / pdfread.MM

        for n, cell in enumerate(_wanted(page)):
            x0, y0, x1, y1 = cell["box"]
            rect = [*point(x0, y1), *point(x1, y0)]
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            size_pt = cell["size"] / pdfread.MM
            drawn = [b"BT /Helv %.2f Tf 0 g" % size_pt]
            for text, tx, baseline in cell["lines"]:
                px, py = point(tx, baseline)
                drawn.append(b"1 0 0 1 %.2f %.2f Tm %s Tj" % (px - rect[0], py - rect[1], _literal(text)))
            drawn.append(b"ET")
            appearance = add(_stream(
                b"/Type /XObject /Subtype /Form /BBox [0 0 %.2f %.2f] /Resources << /Font << /Helv %d 0 R >> >>"
                % (width, height, font), b"\n".join(drawn)))
            for cx0, cy0, cx1, cy1 in cell["covers"]:
                ax, ay = point(cx0, cy1)
                covers.append(b"%.2f %.2f %.2f %.2f re" % (ax, ay, (cx1 - cx0) / pdfread.MM, (cy1 - cy0) / pdfread.MM))
            value = _hex(cell["text"])
            mine.append(add(
                b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (jce.%d.%03d) /V %s /DV %s /TU %s"
                b" /Rect [%.2f %.2f %.2f %.2f] /DA (/Helv %.2f Tf 0 g) /Q %d /Ff %d /F 4 /P %d 0 R"
                b" /AP << /N %d 0 R >> >>"
                % (page.number, n, value, value, value, *rect, size_pt, 1 if cell["centred"] else 0,
                   4096 if len(cell["lines"]) > 1 else 0, page_id, appearance)))
        field_ids += mine
        if not mine:
            continue
        found = re.search(rb"/Contents\s*(\[[^\]]*\]|\d+\s+0\s+R)", page_obj)
        if not found:
            raise NotSupported("a page has no content stream")
        before = add(_stream(b"", b"q"))
        after = add(_stream(b"", b"Q\nq 1 g\n" + b"\n".join(covers) + b"\nf Q"))
        contents = b"/Contents [ %d 0 R %s %d 0 R ]" % (before, found[1].strip(b"[] \r\n"), after)
        page_obj = page_obj[:found.start()] + contents + page_obj[found.end():]
        refs = b" ".join(b"%d 0 R" % i for i in mine)
        new[page_id] = page_obj[:page_obj.rindex(b">>")] + b" /Annots [ " + refs + b" ] >>"
    refs = b" ".join(b"%d 0 R" % i for i in field_ids)
    form = add(b"<< /Fields [ %s ] /DR << /Font << /Helv %d 0 R >> >> /DA (/Helv 9 Tf 0 g) >>" % (refs, font))
    new[root] = catalog[:catalog.rindex(b">>")] + b" /AcroForm %d 0 R >>" % form

    out = bytearray(data if data.endswith(b"\n") else data + b"\n")
    written: dict[int, int] = {}
    for num in sorted(new):
        written[num] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (num, new[num])
    table_at = len(out)
    out += b"xref\n"
    for num in sorted(written):
        out += b"%d 1\n%010d 00000 n \n" % (num, written[num])
    extra = b""
    for key in (b"Info", b"ID"):
        found = re.search(rb"/" + key + rb"\s*(\d+\s+0\s+R|\[[^\]]*\])", trailer)
        if found:
            extra += b" /%s %s" % (key, found[1])
    out += b"trailer\n<< /Size %d /Root %d 0 R /Prev %d%s >>\nstartxref\n%d\n%%%%EOF\n" % (
        next_id, root, xref_at, extra, table_at)
    target.write_bytes(bytes(out))
    return len(field_ids)
