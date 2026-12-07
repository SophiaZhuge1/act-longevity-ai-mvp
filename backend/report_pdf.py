from __future__ import annotations

from pathlib import Path
from math import sin, cos, pi
from reportlab.graphics.shapes import Drawing, Polygon, Line, String

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from scoring import PUBLIC_SCORE_LABELS


REPORT_DIR = Path(__file__).resolve().parent / "data" / "reports"
REPORT_DIR.mkdir(parents=True, exist_ok=True)

PUBLIC_SCORE_KEYS = list(PUBLIC_SCORE_LABELS.items())


def create_pdf_report(record: dict) -> Path:
    profile = record.get("profile", {})
    user_id = record.get("user_id", "report")
    name = profile.get("name") or "ACT member"
    path = REPORT_DIR / f"{user_id}-act-healthy-longevity-report.pdf"

    doc = SimpleDocTemplate(
        str(path),
        pagesize=A4,
        rightMargin=46,
        leftMargin=46,
        topMargin=44,
        bottomMargin=44,
        title=f"ACT Healthy Longevity Report - {name}",
    )
    styles = getSampleStyleSheet()
    styles["Title"].textColor = colors.HexColor("#062838")
    styles["Heading2"].textColor = colors.HexColor("#062838")
    styles["BodyText"].fontSize = 10.5
    styles["BodyText"].leading = 14

    story = [
        Paragraph("ACT Healthy Longevity Report", styles["Title"]),
        Paragraph(f"Prepared for {escape_text(name)}", styles["Heading2"]),
        Paragraph(
            "This is a wellness summary, not a diagnosis. It is designed to help you notice priorities for support, prevention opportunities and points to discuss with a doctor or trusted professional.",
            styles["BodyText"],
        ),
        Spacer(1, 14),
        Paragraph("Healthy Longevity Profile", styles["Heading2"]),
        spider_chart(record.get("scores", {})),
        score_table(record.get("scores", {})),
        Spacer(1, 12),
        Paragraph("Plain-English Summary", styles["Heading2"]),
        Paragraph(escape_text(record.get("persona", "")), styles["BodyText"]),
    ]

    add_section(story, styles, "Clinical Risks to Discuss First", record.get("clinical_risks", []))
    add_section(story, styles, "Your Three Priorities", record.get("selected_priorities", []))

    if record.get("report_tier") == "paid":
        add_section(story, styles, "Comprehensive Personalised Recommendations", record.get("recommendations", []))
        add_section(story, styles, "Support Priorities", record.get("support_priorities", []))
        add_section(story, styles, "Prevention Opportunities", record.get("prevention_opportunities", []))
    else:
        story += [Spacer(1, 10), KeepTogether([Paragraph("Unlock your full plan", styles["Heading2"]),
                  Paragraph("Subscribe to ACT Wellness Membership online to unlock comprehensive personalised recommendations and practical next steps.", styles["BodyText"])])]
    doc.build(story)
    return path


def score_table(scores: dict) -> Table:
    rows = [["Dimension", "Score"]]
    rows.extend([[label, f"{scores.get(key, 0)}/100"] for key, label in PUBLIC_SCORE_KEYS])
    table = Table(rows, colWidths=[330, 90])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e7f5f6")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#062838")),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#d8ddd5")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#fbfbf6")]),
        ("PADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def add_section(story: list, styles, title: str, items: list[dict]) -> None:
    story.append(Spacer(1, 12))
    story.append(Paragraph(title, styles["Heading2"]))
    if not items:
        story.append(Paragraph("No major items were identified from the current answers.", styles["BodyText"]))
        return
    for item in items:
        heading = escape_text(item.get("title", "Item"))
        body = escape_text(item.get("body") or item.get("detail", ""))
        story.append(KeepTogether([Paragraph(f"<b>{heading}</b>", styles["BodyText"]),
                                    Paragraph(body, styles["BodyText"]), Spacer(1, 6)]))


def escape_text(value: str) -> str:
    return (value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def spider_chart(scores: dict) -> Drawing:
    drawing = Drawing(460, 215)
    cx, cy, radius = 230, 108, 70
    angles = [pi / 2 + i * 2 * pi / 5 for i in range(5)]
    def points(scale):
        return [v for a in angles for v in (cx + radius * scale * cos(a), cy + radius * scale * sin(a))]
    for scale in (.25, .5, .75, 1):
        drawing.add(Polygon(points(scale), fillColor=None, strokeColor=colors.HexColor("#cbd5d8"), strokeWidth=.6))
    polygon = []
    for (key, label), angle in zip(PUBLIC_SCORE_KEYS, angles):
        x, y = cx + radius * cos(angle), cy + radius * sin(angle)
        drawing.add(Line(cx, cy, x, y, strokeColor=colors.HexColor("#cbd5d8")))
        value = max(0, min(100, float(scores.get(key, 0)))) / 100
        polygon += [cx + radius * value * cos(angle), cy + radius * value * sin(angle)]
        drawing.add(String(cx + (radius + 27) * cos(angle), cy + (radius + 27) * sin(angle), label, textAnchor="middle", fontSize=9))
    drawing.add(Polygon(polygon, fillColor=colors.Color(.18, .55, .48, alpha=.25), strokeColor=colors.HexColor("#2f675a"), strokeWidth=2))
    return drawing
