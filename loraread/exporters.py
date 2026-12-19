"""Export a conversation/channel log to md, txt, csv, docx or pdf."""
from __future__ import annotations

import csv
import io
import re
import time
from datetime import datetime
from pathlib import Path

from .db import Database

FORMATS = ("md", "txt", "csv", "docx", "pdf")


def _ts(t: float | None) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else ""


def _rows(db: Database, conv: str, my_id: str | None, since: float | None, until: float | None) -> list[dict]:
    rows = db.conversation_messages(conv, my_id, since=since, until=until)
    names: dict[str, str] = {}

    def name(nid):
        if nid not in names:
            names[nid] = db.node_name(nid)
        return names[nid]

    out = []
    for r in rows:
        out.append({
            "time": _ts(r["rx_time"]),
            "direction": r["direction"],
            "from": r.get("sender_name") or (name(r["from_id"]) if r["from_id"]
                                             else "me" if r["direction"] == "out" else "?"),
            "from_id": r["from_id"] or "",
            "to": name(r["to_id"]),
            "to_id": r["to_id"] or "",
            "channel": r["channel"],
            "type": "DM" if r["is_dm"] else "channel",
            "text": r["text"] or "",
            "snr": r["snr"] if r["snr"] is not None else "",
            "rssi": r["rssi"] if r["rssi"] is not None else "",
            "hops": r["hops"] if r["hops"] is not None else "",
            "status": r["status"] or "",
            "source": r["source"] or "",
        })
    return out


def conversation_title(db: Database, conv: str) -> str:
    kind, _, key = conv.partition(":")
    if kind == "dm":
        return f"DM with {db.node_name(key)} ({key})"
    if kind == "ch":
        return f"Channel {key}" + (" (primary)" if key == "0" else "")
    return "All messages"


def _line(r: dict) -> str:
    meta = []
    if r["direction"] == "in":
        if r["snr"] != "":
            meta.append(f"SNR {r['snr']}")
        if r["hops"] != "":
            meta.append(f"{r['hops']} hop(s)")
    else:
        meta.append(f"{r['source']}, {r['status']}")
    return f"[{r['time']}] {r['from']} -> {r['to']}: {r['text']}" + (f"  ({', '.join(meta)})" if meta else "")


def export(db: Database, conv: str, fmt: str, out_dir: Path, my_id: str | None = None,
           since: float | None = None, until: float | None = None) -> Path:
    if fmt not in FORMATS:
        raise ValueError(f"format must be one of {FORMATS}")
    rows = _rows(db, conv, my_id, since, until)
    title = conversation_title(db, conv)
    out_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", conv).strip("_")
    path = out_dir / f"loraread_{slug}_{time.strftime('%Y%m%d_%H%M%S')}.{fmt}"
    generated = f"Exported by LoRaRead on {_ts(time.time())} - {len(rows)} message(s)"
    {"md": _md, "txt": _txt, "csv": _csv, "docx": _docx, "pdf": _pdf}[fmt](path, title, generated, rows)
    return path


def _md(path: Path, title: str, generated: str, rows: list[dict]) -> None:
    lines = [f"# {title}", "", f"_{generated}_", ""]
    day = None
    for r in rows:
        d = r["time"][:10]
        if d != day:
            lines += ["", f"## {d}", ""]
            day = d
        who = "**me**" if r["direction"] == "out" else f"**{r['from']}**"
        text = r["text"].replace("\n", " ")
        meta = f" _(SNR {r['snr']}, {r['hops']} hops)_" if r["direction"] == "in" and r["snr"] != "" else ""
        if r["direction"] == "out":
            meta = f" _({r['source']}, {r['status']})_"
        lines.append(f"- `{r['time'][11:]}` {who}: {text}{meta}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _txt(path: Path, title: str, generated: str, rows: list[dict]) -> None:
    lines = [title, "=" * len(title), generated, ""] + [_line(r) for r in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _csv(path: Path, title: str, generated: str, rows: list[dict]) -> None:
    cols = ["time", "direction", "type", "channel", "from", "from_id", "to", "to_id", "text",
            "snr", "rssi", "hops", "status", "source"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8-sig", newline="")


def _docx(path: Path, title: str, generated: str, rows: list[dict]) -> None:
    from docx import Document
    from docx.shared import Pt, RGBColor

    doc = Document()
    doc.add_heading(title, level=1)
    p = doc.add_paragraph(generated)
    p.runs[0].italic = True
    day = None
    for r in rows:
        d = r["time"][:10]
        if d != day:
            doc.add_heading(d, level=2)
            day = d
        para = doc.add_paragraph()
        t = para.add_run(r["time"][11:] + "  ")
        t.font.size = Pt(8)
        t.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
        who = para.add_run(("me" if r["direction"] == "out" else r["from"]) + ": ")
        who.bold = True
        if r["direction"] == "out":
            who.font.color.rgb = RGBColor(0x1F, 0x6F, 0xB2)
        para.add_run(r["text"])
        if r["direction"] == "in" and r["snr"] != "":
            m = para.add_run(f"  (SNR {r['snr']}, {r['hops']} hops)")
            m.font.size = Pt(8)
            m.font.color.rgb = RGBColor(0x80, 0x80, 0x80)
    doc.save(str(path))


def _pdf(path: Path, title: str, generated: str, rows: list[dict]) -> None:
    from xml.sax.saxutils import escape

    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    styles = getSampleStyleSheet()
    msg = ParagraphStyle("msg", parent=styles["BodyText"], fontSize=9.5, leading=12.5, spaceAfter=3)
    story = [Paragraph(escape(title), styles["Title"]), Paragraph(f"<i>{escape(generated)}</i>", styles["Normal"]),
             Spacer(1, 0.2 * inch)]
    day = None
    for r in rows:
        d = r["time"][:10]
        if d != day:
            story.append(Paragraph(d, styles["Heading3"]))
            day = d
        who = "me" if r["direction"] == "out" else r["from"]
        color = "#1F6FB2" if r["direction"] == "out" else "#000000"
        meta = f" <font size=7 color='#888888'>(SNR {r['snr']}, {r['hops']} hops)</font>" \
            if r["direction"] == "in" and r["snr"] != "" else ""
        story.append(Paragraph(
            f"<font size=7 color='#888888'>{r['time'][11:]}</font>&nbsp;&nbsp;"
            f"<font color='{color}'><b>{escape(who)}:</b></font> {escape(r['text'])}{meta}", msg))
    SimpleDocTemplate(str(path), pagesize=letter, title=title, author="LoRaRead",
                      leftMargin=0.75 * inch, rightMargin=0.75 * inch).build(story)
