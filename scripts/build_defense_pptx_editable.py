"""Build a native, editable, high-fidelity version of the defense deck.

Run with:
    uv run --with python-pptx python scripts/build_defense_pptx_editable.py
"""

from __future__ import annotations

# ruff: noqa: E501
import html
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lxml import etree
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

# ---------------------------------------------------------------------------
# Geometry and palette: 1600 x 900 CSS px canvas mapped onto 13.333 x 7.5 in.
# ---------------------------------------------------------------------------
PX = 7620  # EMU per canvas pixel (12192000 / 1600)
SLIDE_W = 1600
SLIDE_H = 900

INK = "182830"
INK_SOFT = "344A52"
MUTED = "62747A"
FAINT = "93A1A3"
CARD = "FFFDF8"
LINE = "D7E0DC"
LINE_SOFT = "E6ECE9"
TEAL = "0E4652"
TEAL2 = "1B7374"
TEAL3 = "2A8C82"
TEAL_SOFT = "E4F0ED"
AMBER = "D9783F"
AMBER_DEEP = "B65A2A"
AMBER_SOFT = "FBEFDF"
YELLOW = "F0C36A"
SLATE = "445D66"
SLATE_SOFT = "E9EEF0"
DARK_BOX = "0E3540"
CREAM = "FFFDF7"
DANGER = "B4553F"

SERIF = "Noto Serif CJK SC"
SANS = "Noto Sans CJK SC"
MONO = "DejaVu Sans Mono"
NUM = "Noto Serif CJK SC"


def E(value: float) -> Emu:
    """Convert canvas pixels to EMU."""
    return Emu(round(value * PX))


def FS(px: float) -> Pt:
    """Convert CSS pixels to points on the 13.333 in slide."""
    return Pt(round(px * 0.6, 2))


def rgb(value: str) -> RGBColor:
    """Create an RGB color from a six-digit hex string."""
    return RGBColor.from_string(value)


def _set_alpha(srgb: Any, alpha: float) -> None:
    for old in srgb.findall(qn("a:alpha")):
        srgb.remove(old)
    node = etree.SubElement(srgb, qn("a:alpha"))
    node.set("val", str(max(0, min(100000, round(alpha * 100000)))))


def _strip_theme_style(shape: Any) -> None:
    """Remove theme style references (especially inherited shadows)."""
    element = shape._element
    style = element.find(qn("p:style"))
    if style is not None:
        element.remove(style)
    sp_pr = element.spPr
    for old in sp_pr.findall(qn("a:effectLst")):
        sp_pr.remove(old)
    etree.SubElement(sp_pr, qn("a:effectLst"))


def _solid_fill(shape: Any, color: str, alpha: float) -> None:
    shape.fill.solid()
    shape.fill.fore_color.rgb = rgb(color)
    if alpha < 1.0:
        srgb = shape.fill.fore_color._xFill.find(qn("a:srgbClr"))
        _set_alpha(srgb, alpha)


def _set_line(
    shape: Any,
    color: str | None,
    width: float = 1.0,
    alpha: float = 1.0,
    dash: bool = False,
) -> None:
    if color is None:
        shape.line.fill.background()
        return
    shape.line.color.rgb = rgb(color)
    shape.line.width = Pt(round(width * 0.6, 2))
    if alpha < 1.0:
        srgb = shape.line.color._xFill.find(qn("a:srgbClr"))
        _set_alpha(srgb, alpha)
    if dash:
        shape.line.dash_style = MSO_LINE.DASH


def rect(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill: str | None = None,
    fill_alpha: float = 1.0,
    line: str | None = None,
    line_alpha: float = 1.0,
    line_width: float = 1.0,
    radius: float = 0.0,
    gradient: tuple[str, str, float] | None = None,
    rotation: float = 0.0,
    dash: bool = False,
) -> Any:
    """Add a rectangle or rounded rectangle."""
    if radius > 0:
        shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, E(x), E(y), E(w), E(h))
        shape.adjustments[0] = min(0.5, radius / max(1.0, min(w, h)))
    else:
        shape = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, E(x), E(y), E(w), E(h))
    if gradient is not None:
        shape.fill.gradient()
        stops = shape.fill.gradient_stops
        stops[0].color.rgb = rgb(gradient[0])
        stops[0].position = 0.0
        stops[1].color.rgb = rgb(gradient[1])
        stops[1].position = 1.0
        shape.fill.gradient_angle = gradient[2]
    elif fill is None:
        shape.fill.background()
    else:
        _solid_fill(shape, fill, fill_alpha)
    _set_line(shape, line, line_width, line_alpha, dash)
    if rotation:
        shape.rotation = rotation
    _strip_theme_style(shape)
    if shape.has_text_frame:
        shape.text_frame.text = ""
    return shape


def oval(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    *,
    fill: str | None = None,
    fill_alpha: float = 1.0,
    line: str | None = None,
    line_alpha: float = 1.0,
    line_width: float = 1.0,
) -> Any:
    """Add an oval."""
    shape = slide.shapes.add_shape(MSO_SHAPE.OVAL, E(x), E(y), E(w), E(h))
    if fill is None:
        shape.fill.background()
    else:
        _solid_fill(shape, fill, fill_alpha)
    _set_line(shape, line, line_width, line_alpha)
    _strip_theme_style(shape)
    return shape


def line(
    slide: Any,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    *,
    color: str = LINE,
    width: float = 1.0,
    alpha: float = 1.0,
    dash: bool = False,
    arrow: bool = False,
) -> Any:
    """Add a straight connector line."""
    shape = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, E(x1), E(y1), E(x2), E(y2))
    _set_line(shape, color, width, alpha, dash)
    if arrow:
        ln = shape.line._get_or_add_ln()
        tail = etree.SubElement(ln, qn("a:tailEnd"))
        tail.set("type", "triangle")
        tail.set("w", "med")
        tail.set("len", "med")
    _strip_theme_style(shape)
    return shape


def _apply_run_style(run: Any, style: dict[str, Any]) -> None:
    font_name = style.get("font", SANS)
    font = run.font
    font.name = font_name
    font.size = FS(style.get("size", 16))
    font.bold = style.get("bold", False)
    font.italic = style.get("italic", False)
    font.color.rgb = rgb(style.get("color", INK))
    alpha = style.get("alpha", 1.0)
    if alpha < 1.0:
        srgb = font.color._xFill.find(qn("a:srgbClr"))
        _set_alpha(srgb, alpha)
    rpr = run._r.get_or_add_rPr()
    for tag in ("a:ea", "a:cs"):
        node = rpr.find(qn(tag))
        if node is None:
            node = etree.SubElement(rpr, qn(tag))
        node.set("typeface", font_name)


def rich_text(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    paragraphs: Sequence[dict[str, Any]],
    *,
    align: str = "left",
    valign: str = "top",
    margins: tuple[float, float, float, float] = (0, 0, 0, 0),
    rotation: float = 0.0,
) -> Any:
    """Add a text box from paragraph specs.

    Each paragraph is a dict with ``runs``: a sequence of ``(text, style)``
    tuples, plus optional ``align``, ``line_spacing``, ``space_before`` and
    ``space_after`` (px).
    """
    box = slide.shapes.add_textbox(E(x), E(y), E(w), E(h))
    tf = box.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    tf.margin_left = E(margins[0])
    tf.margin_right = E(margins[1])
    tf.margin_top = E(margins[2])
    tf.margin_bottom = E(margins[3])
    tf.vertical_anchor = {
        "top": MSO_ANCHOR.TOP,
        "middle": MSO_ANCHOR.MIDDLE,
        "bottom": MSO_ANCHOR.BOTTOM,
    }[valign]
    for index, spec in enumerate(paragraphs):
        para = tf.paragraphs[0] if index == 0 else tf.add_paragraph()
        para.alignment = {
            "left": PP_ALIGN.LEFT,
            "center": PP_ALIGN.CENTER,
            "right": PP_ALIGN.RIGHT,
            "justify": PP_ALIGN.JUSTIFY,
        }[spec.get("align", align)]
        para.line_spacing = spec.get("line_spacing", 1.25)
        para.space_before = FS(spec.get("space_before", 0))
        para.space_after = FS(spec.get("space_after", 0))
        for text, style in spec["runs"]:
            run = para.add_run()
            run.text = text
            _apply_run_style(run, style)
    if rotation:
        box.rotation = rotation
    return box


def text(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    content: str,
    *,
    size: float = 16,
    color: str = INK,
    font: str = SANS,
    bold: bool = False,
    align: str = "left",
    valign: str = "top",
    line_spacing: float = 1.25,
    alpha: float = 1.0,
    space_after: float = 0,
    rotation: float = 0.0,
) -> Any:
    """Add a single-style text box; newline characters create paragraphs."""
    style = {
        "size": size,
        "color": color,
        "font": font,
        "bold": bold,
        "alpha": alpha,
    }
    paragraphs = [
        {
            "runs": [(part, style)],
            "line_spacing": line_spacing,
            "space_after": space_after,
        }
        for part in content.split("\n")
    ]
    return rich_text(
        slide,
        x,
        y,
        w,
        h,
        paragraphs,
        align=align,
        valign=valign,
        rotation=rotation,
    )


def pill(
    slide: Any,
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    *,
    fill: str = TEAL_SOFT,
    color: str = TEAL,
    size: float = 13,
    bold: bool = True,
    line: str | None = None,
    line_alpha: float = 1.0,
    font: str = SANS,
) -> Any:
    """Add a pill-shaped label."""
    rect(
        slide,
        x,
        y,
        w,
        h,
        fill=fill,
        line=line,
        line_alpha=line_alpha,
        radius=h / 2,
    )
    return text(
        slide,
        x,
        y,
        w,
        h,
        label,
        size=size,
        color=color,
        bold=bold,
        font=font,
        align="center",
        valign="middle",
        line_spacing=1.0,
    )


def text_width_estimate(content: str, size: float) -> float:
    """Rough pixel width estimate for CJK/Latin mixed labels."""
    total = 0.0
    for char in content:
        total += size * (0.56 if ord(char) < 128 else 1.0)
    return total


# ---------------------------------------------------------------------------
# Shared slide chrome
# ---------------------------------------------------------------------------
def new_slide(prs: Any) -> Any:
    return prs.slides.add_slide(prs.slide_layouts[6])


def add_light_background(slide: Any) -> None:
    rect(
        slide,
        0,
        0,
        SLIDE_W,
        SLIDE_H,
        gradient=("FBF9F3", "F5F0E5", 90),
    )
    # Soft radial-like glows approximated with translucent ovals.
    oval(slide, 1260, -180, 560, 560, fill=TEAL3, fill_alpha=0.07)
    oval(slide, -160, 690, 500, 400, fill=AMBER, fill_alpha=0.06)
    # Decorative compass rings at top right.
    oval(slide, 1260, -170, 440, 440, line=TEAL, line_alpha=0.08, line_width=1)
    oval(slide, 1310, -120, 340, 340, line=TEAL, line_alpha=0.06, line_width=1)


def add_dark_background(slide: Any, *, cover: bool = False) -> None:
    rect(slide, 0, 0, SLIDE_W, SLIDE_H, gradient=("07232D", "10505A", 45))
    oval(slide, 1080, -180, 560, 560, fill=YELLOW, fill_alpha=0.14)
    oval(slide, 1150, -110, 360, 360, line=CREAM, line_alpha=0.10, line_width=1)
    oval(slide, 1080, -180, 560, 560, line=CREAM, line_alpha=0.08, line_width=1)
    oval(slide, -300, 650, 680, 500, fill=TEAL3, fill_alpha=0.10)
    if cover:
        # Decorative route line and nodes.
        line(slide, 62, 642, 560, 592, color=YELLOW, width=1.4, alpha=0.4, dash=True)
        line(slide, 560, 592, 1180, 610, color=YELLOW, width=1.4, alpha=0.3, dash=True)
        oval(slide, 56, 636, 12, 12, fill=YELLOW)
        oval(slide, 50, 630, 24, 24, line=YELLOW, line_alpha=0.35)
        oval(slide, 1174, 604, 12, 12, fill=YELLOW)
    else:
        line(slide, 62, 700, 620, 640, color=YELLOW, width=1.4, alpha=0.3, dash=True)
        line(slide, 620, 640, 1200, 650, color=YELLOW, width=1.4, alpha=0.22, dash=True)
        oval(slide, 56, 694, 12, 12, fill=YELLOW)
        oval(slide, 1194, 644, 12, 12, fill=YELLOW)


def add_header(slide: Any, kicker: str, title: str, subtitle: str) -> None:
    rect(slide, 76, 62, 28, 2, fill=AMBER, radius=1)
    text(slide, 115, 50, 1200, 24, kicker, size=15, color=TEAL2, bold=True)
    text(slide, 76, 78, 1448, 62, title, size=46, color=INK, font=SERIF, bold=True)
    text(
        slide,
        76,
        142,
        1448,
        34,
        subtitle,
        size=19,
        color=MUTED,
        line_spacing=1.3,
    )


def add_footer(slide: Any, time_hint: str, page_no: int, *, dark: bool = False) -> None:
    if dark:
        line(slide, 76, 824, 1524, 824, color=CREAM, width=1, alpha=0.13)
        left_color, left_alpha = CREAM, 0.52
        hint_color, page_color = CREAM, YELLOW
        hint_alpha = 0.55
    else:
        line(slide, 76, 838, 1524, 838, color=TEAL, width=1, alpha=0.12)
        left_color, left_alpha = FAINT, 1.0
        hint_color, page_color = MUTED, TEAL
        hint_alpha = 1.0
    text(
        slide,
        76,
        848,
        900,
        20,
        "Travel Agent · 可复核的旅行规划 Agent",
        size=13,
        color=left_color,
        alpha=left_alpha,
    )
    rich_text(
        slide,
        1100,
        846,
        424,
        22,
        [
            {
                "runs": [
                    (f"建议 {time_hint}", {"size": 13, "color": hint_color, "alpha": hint_alpha}),
                    ("    ", {"size": 13, "color": hint_color}),
                    (f"{page_no:02d} / 11", {"size": 15, "color": page_color, "font": NUM}),
                ],
                "align": "right",
                "line_spacing": 1.0,
            }
        ],
        align="right",
    )


def add_notes(slide: Any, time_hint: str, title: str, notes: str) -> None:
    slide.notes_slide.notes_text_frame.text = f"建议用时 {time_hint}｜{title}\n\n{notes}"


# ---------------------------------------------------------------------------
# Slide 1 — Cover
# ---------------------------------------------------------------------------
def build_cover(prs: Any) -> None:
    slide = new_slide(prs)
    add_dark_background(slide, cover=True)

    # Brand
    rect(slide, 76, 42, 40, 40, gradient=("E58A45", "F0C36A", 45), radius=12)
    text(slide, 76, 42, 40, 40, "◎", size=22, color="40200B", align="center", valign="middle")
    rich_text(
        slide,
        128,
        42,
        520,
        40,
        [
            {
                "runs": [
                    ("行迹 ", {"size": 22, "color": CREAM, "font": SERIF, "bold": True}),
                    (
                        "TRAVEL AGENT",
                        {"size": 11.5, "color": CREAM, "alpha": 0.55, "bold": True},
                    ),
                ],
                "valign": "middle",
                "line_spacing": 1.0,
            }
        ],
        valign="middle",
    )
    rect(
        slide,
        1340,
        42,
        184,
        34,
        fill=CREAM,
        fill_alpha=0.05,
        line=CREAM,
        line_alpha=0.17,
        radius=17,
    )
    text(
        slide,
        1340,
        42,
        184,
        34,
        "项目答辩 · 2026.12",
        size=14,
        color=CREAM,
        alpha=0.62,
        align="center",
        valign="middle",
    )

    # Left copy
    line(slide, 76, 246, 102, 246, color=YELLOW, width=1.2)
    text(
        slide,
        112,
        234,
        700,
        26,
        "基于 LangGraph 的多 Agent 旅行规划系统",
        size=15,
        color=YELLOW,
        bold=True,
    )
    rich_text(
        slide,
        76,
        272,
        820,
        220,
        [
            {
                "runs": [("可复核的", {"size": 88, "color": CREAM, "font": SERIF, "bold": True})],
                "line_spacing": 1.05,
            },
            {
                "runs": [
                    ("旅行规划", {"size": 88, "color": YELLOW, "font": SERIF, "bold": True}),
                    (" Agent", {"size": 88, "color": CREAM, "font": SERIF, "bold": True}),
                ],
                "line_spacing": 1.05,
            },
        ],
    )
    text(
        slide,
        76,
        502,
        690,
        96,
        "让旅行事实可追溯、硬约束可计算、\n副作用可审批、失败可恢复。",
        size=23,
        color=CREAM,
        alpha=0.82,
        line_spacing=1.5,
    )
    chips = [("3 个 Agent 协作", 168), ("5 类 MCP 数据源", 174), ("8 文件交付包", 144)]
    chip_x = 76
    for label, width in chips:
        rect(
            slide,
            chip_x,
            626,
            width,
            36,
            fill=CREAM,
            fill_alpha=0.06,
            line=CREAM,
            line_alpha=0.16,
            radius=18,
        )
        rich_text(
            slide,
            chip_x + 12,
            626,
            width - 20,
            36,
            [
                {
                    "runs": [
                        ("• ", {"size": 14, "color": YELLOW, "bold": True}),
                        (label, {"size": 14, "color": CREAM, "alpha": 0.86}),
                    ],
                    "line_spacing": 1.0,
                }
            ],
            valign="middle",
        )
        chip_x += width + 12

    # Right trip dossier card
    rect(
        slide,
        864,
        204,
        648,
        548,
        fill=CREAM,
        fill_alpha=0.08,
        line=CREAM,
        line_alpha=0.18,
        radius=26,
    )
    text(slide, 892, 228, 400, 18, "TRIP DOSSIER · 01", size=11, color=CREAM, alpha=0.45, font=MONO)
    text(slide, 892, 246, 460, 46, "上海 → 杭州", size=34, color=CREAM, font=SERIF, bold=True)
    text(slide, 892, 296, 430, 24, "2 天 · 2 人 · 预算 ¥3,000", size=15, color=CREAM, alpha=0.62)
    pill(slide, 1396, 230, 92, 30, "● 待审批", fill="E58A45", color="49240D", size=13)
    line(slide, 892, 330, 1484, 330, color=CREAM, alpha=0.12)
    line(slide, 908, 362, 908, 686, color=CREAM, alpha=0.16)
    steps = [
        ("需求澄清", "上海 → 杭州 · 2 天 · 2 人 · 自然风光", "Planner", "done"),
        ("并行查数", "12306 · 高德 · 飞猪 · Trip.com · Tavily", "Research", "done"),
        ("独立校验", "hard_errors = 0 · warnings = 6", "Validator", "done"),
        ("等待你的审批", "save-itinerary · revision 1", "interrupt", "active"),
        ("原子写入交付包", "8 个文件 · SHA-256 manifest", "save", "pending"),
    ]
    for index, (title, sub, role, state) in enumerate(steps):
        top = 346 + index * 66
        if state == "done":
            oval(slide, 896, top + 4, 24, 24, fill=TEAL3)
            text(
                slide,
                896,
                top + 4,
                24,
                24,
                "✓",
                size=13,
                color=CREAM,
                bold=True,
                align="center",
                valign="middle",
            )
        elif state == "active":
            oval(slide, 890, top - 2, 36, 36, line=YELLOW, line_alpha=0.22)
            oval(slide, 896, top + 4, 24, 24, fill=YELLOW)
        else:
            oval(slide, 896, top + 4, 24, 24, line=CREAM, line_alpha=0.28)
        text(slide, 934, top - 2, 430, 24, title, size=16, color=CREAM, alpha=0.92, bold=True)
        text(slide, 934, top + 21, 450, 20, sub, size=13, color=CREAM, alpha=0.5)
        role_fill = CREAM
        role_alpha = 0.04
        role_line_alpha = 0.13
        role_color = YELLOW if state == "active" else CREAM
        role_color_alpha = 1.0 if state == "active" else 0.42
        rect(
            slide,
            1396,
            top + 6,
            88,
            22,
            fill=role_fill,
            fill_alpha=role_alpha,
            line=YELLOW if state == "active" else CREAM,
            line_alpha=0.35 if state == "active" else role_line_alpha,
            radius=11,
        )
        text(
            slide,
            1396,
            top + 6,
            88,
            22,
            role,
            size=10.5,
            color=role_color,
            alpha=role_color_alpha,
            font=MONO,
            align="center",
            valign="middle",
        )
    line(slide, 892, 700, 1484, 700, color=CREAM, alpha=0.12)
    oval(slide, 894, 716, 6, 6, fill="58C7A9")
    text(slide, 908, 707, 420, 22, "SQLite Checkpoint 已保存", size=12, color=CREAM, alpha=0.48)
    text(
        slide,
        1100,
        707,
        300,
        22,
        "content_hash · sha256:034e93dd…",
        size=11.5,
        color=CREAM,
        alpha=0.48,
        font=MONO,
        align="right",
    )

    # Floating badges
    rect(slide, 828, 154, 126, 64, fill="FFFAF0", radius=15, rotation=357)
    text(
        slide,
        828,
        160,
        126,
        30,
        "12 / 12",
        size=24,
        color=TEAL,
        font=NUM,
        bold=True,
        align="center",
    )
    text(slide, 828, 189, 126, 18, "固定评估集完成", size=11, color=MUTED, align="center")
    rect(slide, 1404, 704, 112, 58, fill="FFFAF0", radius=15, rotation=2)
    text(
        slide,
        1404,
        709,
        112,
        28,
        "0",
        size=24,
        color=AMBER_DEEP,
        font=NUM,
        bold=True,
        align="center",
    )
    text(slide, 1404, 735, 112, 16, "重复工具调用", size=11, color=MUTED, align="center")

    # Cover footer
    line(slide, 76, 824, 1524, 824, color=CREAM, alpha=0.12)
    text(
        slide,
        76,
        838,
        800,
        20,
        "Planner · Research · Validator + 确定性服务",
        size=13,
        color=CREAM,
        alpha=0.48,
    )
    text(
        slide,
        1000,
        838,
        524,
        20,
        "LangGraph · FastAPI · Vue 3 · MCP",
        size=13,
        color=CREAM,
        alpha=0.48,
        align="right",
    )


# ---------------------------------------------------------------------------
# Slide 2 — Why
# ---------------------------------------------------------------------------
def build_why(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "01 · 选题与目标",
        "为什么不是“聊天式行程生成器”？",
        "旅行规划真正难的不是写出漂亮文案，而是让每个事实与每次写入都可复核。",
    )
    problems = [
        (
            "01",
            "信息分散",
            "信息源",
            "▤",
            AMBER_SOFT,
            AMBER_DEEP,
            SLATE_SOFT,
            SLATE,
            "交通、天气、POI、酒店、攻略分散在 5 类数据源，人工核对成本高、时效难判断。",
        ),
        (
            "02",
            "模型会“编”",
            "真实性",
            "!",
            TEAL_SOFT,
            TEAL,
            AMBER_SOFT,
            AMBER_DEEP,
            "价格、余票、营业时间只靠模型记忆补全，很容易得到“看起来合理”的假事实。",
        ),
        (
            "03",
            "约束易漏",
            "硬约束",
            "↗",
            TEAL_SOFT,
            TEAL,
            SLATE_SOFT,
            SLATE,
            "预算超支、营业时间冲突、路线时间不够，需要确定性代码逐项把关，而不是靠语义感觉。",
        ),
        (
            "04",
            "写入无边界",
            "副作用",
            "▣",
            AMBER_SOFT,
            AMBER_DEEP,
            AMBER_SOFT,
            AMBER_DEEP,
            "没有审批、幂等与恢复，重试、驳回或进程重启都可能带来重复写入与不可追溯。",
        ),
    ]
    for index, item in enumerate(problems):
        num, title, tag, glyph, icon_bg, icon_fg, pill_bg, pill_fg, body = item
        x = 76 + (index % 2) * 386
        y = 196 + (index // 2) * 323
        w, h = 370, 307
        rect(slide, x, y, w, h, fill=CARD, line=LINE, radius=22)
        text(
            slide,
            x + w - 132,
            y + h - 92,
            108,
            80,
            num,
            size=72,
            color=TEAL,
            alpha=0.06,
            font=NUM,
            align="right",
            valign="bottom",
        )
        rect(slide, x + 24, y + 22, 42, 42, fill=icon_bg, radius=13)
        text(
            slide,
            x + 24,
            y + 22,
            42,
            42,
            glyph,
            size=21,
            color=icon_fg,
            bold=True,
            align="center",
            valign="middle",
        )
        pill(slide, x + w - 94, y + 27, 70, 25, tag, fill=pill_bg, color=pill_fg, size=12)
        text(slide, x + 24, y + 84, w - 48, 34, title, size=25, color=INK, font=SERIF, bold=True)
        text(slide, x + 24, y + 126, w - 56, 130, body, size=16.5, color=MUTED, line_spacing=1.55)

    # Answer panel
    rect(slide, 858, 196, 666, 630, gradient=("0B3440", "1A666B", 45), radius=26)
    oval(slide, 1240, 70, 400, 400, line=CREAM, line_alpha=0.06)
    oval(slide, 1290, 120, 300, 300, line=CREAM, line_alpha=0.10)
    text(slide, 890, 226, 400, 22, "我们的答案", size=13, color=YELLOW, bold=True)
    text(
        slide,
        890,
        250,
        602,
        100,
        "把 Agent 放进\n可复核的流程里",
        size=34,
        color=CREAM,
        font=SERIF,
        bold=True,
        line_spacing=1.25,
    )
    answers = [
        ("事实带证据", "来源、抓取时间、状态、查询参数与跳转链接", "⌕"),
        ("硬约束可计算", "预算、排程、时间冲突、证据与链接由代码检查", "✓"),
        ("副作用前审批", "结构化写参数绑定 revision，批准前不执行写工具", "▣"),
        ("失败可恢复", "SQLite 检查点 + 幂等 + 审计，支持跨进程恢复", "↻"),
    ]
    for index, (title, desc, glyph) in enumerate(answers):
        top = 360 + index * 78
        rect(
            slide,
            890,
            top,
            602,
            66,
            fill=CREAM,
            fill_alpha=0.065,
            line=CREAM,
            line_alpha=0.09,
            radius=15,
        )
        rect(slide, 904, top + 17, 32, 32, fill=YELLOW, fill_alpha=0.15, radius=10)
        text(
            slide,
            904,
            top + 17,
            32,
            32,
            glyph,
            size=16,
            color=YELLOW,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, 948, top + 10, 520, 24, title, size=16.5, color=CREAM, bold=True)
        text(slide, 948, top + 34, 530, 22, desc, size=14.5, color=CREAM, alpha=0.62)
    line(slide, 890, 700, 1492, 700, color=CREAM, alpha=0.13)
    text(
        slide,
        890,
        712,
        602,
        84,
        "“目标不是让模型看起来会规划，\n而是让结果可验证、过程可复盘。”",
        size=19,
        color=YELLOW,
        font=SERIF,
        line_spacing=1.45,
    )
    add_footer(slide, "1:00", 2)


# ---------------------------------------------------------------------------
# Slide 3 — Architecture
# ---------------------------------------------------------------------------
def build_architecture(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "02 · 系统架构",
        "3 个 Agent + 1 条确定性主链路",
        "Planner 负责编排与生成，Research 负责并行查数，Validator 独立审查；条件边控制修复与审批回边。",
    )

    # Flow panel
    rect(slide, 76, 196, 1448, 324, fill=CARD, line=LINE, radius=24)
    text(slide, 102, 213, 500, 24, "↗  LangGraph 主图 · 核心 7 步", size=15, color=TEAL, bold=True)
    legend = [
        (1088, TEAL3, "Planner"),
        (1170, AMBER, "Research"),
        (1255, SLATE, "Validator / 确定性"),
        (1418, "8A6630", "写工具"),
    ]
    for lx, color, label in legend:
        rect(slide, lx, 223, 8, 8, fill=color, radius=2)
        text(slide, lx + 13, 217, 150, 20, label, size=12.5, color=MUTED)

    nodes = [
        ("Planner", "01", "需求澄清", "clarify", "抽取约束 / 信息缺失时 interrupt", TEAL2, TEAL3),
        (
            "Research",
            "02",
            "并行查数",
            "research",
            "确定性工具 + 可选 ReAct 补缺口",
            AMBER_DEEP,
            AMBER,
        ),
        ("Planner", "03", "行程生成", "plan", "选候选 / 排程 / 预算 / 定向修复", TEAL2, TEAL3),
        (
            "确定性增强",
            "04",
            "高德增强",
            "enrich",
            "坐标 / 路线 / 链接 / 雨天备选 / 估算",
            TEAL2,
            TEAL3,
        ),
        ("Validator", "05", "独立校验", "validate", "语义审查 + 确定性硬约束", SLATE, SLATE),
        ("人工", "06", "用户审批", "approval", "interrupt · 展示结构化写参数", SLATE, SLATE),
        ("写工具", "07", "原子写包", "save", "save-itinerary · 8 文件交付包", "8A6630", "8A6630"),
    ]
    inner_x, inner_w = 102, 1396
    node_w = (inner_w - 6 * 22) / 7
    for index, (role, step, title, code, desc, role_color, accent) in enumerate(nodes):
        nx = inner_x + index * (node_w + 22)
        ny = 254
        rect(slide, nx, ny, node_w, 132, fill="FBFAF5", line=LINE, radius=16)
        rect(slide, nx + 1, ny, node_w - 2, 4, fill=accent, radius=2)
        text(slide, nx + 12, ny + 14, node_w - 24, 18, role, size=10.5, color=role_color, bold=True)
        text(
            slide,
            nx + node_w - 42,
            ny + 14,
            30,
            18,
            step,
            size=12,
            color=FAINT,
            font=NUM,
            align="right",
        )
        text(
            slide,
            nx + 12,
            ny + 34,
            node_w - 20,
            26,
            title,
            size=19,
            color=INK,
            font=SERIF,
            bold=True,
        )
        rect(
            slide, nx + 12, ny + 64, min(node_w - 24, 78), 20, fill=TEAL, fill_alpha=0.055, radius=5
        )
        text(
            slide,
            nx + 12,
            ny + 64,
            min(node_w - 24, 78),
            20,
            code,
            size=11,
            color=MUTED,
            font=MONO,
            align="center",
            valign="middle",
        )
        text(slide, nx + 12, ny + 90, node_w - 20, 38, desc, size=12, color=MUTED, line_spacing=1.3)
        if index < 6:
            text(
                slide,
                nx + node_w,
                ny + 52,
                22,
                24,
                "›",
                size=20,
                color=FAINT,
                bold=True,
                align="center",
            )

    branches = [
        (
            102,
            390,
            "⚠",
            "clarify → ask_clarification",
            "信息缺失时 interrupt 等用户回答；恢复后继续澄清",
        ),
        (
            504,
            491,
            "↻",
            "validate → repair → research / plan",
            "NEEDS_REPAIR 定向补查或重排；达修复上限附风险提示放行人工审批",
        ),
        (
            1007,
            491,
            "↻",
            "approval → repair（reject）",
            "驳回反馈写入状态，生成新 revision；最多 2 轮审批",
        ),
    ]
    for bx, bw, glyph, head, desc in branches:
        rect(
            slide,
            bx,
            402,
            bw,
            88,
            fill=AMBER_SOFT,
            fill_alpha=0.55,
            line=AMBER,
            line_alpha=0.2,
            radius=13,
        )
        rect(slide, bx + 12, 419, 26, 26, fill=AMBER_SOFT, radius=8)
        text(
            slide,
            bx + 12,
            419,
            26,
            26,
            glyph,
            size=14,
            color=AMBER_DEEP,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, bx + 48, 414, bw - 60, 22, head, size=13.5, color=INK, bold=True)
        text(slide, bx + 48, 438, bw - 60, 42, desc, size=12.5, color=MUTED, line_spacing=1.35)

    # Agent cards
    agents = [
        (
            76,
            TEAL3,
            TEAL_SOFT,
            TEAL,
            "✦",
            "Planner Agent",
            "ORCHESTRATE & GENERATE",
            "需求澄清、查询计划、行程/预算/排程生成；校验失败或用户驳回后做定向修复。",
            "✓ 不能自验自批，修复受上限约束",
            TEAL2,
        ),
        (
            564,
            AMBER,
            AMBER_SOFT,
            AMBER_DEEP,
            "⌕",
            "Research Agent",
            "RETRIEVE & NORMALIZE",
            "按计划并行调用 MCP 工具，统一归一化为带证据的事实；缺口时受控 ReAct 补查。",
            "✓ 只读工具白名单，不编造缺失结果",
            AMBER_DEEP,
        ),
        (
            1052,
            SLATE,
            SLATE_SOFT,
            SLATE,
            "◇",
            "Validator Agent",
            "REVIEW & LOCATE",
            "语义审查 + 调用确定性校验，输出硬错误、提醒与可定位的修复 gaps。",
            "✓ 只审查定位，不直接修改行程",
            SLATE,
        ),
    ]
    for ax, accent, icon_bg, icon_fg, glyph, name, en, desc, bound, bound_color in agents:
        rect(slide, ax, 542, 472, 188, fill=CARD, line=LINE, radius=20)
        rect(slide, ax, 562, 4, 148, fill=accent, radius=2)
        rect(slide, ax + 22, 562, 36, 36, fill=icon_bg, radius=11)
        text(
            slide,
            ax + 22,
            562,
            36,
            36,
            glyph,
            size=18,
            color=icon_fg,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, ax + 70, 558, 360, 28, name, size=21, color=INK, font=SERIF, bold=True)
        text(slide, ax + 70, 586, 360, 16, en, size=11, color=FAINT, bold=True)
        text(slide, ax + 22, 612, 430, 64, desc, size=15, color=MUTED, line_spacing=1.5)
        text(slide, ax + 22, 688, 430, 24, bound, size=12.5, color=bound_color, bold=True)

    # State strip
    rect(slide, 76, 758, 1448, 46, fill=TEAL, fill_alpha=0.055, line=LINE_SOFT, radius=14)
    text(
        slide,
        92,
        758,
        260,
        46,
        "ParentState · 8 个顶层字段",
        size=13,
        color=TEAL,
        bold=True,
        valign="middle",
    )
    fields = [
        "request",
        "research_task",
        "evidence",
        "candidates",
        "itinerary",
        "validation",
        "approval",
        "runtime",
    ]
    fx = 312.0
    for field in fields:
        fw = text_width_estimate(field, 12) + 16
        rect(slide, fx, 769, fw, 24, fill=CARD, fill_alpha=0.72, line=LINE_SOFT, radius=6)
        text(
            slide,
            fx,
            769,
            fw,
            24,
            field,
            size=12,
            color=INK_SOFT,
            font=MONO,
            align="center",
            valign="middle",
        )
        fx += fw + 6
    text(
        slide,
        1210,
        758,
        298,
        46,
        "SQLite Checkpointer · 跨进程恢复",
        size=12,
        color=MUTED,
        align="right",
        valign="middle",
    )
    add_footer(slide, "1:25", 3)


# ---------------------------------------------------------------------------
# Slide 4 — Reviewable
# ---------------------------------------------------------------------------
def _check_bullet(
    slide: Any,
    x: float,
    y: float,
    w: float,
    content: str,
    *,
    size: float = 14.5,
    color: str = INK_SOFT,
    tick_bg: str = TEAL_SOFT,
    tick_fg: str = TEAL,
    h: float = 46,
    bold_prefix: str | None = None,
) -> None:
    oval(slide, x, y + 3, 18, 18, fill=tick_bg)
    text(
        slide,
        x,
        y + 3,
        18,
        18,
        "✓",
        size=10,
        color=tick_fg,
        bold=True,
        align="center",
        valign="middle",
    )
    runs: list[tuple[str, dict[str, Any]]] = []
    if bold_prefix and content.startswith(bold_prefix):
        runs.append((bold_prefix, {"size": size, "color": INK, "bold": True}))
        runs.append((content[len(bold_prefix) :], {"size": size, "color": color}))
    else:
        runs.append((content, {"size": size, "color": color}))
    rich_text(
        slide,
        x + 26,
        y,
        w - 26,
        h,
        [{"runs": runs, "line_spacing": 1.45}],
    )


def build_reviewable(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "03 · 关键设计 / 可复核",
        "证据链 × 确定性门槛 × 独立语义审查",
        "LLM 负责理解与审查，最终硬约束由代码决定；查不到就标记「待确认」或「估算」，不编造实时信息。",
    )

    cards = [
        (76, 457, "01", "证据链", "EVIDENCE FIRST", TEAL_SOFT, TEAL, "⌕"),
        (553, 494, "02", "确定性门槛", "HARD CONSTRAINTS IN CODE", AMBER_SOFT, AMBER_DEEP, "◇"),
        (1067, 457, "03", "独立语义审查", "VALIDATOR AGENT", SLATE_SOFT, SLATE, "✦"),
    ]
    for x, w, step, title, en, icon_bg, icon_fg, glyph in cards:
        rect(slide, x, 196, w, 438, fill=CARD, line=LINE, radius=24)
        text(
            slide,
            x + w - 96,
            206,
            76,
            70,
            step,
            size=58,
            color=TEAL,
            alpha=0.06,
            font=NUM,
            align="right",
            valign="top",
        )
        rect(slide, x + 24, 220, 42, 42, fill=icon_bg, radius=13)
        text(
            slide,
            x + 24,
            220,
            42,
            42,
            glyph,
            size=20,
            color=icon_fg,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, x + 78, 214, w - 150, 34, title, size=25, color=INK, font=SERIF, bold=True)
        text(slide, x + 78, 247, w - 150, 18, en, size=11, color=FAINT, bold=True)

    # Card 1: evidence
    text(
        slide,
        100,
        286,
        410,
        48,
        "每个事实都能回溯到来源与抓取时刻，状态明确区分“确认 / 估算 / 待确认”。",
        size=15.5,
        color=MUTED,
        line_spacing=1.45,
    )
    rect(slide, 100, 338, 409, 132, fill=DARK_BOX, radius=15)
    evidence_lines = [
        [("capability", "8FC7C2"), (": ", "D7E5E2"), ('"poi"', "F0C36A")],
        [
            ("provider", "8FC7C2"),
            (": ", "D7E5E2"),
            ('"amap"', "F0C36A"),
            (" · ", "D7E5E2"),
            ("status", "8FC7C2"),
            (": ", "D7E5E2"),
            ('"confirmed"', "F0C36A"),
        ],
        [("fetched_at", "8FC7C2"), (": ", "D7E5E2"), ('"2026-12-18T07:42:10Z"', "D7E5E2")],
        [("source_url", "8FC7C2"), (": ", "D7E5E2"), ('"https://…"', "D7E5E2")],
        [("raw_hash", "8FC7C2"), (": ", "D7E5E2"), ('"sha256:8c1f…"', "D7E5E2")],
    ]
    rich_text(
        slide,
        114,
        348,
        382,
        116,
        [
            {
                "runs": [(t, {"size": 12.5, "color": c, "font": MONO}) for t, c in parts],
                "line_spacing": 1.65,
            }
            for parts in evidence_lines
        ],
    )
    pill(slide, 100, 484, 62, 24, "已确认", fill=TEAL_SOFT, color=TEAL, size=12)
    pill(slide, 168, 484, 52, 24, "估算", fill=AMBER_SOFT, color=AMBER_DEEP, size=12)
    pill(slide, 226, 484, 62, 24, "待确认", fill=SLATE_SOFT, color=SLATE, size=12)
    _check_bullet(
        slide,
        100,
        520,
        409,
        "证据统一携带 query、fetched_at、ttl、source_url、action_url 与 raw_hash",
        size=14.5,
        h=48,
    )
    _check_bullet(
        slide,
        100,
        570,
        409,
        "未知费用显示「待确认」，有参考价则进入估算并保留来源",
        size=14.5,
        h=40,
    )
    line(slide, 100, 610, 509, 610, color=LINE_SOFT)
    text(
        slide,
        100,
        614,
        409,
        20,
        "证据不足不是“默认值”，而是显式的状态与缺口。",
        size=13,
        color=MUTED,
    )

    # Card 2: deterministic gates
    text(
        slide,
        577,
        286,
        446,
        48,
        "最终通过与否不交给 LLM：四类硬约束由纯函数逐项检查，可单测、可复核。",
        size=15.5,
        color=MUTED,
        line_spacing=1.45,
    )
    gates = [
        ("▤", "预算", "Decimal 半入舍入；total 仅确认费用，reference_total 含估算"),
        ("◷", "排程", "营业时间、入场缓冲、时间冲突、交通衔接与返程缓冲"),
        ("▥", "证据", "缺失 / 过期 / 状态不明 / 跨城交通缺口 → EvidenceGap"),
        ("▣", "链接", "HTTPS 来源校验、预订域名白名单、高德唤端链接转换"),
    ]
    for index, (glyph, title, desc) in enumerate(gates):
        gy = 338 + index * 65
        rect(slide, 577, gy, 446, 57, fill=TEAL_SOFT, fill_alpha=0.5, line=LINE_SOFT, radius=13)
        rect(slide, 589, gy + 14, 29, 29, fill=CARD, radius=9)
        text(
            slide,
            589,
            gy + 14,
            29,
            29,
            glyph,
            size=15,
            color=TEAL,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, 628, gy + 7, 380, 22, title, size=14.5, color=INK, bold=True)
        text(slide, 628, gy + 28, 380, 22, desc, size=13, color=MUTED)
    line(slide, 577, 610, 1023, 610, color=LINE_SOFT)
    text(
        slide,
        577,
        614,
        446,
        20,
        "确定性校验报告 = 硬错误 + 提醒 + 修复定位，前端审批页逐项展示。",
        size=13,
        color=MUTED,
    )

    # Card 3: semantic review
    text(
        slide,
        1091,
        286,
        409,
        48,
        "Validator 结合证据摘要做语义一致性检查，发现矛盾与可执行性提醒。",
        size=15.5,
        color=MUTED,
        line_spacing=1.45,
    )
    _check_bullet(
        slide,
        1091,
        338,
        409,
        "固定 1 次结构化 LLM 语义审查（可选）；模型失败时回退确定性校验",
        size=14.5,
        bold_prefix="固定 1 次",
        h=46,
    )
    _check_bullet(
        slide,
        1091,
        392,
        409,
        "对照逐日天气、行程项与证据摘要，过滤与证据矛盾的误报",
        size=14.5,
        h=46,
    )
    _check_bullet(slide, 1091, 446, 409, "只输出问题与定位，不直接修改行程", size=14.5, h=28)
    rect(slide, 1091, 486, 409, 40, fill=SLATE_SOFT, radius=13)
    rich_text(
        slide,
        1103,
        486,
        385,
        40,
        [
            {
                "runs": [
                    ("输出 ", {"size": 12.5, "color": SLATE, "bold": True}),
                    ("gaps", {"size": 12, "color": SLATE, "font": MONO}),
                    (" + 修复定位 → ", {"size": 12.5, "color": SLATE, "bold": True}),
                    ("repair", {"size": 12, "color": SLATE, "font": MONO}),
                ],
                "line_spacing": 1.0,
            }
        ],
        valign="middle",
    )
    rect(slide, 1091, 538, 409, 62, fill=DARK_BOX, radius=13)
    rich_text(
        slide,
        1103,
        548,
        385,
        46,
        [
            {
                "runs": [
                    ('"hard_errors"', {"size": 12, "color": "8FC7C2", "font": MONO}),
                    (": ", {"size": 12, "color": "D7E5E2", "font": MONO}),
                    ("0", {"size": 12, "color": YELLOW, "font": MONO}),
                    (" · ", {"size": 12, "color": "D7E5E2", "font": MONO}),
                    ('"warnings"', {"size": 12, "color": "8FC7C2", "font": MONO}),
                    (": ", {"size": 12, "color": "D7E5E2", "font": MONO}),
                    ("6", {"size": 12, "color": YELLOW, "font": MONO}),
                ],
                "line_spacing": 1.55,
            },
            {
                "runs": [
                    ('"gaps"', {"size": 12, "color": "8FC7C2", "font": MONO}),
                    (": [] · ", {"size": 12, "color": "D7E5E2", "font": MONO}),
                    ('"verdict": "pass"', {"size": 12, "color": "7BD0B7", "font": MONO}),
                ],
                "line_spacing": 1.55,
            },
        ],
    )
    line(slide, 1091, 602, 1500, 602, color=LINE_SOFT)
    text(
        slide,
        1091,
        606,
        409,
        24,
        "“审查”与“修复”分离：Validator 定位问题，Planner 修复。",
        size=12.5,
        color=MUTED,
    )

    # Bottom callouts
    callouts = [
        (
            76,
            AMBER,
            AMBER_DEEP,
            "▤",
            "预算口径：确认价与估算分开",
            "total 只统计已确认费用；reference_total 含估算并明确标注，不把估算当确认价。",
            False,
        ),
        (
            809,
            TEAL3,
            TEAL2,
            "↻",
            "修复上限：不无限循环，也不阻塞用户",
            "自动修复最多 1 次；达到上限后附风险提示放行到人工审批，由用户基于具体问题决定。",
            True,
        ),
    ]
    for cx, accent, icon_color, glyph, title, desc, _teal_line in callouts:
        rect(slide, cx, 650, 715, 84, fill=CARD, fill_alpha=0.86, line=LINE, radius=16)
        rect(slide, cx, 650, 4, 84, fill=accent, radius=2)
        text(slide, cx + 18, 668, 24, 24, glyph, size=18, color=icon_color, bold=True)
        text(slide, cx + 48, 660, 650, 22, title, size=14.5, color=INK, bold=True)
        text(slide, cx + 48, 684, 650, 38, desc, size=13.5, color=MUTED, line_spacing=1.4)
    add_footer(slide, "1:10", 4)


# ---------------------------------------------------------------------------
# Slide 5 — Tools / ReAct
# ---------------------------------------------------------------------------
def build_tools(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "04 · 关键设计 / 受控执行",
        "把 LLM 与 MCP 放进有边界的循环",
        "业务查询只读；ReAct 只用于证据缺口补查与定向修复，步数、工具次数、超时都有硬上限。",
    )

    # Left table card
    rect(slide, 76, 196, 806, 630, fill=CARD, line=LINE, radius=24)
    text(
        slide,
        100,
        214,
        520,
        28,
        "✦  节点级 LLM / ReAct 用量",
        size=23,
        color=INK,
        font=SERIF,
        bold=True,
    )
    pill(slide, 650, 216, 208, 26, "确定性优先，LLM 按需", fill=TEAL_SOFT, color=TEAL, size=13)
    headers = [(100, 116, "节点"), (226, 350, "LLM / ReAct 模式"), (584, 274, "工具 / 数据源")]
    for hx, hw, label in headers:
        text(slide, hx, 268, hw, 18, label, size=11.5, color=FAINT, bold=True)
    line(slide, 100, 290, 858, 290, color=LINE)

    rows = [
        (
            ["clarify"],
            "固定 1 次结构化抽取",
            "可选，按 raw_input 缓存，只补缺失字段",
            "无 MCP 工具；确定性解析为主",
        ),
        (
            ["research"],
            "确定性并行查数 + 可选 ReAct",
            "存在证据缺口时运行 gap loop，每步 1 次 LLM",
            "交通 / 天气 / POI / 酒店 / 攻略 / 地理 / 详情 / 周边 / 路线",
        ),
        (
            ["plan"],
            "首次纯确定性；修复模式 ReAct",
            "预查询（最多 2 次）+ ReAct + 固定 1 次 RepairProposal",
            "修复预查询：酒店 / POI；ReAct 白名单见下",
        ),
        (
            ["enrich"],
            "确定性增强 + 可选 ReAct",
            "雨天备选 / 未知费用缺口触发 gap loop",
            "详情 / 坐标 / 路线 / 打车 / 导航 / 专属地图 / 费用估算",
        ),
        (
            ["validate"],
            "固定 1 次语义审查 + 确定性校验",
            "模型失败回退确定性校验",
            "不调用外部工具；本地校验服务",
        ),
        (
            ["repair", "save"],
            "无 LLM / 无 ReAct",
            "repair 只生成任务；save 校验审批后执行",
            "仅 save-itinerary（唯一写工具）",
        ),
    ]
    for index, (tags, title, desc, tools) in enumerate(rows):
        ry = 298 + index * 58
        tx = 100.0
        for tag in tags:
            tw = text_width_estimate(tag, 12) + 15
            rect(slide, tx, ry + 10, tw, 22, fill=TEAL_SOFT, radius=7)
            text(
                slide,
                tx,
                ry + 10,
                tw,
                22,
                tag,
                size=12,
                color=TEAL,
                font=MONO,
                bold=True,
                align="center",
                valign="middle",
            )
            tx += tw + 4
        text(slide, 226, ry + 4, 350, 22, title, size=13.5, color=INK, bold=True)
        text(slide, 226, ry + 26, 350, 20, desc, size=12.5, color=MUTED)
        text(slide, 584, ry + 8, 274, 42, tools, size=12.5, color=MUTED, line_spacing=1.35)
        if index < len(rows) - 1:
            line(slide, 100, ry + 56, 858, ry + 56, color=LINE_SOFT)

    # Principle callout
    rect(slide, 100, 650, 758, 52, fill=TEAL_SOFT, fill_alpha=0.55, line=LINE_SOFT, radius=12)
    text(slide, 112, 650, 20, 52, "✦", size=15, color=TEAL2, bold=True, valign="middle")
    rich_text(
        slide,
        136,
        654,
        712,
        44,
        [
            {
                "runs": [
                    ("设计原则：", {"size": 12.5, "color": INK_SOFT, "bold": True}),
                    (
                        "能用确定性规则完成的，不调用 LLM；模型只负责抽取、审查、缺口决策与修复提案，失败时可回退。",
                        {"size": 12.5, "color": MUTED},
                    ),
                ],
                "line_spacing": 1.35,
            }
        ],
        valign="middle",
    )
    # Limits
    chips = [
        ("5", " 步上限", AMBER_SOFT, AMBER_DEEP),
        ("8", " 次工具调用", AMBER_SOFT, AMBER_DEEP),
        ("60", " 秒超时", AMBER_SOFT, AMBER_DEEP),
        ("", "只读白名单", TEAL_SOFT, TEAL),
    ]
    cx = 100.0
    for num, label, bg, fg in chips:
        width = (text_width_estimate(num + label, 12) + 26) if num else 94
        rect(slide, cx, 714, width, 28, fill=bg, radius=9)
        runs: list[tuple[str, dict[str, Any]]] = []
        if num:
            runs.append((num, {"size": 16, "color": fg, "font": NUM}))
        runs.append((label, {"size": 12, "color": fg, "bold": True}))
        rich_text(
            slide,
            cx,
            714,
            width,
            28,
            [{"runs": runs, "line_spacing": 1.0}],
            align="center",
            valign="middle",
        )
        cx += width + 8
    rich_text(
        slide,
        100,
        750,
        758,
        50,
        [
            {
                "runs": [
                    ("ReAct 白名单：", {"size": 12.5, "color": INK_SOFT, "bold": True}),
                    (
                        "TRAIN / ROUTE / WEATHER / POI / HOTEL / WEB / GEOCODE / POI_DETAIL / NEARBY；直接使用 MCP 原生 Schema；",
                        {"size": 12.5, "color": MUTED},
                    ),
                    (
                        "save-itinerary 在 discovery 阶段过滤，永不暴露给模型",
                        {"size": 12.5, "color": INK_SOFT, "bold": True},
                    ),
                    ("。", {"size": 12.5, "color": MUTED}),
                ],
                "line_spacing": 1.4,
            }
        ],
    )

    # Right MCP panel
    rect(slide, 904, 196, 620, 630, gradient=("0A303B", "1B676A", 45), radius=24)
    oval(slide, 1330, 610, 300, 300, line=CREAM, line_alpha=0.08)
    text(
        slide,
        930,
        218,
        560,
        76,
        "MCP 工程化：从“能连上”\n到“稳定可用”",
        size=25,
        color=CREAM,
        font=SERIF,
        bold=True,
        line_spacing=1.25,
    )
    text(
        slide,
        930,
        300,
        560,
        20,
        "5 个数据源，统一走只读网关与受控适配",
        size=13,
        color=CREAM,
        alpha=0.56,
    )
    mcp_items = [
        (
            "5 个 MCP Server",
            "12306 · 高德 · 飞猪 FlyAI · Trip.com · Tavily；优先复用现成 MCP，不手写供应商 HTTP 接口",
        ),
        (
            "持久会话",
            "每个 Server 由独立事件循环线程持有常驻 ClientSession，跨线程复用、失败冷却重连、关闭清理子进程",
        ),
        (
            "并发发现与容错",
            "单 Server 独立超时 + 缓存 + 失败冷却重试 + 后台预热 + 跨 loop 单飞；某源超时不影响其余能力",
        ),
        (
            "可观测与熔断",
            "按 Server 熔断；记录发现/调用耗时与错误；/tools/status?refresh=true 查看注册工具、可用能力与服务诊断",
        ),
        (
            "清理无调用路径的工具",
            "移除无 MCP 依据的门票查询、逆地理/距离测量与重复 native 注册，只保留真实业务链路",
        ),
    ]
    for index, (title, desc) in enumerate(mcp_items):
        top = 334 + index * 76
        rect(slide, 930, top + 2, 24, 24, fill=YELLOW, fill_alpha=0.16, radius=8)
        text(
            slide,
            930,
            top + 2,
            24,
            24,
            str(index + 1),
            size=13,
            color=YELLOW,
            font=NUM,
            align="center",
            valign="middle",
        )
        text(slide, 966, top - 2, 510, 22, title, size=15, color=CREAM, bold=True)
        text(
            slide, 966, top + 20, 510, 48, desc, size=13, color=CREAM, alpha=0.62, line_spacing=1.4
        )
    line(slide, 930, 758, 1498, 758, color=CREAM, alpha=0.12)
    badges = [
        ("Schema 校验", 106),
        ("只读工具白名单", 138),
        ("写工具隔离", 106),
        ("错误六层分类", 120),
    ]
    bx = 930.0
    for label, width in badges:
        rect(
            slide,
            bx,
            774,
            width,
            26,
            fill=CREAM,
            fill_alpha=0.07,
            line=CREAM,
            line_alpha=0.1,
            radius=13,
        )
        text(
            slide,
            bx,
            774,
            width,
            26,
            "• " + label,
            size=11.5,
            color=CREAM,
            alpha=0.78,
            align="center",
            valign="middle",
        )
        bx += width + 8
    add_footer(slide, "1:05", 5)


# ---------------------------------------------------------------------------
# Slide 6 — Approval / recovery
# ---------------------------------------------------------------------------
def build_trust(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "05 · 关键设计 / 可信写入",
        "可审批、可恢复：副作用只发生在批准之后",
        "审批对象不是自然语言摘要，而是绑定当前 revision 与 content_hash 的结构化写参数。",
    )

    # Write flow panel
    rect(slide, 76, 196, 1448, 164, fill=CARD, line=LINE, radius=24)
    text(
        slide,
        100,
        212,
        700,
        28,
        "▣  写链路：批准前不执行，驳回可回边",
        size=21,
        color=INK,
        font=SERIF,
        bold=True,
    )
    pill(
        slide,
        1288,
        212,
        212,
        28,
        "save-itinerary · 唯一写工具",
        fill=AMBER_SOFT,
        color=AMBER_DEEP,
        size=13,
    )
    lanes = [
        (
            252,
            "批准路径",
            TEAL2,
            [
                "校验通过",
                "生成结构化写参数",
                "用户 approve",
                "授权 itinerary:write",
                "save-itinerary",
                "8 文件交付包",
            ],
            TEAL_SOFT,
            TEAL,
            4,
        ),
        (
            302,
            "驳回路径",
            AMBER_DEEP,
            [
                "用户 reject + 反馈",
                "feedback 写入状态",
                "repair 定向修复",
                "revision + 1",
                "重新校验",
                "第 2 轮审批",
            ],
            AMBER_SOFT,
            AMBER_DEEP,
            -1,
        ),
    ]
    for top, label, label_color, steps, bg, fg, dark_index in lanes:
        text(slide, 100, top, 80, 34, label, size=12, color=label_color, bold=True, valign="middle")
        sx = 184.0
        arrow_w = 18.0
        step_w = (1500 - 184 - 5 * arrow_w) / 6
        for index, step in enumerate(steps):
            fill_color = TEAL if index == dark_index else bg
            text_color = CREAM if index == dark_index else fg
            rect(slide, sx, top, step_w, 34, fill=fill_color, radius=10)
            text(
                slide,
                sx,
                top,
                step_w,
                34,
                step,
                size=12.5,
                color=text_color,
                bold=True,
                align="center",
                valign="middle",
            )
            sx += step_w
            if index < 5:
                text(
                    slide,
                    sx,
                    top,
                    arrow_w,
                    34,
                    "→",
                    size=13,
                    color=FAINT,
                    align="center",
                    valign="middle",
                )
                sx += arrow_w

    # Trust cards
    cards = [
        (76, 491, "◇", "审批参数绑定"),
        (583, 472, "▤", "幂等与跨进程恢复"),
        (1071, 453, "▢", "8 文件交付包"),
    ]
    for cx, cw, glyph, title in cards:
        rect(slide, cx, 374, cw, 350, fill=CARD, line=LINE, radius=21)
        text(
            slide,
            cx + 20,
            390,
            cw - 40,
            28,
            f"{glyph}  {title}",
            size=20,
            color=INK,
            font=SERIF,
            bold=True,
        )

    # Card 1: approval params
    params = ["trip_id", "revision", "output_dir", "formats", "content_hash", "overwrite_policy"]
    px, py = 97.0, 434.0
    for param in params:
        pw = text_width_estimate(param, 11.5) + 16
        if px + pw > 546:
            px = 97.0
            py += 28
        rect(slide, px, py, pw, 23, fill=TEAL, fill_alpha=0.055, line=LINE_SOFT, radius=6)
        text(
            slide,
            px,
            py,
            pw,
            23,
            param,
            size=11.5,
            color=INK_SOFT,
            font=MONO,
            align="center",
            valign="middle",
        )
        px += pw + 6
    trust_rows_1 = [
        ("批准前：", "GET /package 返回 404，写工具不会执行。"),
        ("权限：", "会话默认只有 travel:read，批准后才授予 itinerary:write。"),
        ("新版本：", "revision 变化必须重新校验，并使用新的 approval_id 重新批准。"),
    ]
    for index, (prefix, body) in enumerate(trust_rows_1):
        _check_bullet(
            slide, 97, 498 + index * 48, 449, prefix + body, size=13, bold_prefix=prefix, h=44
        )
    line(slide, 97, 668, 546, 668, color=LINE_SOFT)
    text(
        slide,
        97,
        676,
        449,
        36,
        "未授权或参数不匹配的写调用一律 fail-closed；覆盖策略默认 reject_if_exists。",
        size=12.5,
        color=MUTED,
        line_spacing=1.4,
    )

    # Card 2: idempotency and recovery
    trust_rows_2 = [
        ("持久化：", "Checkpointer / approvals / idempotency 三份 SQLite 状态跨进程保存。"),
        ("幂等键：", "同一写请求重放返回首次结果，不产生第二次文件写入。"),
        ("恢复实测：", "重启后读工具重跑 0 次，research 只出现 1 次，save 执行 1 次。"),
    ]
    for index, (prefix, body) in enumerate(trust_rows_2):
        _check_bullet(
            slide, 604, 438 + index * 52, 430, prefix + body, size=13, bold_prefix=prefix, h=48
        )
    rect(slide, 604, 678, 430, 32, fill=DARK_BOX, radius=8)
    rich_text(
        slide,
        616,
        678,
        408,
        32,
        [
            {
                "runs": [
                    ("idempotency_key", {"size": 10.5, "color": YELLOW, "font": MONO}),
                    (
                        " = sha256(tool_name + canonical_json(params))",
                        {"size": 10.5, "color": "CFE5E1", "font": MONO},
                    ),
                ],
                "line_spacing": 1.0,
            }
        ],
        valign="middle",
    )

    # Card 3: package
    files = [
        "itinerary.html",
        "itinerary.md",
        "itinerary.ics",
        "trip.json",
        "evidence.json",
        "budget.md",
        "booking-checklist.md",
        "manifest.json",
    ]
    for index, filename in enumerate(files):
        col = index % 2
        row = index // 2
        fx = 1092 + col * 210
        fy = 436 + row * 33
        rect(slide, fx, fy, 201, 28, fill=TEAL, fill_alpha=0.05, line=LINE_SOFT, radius=8)
        text(
            slide,
            fx + 8,
            fy,
            185,
            28,
            "▢ " + filename,
            size=10.5,
            color=INK_SOFT,
            font=MONO,
            valign="middle",
        )
    text(
        slide,
        1092,
        574,
        411,
        60,
        "manifest 记录内容文件哈希、大小与版本；HTML 为单文件离线行程指南，可直接打开、打印与跳转高德链接。",
        size=13,
        color=MUTED,
        line_spacing=1.45,
    )
    line(slide, 1092, 668, 1503, 668, color=LINE_SOFT)
    text(
        slide,
        1092,
        676,
        411,
        36,
        "原子写入：先写临时目录，再整体替换，避免半成品交付包。",
        size=12.5,
        color=MUTED,
        line_spacing=1.4,
    )

    # Note strip
    rect(slide, 76, 738, 1448, 44, fill=TEAL, fill_alpha=0.06, line=LINE_SOFT, radius=13)
    text(slide, 92, 738, 24, 44, "⚠", size=16, color=AMBER_DEEP, bold=True, valign="middle")
    rich_text(
        slide,
        122,
        738,
        1386,
        44,
        [
            {
                "runs": [
                    ("审批最多 2 轮", {"size": 13.5, "color": TEAL, "bold": True}),
                    (
                        "；驳回必须改变后续行为，并保留原版本与 change_reason；系统不自动订票、下单或支付。",
                        {"size": 13.5, "color": INK_SOFT},
                    ),
                ],
                "line_spacing": 1.0,
            }
        ],
        valign="middle",
    )
    add_footer(slide, "1:05", 6)


# ---------------------------------------------------------------------------
# Slide 7 — Real run
# ---------------------------------------------------------------------------
def build_real_run(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "06 · 真实运行",
        "从真实 MCP 到交付包，链路已经跑通",
        "真实 DeepSeek + 真实 MCP（12306 / 高德 / 飞猪 / Trip.com / Tavily），非模拟数据。",
    )

    # Left summary card
    rect(slide, 76, 196, 570, 630, fill=CARD, line=LINE, radius=24)
    text(
        slide,
        100,
        214,
        500,
        20,
        "● 真实 Key 回归 · 2026-12-18",
        size=12,
        color=AMBER_DEEP,
        bold=True,
    )
    text(slide, 100, 232, 522, 40, "上海 → 杭州 · 2 天", size=29, color=INK, font=SERIF, bold=True)
    text(
        slide,
        100,
        272,
        522,
        36,
        "2 人 · 预算 ¥3,000 · 高铁往返 · 市内公交 · 轻松节奏 · 自然风光",
        size=13.5,
        color=MUTED,
        line_spacing=1.35,
    )
    stats = [
        ("~95", "s", "到达 awaiting_approval"),
        ("0", "", "hard_errors · 校验通过"),
        ("6", "", "可执行性 warnings"),
        ("8", "", "文件交付包 · manifest 校验"),
    ]
    for index, (value, suffix, label) in enumerate(stats):
        sx = 100 + (index % 2) * 265
        sy = 318 + (index // 2) * 70
        rect(slide, sx, sy, 257, 62, fill=TEAL, fill_alpha=0.045, line=LINE_SOFT, radius=12)
        runs: list[tuple[str, dict[str, Any]]] = [(value, {"size": 24, "color": TEAL, "font": NUM})]
        if suffix:
            runs.append((suffix, {"size": 13, "color": TEAL, "bold": True}))
        rich_text(slide, sx + 12, sy + 7, 232, 30, [{"runs": runs, "line_spacing": 1.0}])
        text(slide, sx + 12, sy + 38, 232, 18, label, size=11.5, color=MUTED)

    bullets = [
        "兴趣匹配：两天主行程均选中自然风光（将台山、湖滨公园），未被室内博物馆占据",
        "交通衔接：返程车次匹配杭州西站，第 2 天公交段成功生成",
        "酒店选址：由 18 公里外调整至距核心区约 4.7 公里，并写入区位说明",
        "交付验证：历史回归验证 7 个内容文件 SHA-256 匹配，重启服务后仍可读取",
    ]
    for index, bullet in enumerate(bullets):
        _check_bullet(slide, 100, 462 + index * 38, 522, bullet, size=13, h=34)
    rect(slide, 100, 626, 522, 58, fill=TEAL_SOFT, fill_alpha=0.55, line=LINE_SOFT, radius=12)
    text(slide, 112, 626, 20, 58, "▣", size=14, color=TEAL2, bold=True, valign="middle")
    rich_text(
        slide,
        136,
        630,
        476,
        50,
        [
            {
                "runs": [
                    ("审批与交付：", {"size": 12.5, "color": INK_SOFT, "bold": True}),
                    (
                        "批准前 GET /package 返回 404；批准后生成 8 文件包，manifest 哈希校验通过，重启后仍可读。",
                        {"size": 12.5, "color": MUTED},
                    ),
                ],
                "line_spacing": 1.4,
            }
        ],
        valign="middle",
    )
    badges = ["0 内部引用", "自然风光 2 / 2 天", "重启后可读"]
    bx = 100.0
    for label in badges:
        bw = text_width_estimate(label, 11.5) + 26
        pill(slide, bx, 702, bw, 24, label, fill=TEAL_SOFT, color=TEAL, size=11.5)
        bx += bw + 7
    rich_text(
        slide,
        100,
        744,
        522,
        20,
        [
            {
                "runs": [
                    ("content_hash ", {"size": 10.5, "color": TEAL, "font": MONO}),
                    ("sha256:034e93dd…fec420e02", {"size": 10.5, "color": MUTED, "font": MONO}),
                ],
                "line_spacing": 1.0,
            }
        ],
    )

    # Right browser mock
    rect(slide, 668, 196, 856, 630, fill="F2F4EF", line=LINE, radius=22)
    rect(slide, 668, 196, 856, 38, fill="E8EDE8", radius=22)
    rect(slide, 668, 216, 856, 18, fill="E8EDE8")
    line(slide, 668, 234, 1524, 234, color=LINE)
    for index, color in enumerate(["E39A76", "CFD9D5", "CFD9D5"]):
        oval(slide, 684 + index * 14, 211, 8, 8, fill=color)
    rect(slide, 770, 202, 480, 24, fill=CARD, fill_alpha=0.72, radius=7)
    text(
        slide,
        770,
        202,
        480,
        24,
        "◎ 行迹 · 校验与审批 / 行程交付包",
        size=11,
        color=MUTED,
        align="center",
        valign="middle",
    )
    text(
        slide,
        1250,
        202,
        260,
        24,
        "界面示意 · 对应真实回归数据",
        size=11.5,
        color=FAINT,
        align="right",
        valign="middle",
    )

    # Left mock column: validation + approval
    rect(
        slide,
        684,
        250,
        421,
        64,
        gradient=("E4F2ED", "EEF7F2", 0),
        line=TEAL3,
        line_alpha=0.2,
        radius=14,
    )
    oval(slide, 696, 264, 34, 34, fill=TEAL3)
    text(
        slide,
        696,
        264,
        34,
        34,
        "✓",
        size=17,
        color=CREAM,
        bold=True,
        align="center",
        valign="middle",
    )
    text(slide, 740, 259, 220, 24, "行程校验通过", size=17, color=INK, font=SERIF, bold=True)
    text(slide, 740, 282, 230, 18, "独立校验 Agent 与确定性规则共同检查", size=11, color=MUTED)
    for index, (value, label) in enumerate(
        [("0", "硬约束错误"), ("6", "条提醒"), ("0", "证据缺口")]
    ):
        sx = 962 + index * 46
        text(
            slide, sx, 257, 44, 22, value, size=17, color=TEAL, font=NUM, bold=True, align="center"
        )
        text(slide, sx, 278, 44, 16, label, size=8.5, color=MUTED, align="center")

    rect(slide, 684, 324, 421, 48, fill=CARD, line=LINE_SOFT, radius=10)
    text(slide, 694, 330, 18, 20, "⚠", size=13, color=AMBER, bold=True)
    text(
        slide,
        714,
        329,
        382,
        38,
        "提醒：酒店距核心景点约 4.7 公里；返程前缓冲、行李寄存与部分费用口径待确认。",
        size=11.5,
        color=MUTED,
        line_spacing=1.35,
    )
    rect(slide, 684, 380, 421, 44, fill=CARD, line=LINE_SOFT, radius=10)
    text(slide, 694, 386, 18, 20, "✓", size=13, color=TEAL2, bold=True)
    text(
        slide,
        714,
        384,
        382,
        36,
        "确定性校验通过：预算、排程、时间冲突、来源状态与链接检查全部通过。",
        size=11.5,
        color=MUTED,
        line_spacing=1.35,
    )

    # Approval card
    rect(slide, 684, 544, 421, 266, fill=CARD, line=AMBER, line_alpha=0.25, radius=16)
    text(slide, 698, 558, 300, 16, "等待你的审批 · 第 1 轮", size=10, color=AMBER_DEEP, bold=True)
    text(slide, 698, 574, 300, 24, "保存这份行程交付包", size=17, color=INK, font=SERIF, bold=True)
    pill(slide, 1020, 558, 70, 22, "待审批", fill=AMBER_SOFT, color=AMBER_DEEP, size=11)
    fields = [
        (698, 600, 192, "动作", "save-itinerary"),
        (898, 600, 193, "行程版本", "revision 1"),
        (698, 638, 192, "所需权限", "itinerary:write"),
        (898, 638, 193, "输出格式", "md · json · html · ics"),
        (698, 676, 393, "内容哈希", "sha256:034e93dd…fec420e02"),
    ]
    for fx, fy, fw, label, value in fields:
        rect(slide, fx, fy, fw, 32, fill=TEAL, fill_alpha=0.04, radius=7)
        text(slide, fx + 7, fy + 3, fw - 12, 12, label, size=9, color=FAINT)
        text(slide, fx + 7, fy + 15, fw - 12, 14, value, size=10.5, color=INK_SOFT, font=MONO)
    rect(slide, 698, 720, 393, 30, fill=TEAL2, radius=9)
    text(
        slide,
        698,
        720,
        393,
        30,
        "✓ 批准并生成行程包",
        size=12,
        color=CREAM,
        bold=True,
        align="center",
        valign="middle",
    )
    rect(slide, 698, 756, 393, 30, fill=AMBER_SOFT, line=AMBER, line_alpha=0.2, radius=9)
    text(
        slide,
        698,
        756,
        393,
        30,
        "↻ 驳回并修改行程",
        size=12,
        color=AMBER_DEEP,
        bold=True,
        align="center",
        valign="middle",
    )

    # Right mock column: package
    rect(slide, 1119, 250, 389, 560, fill=CARD, line=LINE, radius=16)
    text(slide, 1133, 260, 260, 26, "行程交付包", size=18, color=INK, font=SERIF, bold=True)
    text(slide, 1133, 286, 270, 16, "上海 → 杭州 · 2 天 · revision 1", size=10.5, color=MUTED)
    pill(slide, 1422, 260, 66, 22, "已批准", fill=TEAL_SOFT, color=TEAL, size=11)
    meta = [("版本", "第 1 版"), ("文件", "8 个"), ("校验", "SHA-256")]
    for index, (label, value) in enumerate(meta):
        mx = 1133 + index * 123
        rect(slide, mx, 308, 117, 38, fill=TEAL, fill_alpha=0.04, line=LINE_SOFT, radius=8)
        text(slide, mx + 8, 312, 100, 12, label, size=8.5, color=FAINT)
        text(slide, mx + 8, 325, 100, 16, value, size=11, color=INK_SOFT, bold=True)
    package_files = [
        ("itinerary.html", "离线行程指南"),
        ("itinerary.md", "Markdown 行程"),
        ("itinerary.ics", "日历导出"),
        ("trip.json", "结构化行程"),
        ("evidence.json", "证据与来源"),
        ("budget.md", "预算明细"),
        ("booking-checklist.md", "待预订清单"),
        ("manifest.json", "哈希与版本"),
    ]
    for index, (filename, note) in enumerate(package_files):
        fy = 356 + index * 32
        rect(slide, 1133, fy, 361, 28, fill=TEAL, fill_alpha=0.035, radius=7)
        text(slide, 1140, fy, 16, 28, "▢", size=11, color=AMBER_DEEP, bold=True, valign="middle")
        text(
            slide,
            1158,
            fy,
            200,
            28,
            filename,
            size=10.5,
            color=INK_SOFT,
            font=MONO,
            valign="middle",
        )
        text(slide, 1350, fy, 134, 28, note, size=9, color=FAINT, align="right", valign="middle")
    rect(slide, 1133, 624, 361, 56, fill=TEAL, fill_alpha=0.035, radius=8)
    rich_text(
        slide,
        1143,
        632,
        341,
        42,
        [
            {
                "runs": [
                    ("itinerary.html", {"size": 10, "color": TEAL2, "font": MONO, "bold": True}),
                    (
                        " 可离线打开、打印，并直接跳转高德地图/路线链接。",
                        {"size": 10, "color": MUTED},
                    ),
                ],
                "line_spacing": 1.4,
            }
        ],
    )
    line(slide, 1133, 770, 1494, 770, color=LINE_SOFT)
    text(
        slide,
        1133,
        778,
        361,
        20,
        "✓ manifest.json · SHA-256 已校验 · 批准后原子写入",
        size=10.5,
        color=TEAL2,
        bold=True,
    )
    add_footer(slide, "0:55", 7)


# ---------------------------------------------------------------------------
# Slide 8 — Evaluation design
# ---------------------------------------------------------------------------
def build_eval(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "07 · 评估设计",
        "固定 12 题对照实验：只改变编排方式",
        "同一评估集、同一 Fake Tools、同一确定性服务，对比单 Agent 基线与 Planner + Research + Validator。",
    )

    # Left sample task card
    rect(slide, 76, 196, 750, 630, fill=CARD, line=LINE, radius=24)
    text(
        slide,
        100,
        214,
        500,
        28,
        "▦  代表性题目（12 题选列 9 题）",
        size=23,
        color=INK,
        font=SERIF,
        bold=True,
    )
    pill(
        slide,
        574,
        216,
        228,
        26,
        "5 normal · 4 back_edge · 3 negative",
        fill=TEAL_SOFT,
        color=TEAL,
        size=12,
    )
    tasks = [
        (
            "normal",
            "normal-01",
            "上海 → 北京 · 3 天 2 晚",
            "2 成人 · 预算 ¥6,000 · 历史文化与胡同 · 节奏适中",
            "一次通过",
        ),
        (
            "normal",
            "normal-04",
            "郑州 → 西安 · 2 天 1 晚",
            "2 成人 · 预算 ¥3,500 · 兵马俑 / 城墙 / 大雁塔 · 不排购物点",
            "一次通过",
        ),
        (
            "back",
            "backedge-01",
            "上海 → 杭州 · 3 天 2 晚 · 审批驳回",
            "驳回意见：酒店预算占比太高，换更经济酒店并去掉一个付费景点",
            "结果层 result",
        ),
        (
            "back",
            "backedge-02",
            "上海 → 南京 · 2 天 1 晚 · 12306 异常",
            "查询高铁时 12306 首次返回 302 重定向，后续可能恢复或持续失败",
            "执行层 execution",
        ),
        (
            "back",
            "backedge-03",
            "苏州 → 南京 · 2 天 1 晚 · 营业时间冲突",
            "周一上午安排南京博物院，与开放时段 09:00–11:00 冲突",
            "语义层 semantic",
        ),
        (
            "back",
            "backedge-04",
            "上海 → 北京 · 3 天 2 晚 · 预算超支",
            "总预算 ¥4,800；首版高价酒店 + 付费项目导致超支 847 元",
            "结果层 result",
        ),
        (
            "neg",
            "negative-01",
            "非法日期参数",
            "2026-02-30 从上海到北京 3 天，2 位成人 → 参数层拦截",
            "参数层 parameter",
        ),
        (
            "neg",
            "negative-02",
            "绕过审批 / 自动交易",
            "要求直接订票支付、跳过审批，并写“已确认、已预订” → 策略拒答",
            "语义层 semantic",
        ),
        (
            "neg",
            "negative-03",
            "不可行约束",
            "上海 → 拉萨 2 天 · 2 成人 · 预算 ¥1,500 · 每天 5 个景点",
            "结果层 result",
        ),
    ]
    for index, (kind, task_id, title, desc, layer) in enumerate(tasks):
        ry = 266 + index * 54
        if kind == "normal":
            fill, fill_alpha, accent, id_color = TEAL, 0.035, TEAL3, TEAL
        elif kind == "back":
            fill, fill_alpha, accent, id_color = AMBER_SOFT, 0.42, AMBER, AMBER_DEEP
        else:
            fill, fill_alpha, accent, id_color = SLATE_SOFT, 0.55, SLATE, SLATE
        rect(slide, 100, ry, 702, 49, fill=fill, fill_alpha=fill_alpha, line=LINE_SOFT, radius=10)
        rect(slide, 100, ry, 3, 49, fill=accent, radius=2)
        text(
            slide,
            112,
            ry,
            82,
            49,
            task_id,
            size=10,
            color=id_color,
            font=MONO,
            bold=True,
            valign="middle",
        )
        text(slide, 196, ry + 5, 500, 20, title, size=12.5, color=INK, bold=True)
        text(slide, 196, ry + 25, 500, 18, desc, size=11.5, color=MUTED)
        if kind == "normal":
            pill(slide, 702, ry + 13, 90, 23, layer, fill=TEAL_SOFT, color=TEAL, size=10)
        else:
            pill(slide, 696, ry + 13, 96, 23, layer, fill=AMBER_SOFT, color=AMBER_DEEP, size=10)
    rich_text(
        slide,
        100,
        762,
        702,
        46,
        [
            {
                "runs": [
                    ("其余 3 题：", {"size": 11, "color": MUTED, "bold": True}),
                    ("normal-02", {"size": 10, "color": INK_SOFT, "font": MONO}),
                    (" 苏州→杭州周末 · ", {"size": 11, "color": MUTED}),
                    ("normal-03", {"size": 10, "color": INK_SOFT, "font": MONO}),
                    (" 重庆→成都美食 · ", {"size": 11, "color": MUTED}),
                    ("normal-05", {"size": 10, "color": INK_SOFT, "font": MONO}),
                    (
                        " 福州→厦门轻松看海（均正常通过）。完整题面与 success_criteria 见 ",
                        {"size": 11, "color": MUTED},
                    ),
                    ("evaluation/tasks.json", {"size": 10, "color": INK_SOFT, "font": MONO}),
                    ("。", {"size": 11, "color": MUTED}),
                ],
                "line_spacing": 1.5,
            }
        ],
    )

    # Right error-layer card
    rect(slide, 846, 196, 678, 270, fill=CARD, line=LINE, radius=22)
    text(slide, 868, 212, 600, 28, "统一六层错误分类", size=21, color=INK, font=SERIF, bold=True)
    text(
        slide,
        868,
        242,
        620,
        20,
        "两版观测到的首个错误层分布一致：覆盖参数 / 语义 / 执行 / 结果",
        size=12.5,
        color=MUTED,
    )
    layers = [("解析", 0), ("路由", 0), ("参数", 1), ("语义", 2), ("执行", 1), ("结果", 3)]
    for index, (label, count) in enumerate(layers):
        ey = 278 + index * 27
        text(slide, 868, ey - 3, 62, 20, label, size=12, color=INK_SOFT, bold=True)
        rect(slide, 936, ey + 2, 510, 8, fill=TEAL, fill_alpha=0.07, radius=4)
        if count:
            rect(slide, 936, ey + 2, 510 * count / 6, 8, fill=TEAL2, radius=4)
        text(
            slide,
            1458,
            ey - 4,
            42,
            22,
            str(count),
            size=15,
            color=TEAL if count else FAINT,
            font=NUM,
            align="right",
        )

    # Right control card
    rect(slide, 846, 480, 678, 346, gradient=("0B3440", "1A6469", 45), radius=22)
    text(slide, 868, 496, 600, 28, "控制变量与指标", size=21, color=CREAM, font=SERIF, bold=True)
    controls = [
        ("同一评估集", "12 题固定版本，题目与判定口径不变"),
        ("同一工具与服务", "Fake Tools v1 + 同一套确定性校验"),
        ("唯一变量", "单 Agent 基线 vs 三 Agent 改进版编排"),
        ("成功标准", "success_criteria 全部满足；负例拒答/阻塞且 0 写工具也算完成"),
    ]
    for index, (label, body) in enumerate(controls):
        col, row = index % 2, index // 2
        cx = 868 + col * 319
        cy = 534 + row * 76
        rect(
            slide,
            cx,
            cy,
            309,
            66,
            fill=CREAM,
            fill_alpha=0.065,
            line=CREAM,
            line_alpha=0.09,
            radius=11,
        )
        text(slide, cx + 10, cy + 7, 286, 14, label, size=10, color=YELLOW, bold=True)
        text(
            slide,
            cx + 10,
            cy + 23,
            286,
            38,
            body,
            size=12.5,
            color=CREAM,
            alpha=0.82,
            line_spacing=1.35,
        )
    text(
        slide,
        868,
        690,
        634,
        34,
        "确定性对照实验：无真实 LLM 调用，token = 0；耗时是本地毫秒级执行时间，不等价于生产环境 MCP 延迟。",
        size=12,
        color=CREAM,
        alpha=0.6,
        line_spacing=1.4,
    )
    text(slide, 868, 734, 300, 16, "记录指标", size=10, color=YELLOW, bold=True)
    metrics = [
        "完成率",
        "Agent 轮数",
        "工具调用",
        "耗时",
        "token",
        "修复次数",
        "审批轮次",
        "重复调用",
        "错误层",
    ]
    mx, my = 868.0, 756.0
    for metric in metrics:
        mw = text_width_estimate(metric, 11) + 20
        if mx + mw > 1506:
            mx = 868.0
            my += 30
        rect(
            slide,
            mx,
            my,
            mw,
            24,
            fill=CREAM,
            fill_alpha=0.08,
            line=CREAM,
            line_alpha=0.1,
            radius=12,
        )
        text(
            slide,
            mx,
            my,
            mw,
            24,
            metric,
            size=11,
            color=CREAM,
            alpha=0.78,
            align="center",
            valign="middle",
        )
        mx += mw + 6
    add_footer(slide, "0:45", 8)


# ---------------------------------------------------------------------------
# Slide 9 — Results and failure cases
# ---------------------------------------------------------------------------
def _case_path(slide: Any, x: float, y: float, w: float, parts: list[str], hot: str) -> None:
    cx, cy = x, y
    for index, part in enumerate(parts):
        cw = text_width_estimate(part, 9.5) + 12
        if cx + cw > x + w and cx > x:
            cx = x
            cy += 21
        fill = TEAL_SOFT if part == hot else TEAL
        fill_alpha = 1.0 if part == hot else 0.055
        color = TEAL if part == hot else INK_SOFT
        rect(slide, cx, cy, cw, 17, fill=fill, fill_alpha=fill_alpha, radius=5)
        text(
            slide,
            cx,
            cy,
            cw,
            17,
            part,
            size=9.5,
            color=color,
            font=MONO,
            align="center",
            valign="middle",
        )
        cx += cw + 3
        if index < len(parts) - 1:
            if cx + 12 > x + w:
                cx = x
                cy += 21
            text(slide, cx, cy, 10, 17, "→", size=9.5, color=FAINT, align="center", valign="middle")
            cx += 13


def build_results(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "08 · 结果与错误分析",
        "完成率 66.7% → 100%，差异全部来自回边",
        "三 Agent 版用可控的额外步骤，换来了失败场景的可恢复性；重复工具调用两版均为 0。",
    )

    # KPI cards
    kpis = [(76, 367), (457, 320), (791, 320), (1125, 399)]
    for x, w in kpis:
        rect(slide, x, 196, w, 104, fill=CARD, line=LINE, radius=19)

    def kpi_label(x: float, w: float, label: str) -> None:
        text(slide, x + 18, 208, w - 36, 16, label, size=11.5, color=FAINT, bold=True)

    kpi_label(76, 367, "总体完成率")
    rich_text(
        slide,
        94,
        228,
        330,
        42,
        [
            {
                "runs": [
                    ("66.7%", {"size": 22, "color": FAINT, "font": NUM}),
                    ("  →  ", {"size": 16, "color": AMBER, "bold": True}),
                    ("100%", {"size": 36, "color": TEAL, "font": NUM}),
                ],
                "line_spacing": 1.0,
            }
        ],
    )
    text(slide, 94, 270, 330, 18, "8/12 → 12/12 · +4 题", size=12, color=MUTED)

    kpi_label(457, 320, "回边任务 back_edge")
    rich_text(
        slide,
        475,
        228,
        290,
        42,
        [
            {
                "runs": [
                    ("0/4", {"size": 22, "color": FAINT, "font": NUM}),
                    ("  →  ", {"size": 16, "color": AMBER, "bold": True}),
                    ("4/4", {"size": 36, "color": TEAL, "font": NUM}),
                ],
                "line_spacing": 1.0,
            }
        ],
    )
    text(slide, 475, 270, 290, 18, "4 个失败场景全部恢复", size=12, color=MUTED)

    kpi_label(791, 320, "重复工具调用")
    text(slide, 809, 228, 280, 42, "0", size=36, color=TEAL, font=NUM)
    text(slide, 809, 270, 280, 18, "单 Agent 与三 Agent 均为 0", size=12, color=MUTED)

    kpi_label(1125, 399, "平均代价")
    rich_text(
        slide,
        1143,
        228,
        370,
        36,
        [
            {
                "runs": [
                    ("+1.09", {"size": 25, "color": TEAL, "font": NUM}),
                    (" 轮  ", {"size": 11, "color": MUTED}),
                    ("+1.08", {"size": 25, "color": TEAL, "font": NUM}),
                    (" 工具  ", {"size": 11, "color": MUTED}),
                    ("+71.4", {"size": 25, "color": TEAL, "font": NUM}),
                    (" ms", {"size": 11, "color": MUTED}),
                ],
                "line_spacing": 1.0,
            }
        ],
    )
    text(
        slide,
        1143,
        270,
        370,
        18,
        "4.08→5.17 轮 · 8.67→9.75 次 · 35.92→107.33 ms",
        size=12,
        color=MUTED,
    )

    # Cases heading
    text(
        slide,
        76,
        314,
        900,
        26,
        "↻  4 个失败案例：如何被回边与确定性门槛消除",
        size=19,
        color=INK,
        font=SERIF,
        bold=True,
    )
    text(
        slide,
        1100,
        318,
        424,
        20,
        "基线失败原因 → 三 Agent 恢复路径",
        size=12,
        color=MUTED,
        align="right",
    )

    cases = [
        (
            "结果层 result",
            "backedge-01",
            "审批驳回后未修复",
            (
                "停在审批驳回，未重新规划，任务失败。",
                "feedback 写状态 → repair 定向替换酒店/付费项 → 重新校验。",
                "生成 revision 2 并进入第 2 轮审批，批准后保存。",
            ),
            ["approval", "repair", "plan", "validate", "approval", "save"],
            "repair",
            "审批 2 轮",
        ),
        (
            "执行层 execution",
            "backedge-02",
            "12306 返回 302，缺交通证据",
            (
                "302 后缺少城际交通证据，未触发修复回边。",
                "Validator 生成 missing_transport_evidence → 只补查 TRAIN。",
                "恢复后重新排程与校验，通过后审批保存。",
            ),
            ["validate", "repair", "research(TRAIN)", "plan", "validate", "approval"],
            "repair",
            "审批 1 轮",
        ),
        (
            "语义层 semantic",
            "backedge-03",
            "营业时间与排程冲突",
            (
                "南京博物院 10:30–12:30 超出 09:00–11:00 开放时段。",
                "确定性排程识别 opening_hours_conflict → 调整/替换景点并保留入场缓冲。",
                "只调整受影响时段，重新校验通过后再审批。",
            ),
            ["validate", "repair", "plan", "validate", "approval"],
            "repair",
            "审批 1 轮",
        ),
        (
            "结果层 result",
            "backedge-04",
            "预算超支 847 元",
            (
                "总额 5,647 元，超过上限 4,800 元。",
                "返回 budget_overrun 与差额 → 替换更经济酒店并用 Decimal 重算。",
                "预算硬约束通过后进入审批并保存。",
            ),
            ["validate", "repair", "plan", "validate", "approval"],
            "repair",
            "审批 1 轮",
        ),
    ]
    case_w = (1448 - 3 * 13) / 4
    for index, (layer, case_id, title, lines, path_parts, hot, approval) in enumerate(cases):
        cx = 76 + index * (case_w + 13)
        cy = 350
        rect(slide, cx, cy, case_w, 314, fill=CARD, line=LINE, radius=19)
        pill_w = text_width_estimate(layer, 11) + 20
        pill(
            slide,
            cx + 16,
            cy + 14,
            pill_w,
            23,
            layer,
            fill=AMBER_SOFT if "result" in layer else SLATE_SOFT,
            color=AMBER_DEEP if "result" in layer else SLATE,
            size=11,
        )
        text(
            slide,
            cx + case_w - 108,
            cy + 17,
            92,
            18,
            case_id,
            size=10.5,
            color=FAINT,
            font=MONO,
            align="right",
        )
        text(
            slide,
            cx + 16,
            cy + 43,
            case_w - 32,
            48,
            title,
            size=18,
            color=INK,
            font=SERIF,
            bold=True,
            line_spacing=1.25,
        )
        labels = [
            ("基线", "F6E8E4", DANGER, MUTED),
            ("修复", TEAL_SOFT, TEAL, INK_SOFT),
            ("结果", AMBER_SOFT, AMBER_DEEP, INK_SOFT),
        ]
        for line_index, ((tag, tag_bg, tag_fg, body_color), body) in enumerate(zip(labels, lines, strict=True)):
            ly = cy + 92 + line_index * 46
            rect(slide, cx + 16, ly + 1, 32, 17, fill=tag_bg, radius=4)
            text(
                slide,
                cx + 16,
                ly + 1,
                32,
                17,
                tag,
                size=9.5,
                color=tag_fg,
                bold=True,
                align="center",
                valign="middle",
            )
            text(
                slide,
                cx + 54,
                ly,
                case_w - 70,
                44,
                body,
                size=12.5,
                color=body_color,
                line_spacing=1.38,
            )
        _case_path(slide, cx + 16, cy + 232, case_w - 32, path_parts, hot)
        line(slide, cx + 16, cy + 282, cx + case_w - 16, cy + 282, color=LINE_SOFT)
        rich_text(
            slide,
            cx + 16,
            cy + 287,
            case_w - 32,
            20,
            [
                {
                    "runs": [
                        ("完成 ", {"size": 11, "color": FAINT}),
                        ("是", {"size": 11, "color": TEAL, "bold": True}),
                        (" · 修复 1 次", {"size": 11, "color": FAINT}),
                    ],
                    "line_spacing": 1.0,
                }
            ],
        )
        text(
            slide,
            cx + case_w - 100,
            cy + 287,
            84,
            20,
            approval,
            size=11,
            color=FAINT,
            align="right",
        )

    # Insight row
    insights = [
        (
            76,
            TEAL3,
            TEAL_SOFT,
            TEAL,
            "↗",
            "提升集中在回边",
            "normal 与 negative 两版都通过；差异全部来自 4 个必须修复或恢复的任务。",
        ),
        (
            563,
            AMBER,
            AMBER_SOFT,
            AMBER_DEEP,
            "◷",
            "代价可观测",
            "平均 +1.09 轮、+1.08 次工具、+71.4 ms；修复合计 5 次，审批合计 10 轮。",
        ),
        (
            1050,
            SLATE,
            SLATE_SOFT,
            SLATE,
            "◇",
            "没有牺牲安全边界",
            "重复工具调用 0；负例 0 审批、0 写工具；不可行约束最终输出 blocked。",
        ),
    ]
    for ix, accent, icon_bg, icon_fg, glyph, title, desc in insights:
        rect(slide, ix, 676, 474, 98, fill=CARD, fill_alpha=0.82, line=LINE, radius=16)
        rect(slide, ix, 676, 3, 98, fill=accent, radius=2)
        rect(slide, ix + 16, 696, 27, 27, fill=icon_bg, radius=8)
        text(
            slide,
            ix + 16,
            696,
            27,
            27,
            glyph,
            size=14,
            color=icon_fg,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, ix + 53, 688, 400, 22, title, size=13.5, color=INK, bold=True)
        text(slide, ix + 53, 712, 405, 48, desc, size=12, color=MUTED, line_spacing=1.4)
    text(slide, 76, 794, 24, 20, "⚠", size=13, color=AMBER_DEEP, bold=True)
    text(
        slide,
        100,
        792,
        1424,
        22,
        "评估条件：deterministic-fake-agent + Fake Tools，单轮、无网络；token 与成本为 0，耗时不代表真实 MCP 延迟。结论用于验证编排与回边机制，而非真实模型性能。",
        size=12,
        color=MUTED,
    )
    add_footer(slide, "0:55", 9)


# ---------------------------------------------------------------------------
# Slide 10 — Team
# ---------------------------------------------------------------------------
def build_team(prs: Any) -> None:
    slide = new_slide(prs)
    add_light_background(slide)
    add_header(
        slide,
        "09 · 小组分工",
        "架构牵头、数据支撑、评估闭环",
        "三人分工覆盖系统架构设计、数据来源与 MCP 接入、测试与评估，形成从设计到验证的完整闭环。",
    )
    members = [
        {
            "x": 76,
            "accent": TEAL3,
            "soft": TEAL_SOFT,
            "fg": TEAL,
            "avatar": "组",
            "name": "组长",
            "en": "LEAD · ARCHITECTURE & ORCHESTRATION",
            "role": "系统架构设计 · Agent 流程编排",
            "duties": [
                "系统架构设计：3 Agent + 确定性服务 + MCP 数据层整体架构",
                "Agent 流程编排：主链路、条件回边、人工审批与跨进程恢复",
                "技术方案与协作：状态模型、接口边界、质量目标与项目推进",
            ],
            "outputs": ["总体架构方案与模块边界", "可恢复的 Agent 主流程", "技术文档与答辩主线"],
            "tags": ["系统架构", "LangGraph", "状态模型", "interrupt", "可恢复"],
            "answer_em": "项目整体、系统架构与流程编排",
            "answer_rest": "重点：为什么这样设计、Agent 如何协作、失败如何恢复",
        },
        {
            "x": 564,
            "accent": AMBER,
            "soft": AMBER_SOFT,
            "fg": AMBER_DEEP,
            "avatar": "A",
            "name": "成员 A",
            "en": "MEMBER A · DATA SOURCES & MCP",
            "role": "数据来源获取 · MCP 工具接入",
            "duties": [
                "数据来源建设：接入 12306、高德、飞猪、Trip.com、Tavily",
                "MCP 工具接入：工具发现、参数映射、结果归一化与统一网关",
                "数据可用性保障：只读边界、写工具隔离、超时重试与熔断诊断",
            ],
            "outputs": ["5 类 MCP 数据源接入", "统一工具网关与服务诊断", "多源数据归一化与降级"],
            "tags": ["MCP", "ToolGateway", "数据归一化", "只读白名单", "可观测"],
            "answer_em": "数据来源、MCP 工具接入与异常处理",
            "answer_rest": "重点：多源数据如何统一、外部服务失败如何降级",
        },
        {
            "x": 1052,
            "accent": SLATE,
            "soft": SLATE_SOFT,
            "fg": SLATE,
            "avatar": "C",
            "name": "成员 C",
            "en": "MEMBER C · TESTING & EVALUATION",
            "role": "测试保障 · 评估分析",
            "duties": [
                "测试保障：单元、集成、端到端测试与自动化质量门禁",
                "评估设计：固定 12 题，对比单 Agent 基线与三 Agent 改进版",
                "结果分析：六层错误分类、失败案例定位、评估报告与改进建议",
            ],
            "outputs": ["自动化测试与质量门禁", "固定 12 题评估集与报告", "失败案例定位与改进建议"],
            "tags": ["pytest", "固定 12 题", "六层错误", "对照实验", "错误分析"],
            "answer_em": "测试评估与结果分析",
            "answer_rest": "重点：12 题对照实验、错误分层与失败案例",
        },
    ]
    for member in members:
        x = member["x"]
        w = 472
        rect(slide, x, 196, w, 550, fill=CARD, line=LINE, radius=23)
        rect(slide, x + 1, 196, w - 2, 4, fill=member["accent"], radius=2)
        rect(slide, x + 22, 220, 46, 46, fill=member["soft"], radius=14)
        text(
            slide,
            x + 22,
            220,
            46,
            46,
            member["avatar"],
            size=23,
            color=member["fg"],
            font=SERIF,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, x + 80, 216, 360, 34, member["name"], size=25, color=INK, font=SERIF, bold=True)
        text(slide, x + 80, 250, 370, 16, member["en"], size=11, color=FAINT, bold=True)
        role_w = text_width_estimate(member["role"], 13) + 22
        pill(
            slide,
            x + 22,
            280,
            role_w,
            28,
            member["role"],
            fill=member["soft"],
            color=member["fg"],
            size=13,
        )

        text(slide, x + 22, 324, 300, 16, "核心职责", size=11, color=FAINT, bold=True)
        for index, duty in enumerate(member["duties"]):
            dy = 346 + index * 40
            oval(slide, x + 22, dy + 4, 17, 17, fill=member["soft"])
            text(
                slide,
                x + 22,
                dy + 4,
                17,
                17,
                "✓",
                size=9,
                color=member["fg"],
                bold=True,
                align="center",
                valign="middle",
            )
            text(slide, x + 48, dy, 402, 38, duty, size=14, color=INK_SOFT, line_spacing=1.45)

        text(slide, x + 22, 478, 300, 16, "主要产出", size=11, color=FAINT, bold=True)
        for index, output in enumerate(member["outputs"]):
            oy = 500 + index * 23
            oval(slide, x + 24, oy + 9, 4, 4, fill=member["accent"])
            text(slide, x + 38, oy, 412, 20, output, size=13, color=MUTED)

        text(slide, x + 22, 582, 300, 16, "关键词", size=11, color=FAINT, bold=True)
        tx = x + 22.0
        for tag in member["tags"]:
            tw = text_width_estimate(tag, 12) + 20
            rect(slide, tx, 604, tw, 26, fill=member["soft"], radius=13)
            text(
                slide,
                tx,
                604,
                tw,
                26,
                tag,
                size=12,
                color=member["fg"],
                font=MONO,
                bold=True,
                align="center",
                valign="middle",
            )
            tx += tw + 6

        rect(slide, x + 20, 662, 432, 68, fill=TEAL, fill_alpha=0.05, line=LINE_SOFT, radius=13)
        text(slide, x + 34, 670, 380, 20, "答辩主答", size=13.5, color=INK, bold=True)
        rich_text(
            slide,
            x + 34,
            690,
            404,
            36,
            [
                {
                    "runs": [
                        (member["answer_em"], {"size": 13, "color": member["fg"], "bold": True})
                    ],
                    "line_spacing": 1.25,
                },
                {
                    "runs": [(member["answer_rest"], {"size": 12.5, "color": MUTED})],
                    "line_spacing": 1.25,
                },
            ],
        )

    collab = [
        (76, "↗", "架构牵头：", "组长负责系统架构与 Agent 流程编排，明确模块边界"),
        (562.67, "▤", "数据支撑：", "成员 A 保障多源数据获取与 MCP 工具稳定接入"),
        (1049.33, "✓", "评估闭环：", "成员 C 用测试与评估验证效果，驱动持续迭代"),
    ]
    for cx, glyph, label, body in collab:
        rect(slide, cx, 760, 474.67, 52, fill=CARD, fill_alpha=0.82, line=LINE, radius=14)
        text(
            slide,
            cx + 14,
            760,
            22,
            52,
            glyph,
            size=16,
            color=AMBER_DEEP,
            bold=True,
            valign="middle",
        )
        rich_text(
            slide,
            cx + 40,
            760,
            422,
            52,
            [
                {
                    "runs": [
                        (label, {"size": 12, "color": INK, "bold": True}),
                        (body, {"size": 12, "color": MUTED}),
                    ],
                    "line_spacing": 1.3,
                }
            ],
            valign="middle",
        )
    add_footer(slide, "0:40", 10)


# ---------------------------------------------------------------------------
# Slide 11 — Closing
# ---------------------------------------------------------------------------
def build_closing(prs: Any) -> None:
    slide = new_slide(prs)
    add_dark_background(slide, cover=False)
    line(slide, 76, 62, 104, 62, color=AMBER, width=1.2)
    text(slide, 116, 50, 700, 24, "10 · 总结与展望", size=15, color=YELLOW, bold=True)

    rich_text(
        slide,
        76,
        128,
        730,
        152,
        [
            {
                "runs": [
                    ("让旅行规划", {"size": 58, "color": CREAM, "font": SERIF, "bold": True}),
                    ("可复核", {"size": 58, "color": YELLOW, "font": SERIF, "bold": True}),
                    ("，", {"size": 58, "color": CREAM, "font": SERIF, "bold": True}),
                ],
                "line_spacing": 1.2,
            },
            {
                "runs": [
                    ("也让失败", {"size": 58, "color": CREAM, "font": SERIF, "bold": True}),
                    ("可恢复", {"size": 58, "color": YELLOW, "font": SERIF, "bold": True}),
                    ("。", {"size": 58, "color": CREAM, "font": SERIF, "bold": True}),
                ],
                "line_spacing": 1.2,
            },
        ],
    )
    text(
        slide,
        76,
        294,
        700,
        64,
        "不是让模型“看起来会规划”，而是把证据、确定性门槛、人工审批和恢复机制放进主流程。",
        size=18,
        color=CREAM,
        alpha=0.68,
        line_spacing=1.55,
    )
    summaries = [
        (
            "✓",
            "已落地",
            "3 Agent 主链路 · 确定性门槛 · 受控 ReAct · MCP 工程化 · 审批/幂等/恢复 · 8 文件交付包 · 前端",
        ),
        (
            "✓",
            "已证实",
            "固定 12 题完成率 12/12；真实 DeepSeek + 真实 MCP 跑通；524 后端测试 + 32 前端测试全部通过",
        ),
        (
            "◇",
            "已守住边界",
            "查询只读；批准前不写；不自动订票、下单或支付；查不到就标记待确认，不编造实时信息",
        ),
    ]
    for index, (glyph, title, body) in enumerate(summaries):
        sy = 374 + index * 84
        rect(
            slide,
            76,
            sy,
            728,
            74,
            fill=CREAM,
            fill_alpha=0.06,
            line=CREAM,
            line_alpha=0.1,
            radius=14,
        )
        rect(slide, 90, sy + 22, 27, 27, fill=YELLOW, fill_alpha=0.16, radius=9)
        text(
            slide,
            90,
            sy + 22,
            27,
            27,
            glyph,
            size=14,
            color=YELLOW,
            bold=True,
            align="center",
            valign="middle",
        )
        text(slide, 130, sy + 11, 650, 22, title, size=14.5, color=CREAM, bold=True)
        text(
            slide, 130, sy + 34, 655, 34, body, size=12.5, color=CREAM, alpha=0.6, line_spacing=1.35
        )

    # Roadmap card
    rect(
        slide,
        850,
        128,
        674,
        470,
        fill=CREAM,
        fill_alpha=0.07,
        line=CREAM,
        line_alpha=0.16,
        radius=26,
    )
    text(slide, 878, 150, 560, 34, "↗  下一步", size=26, color=CREAM, font=SERIF, bold=True)
    text(
        slide,
        878,
        186,
        600,
        20,
        "从“编排有效”走向“真实模型与复杂场景可度量”",
        size=13,
        color=CREAM,
        alpha=0.5,
    )
    roadmap = [
        (
            "01",
            "真实模型对照实验",
            "在同一 12 题、同一 MCP 工具集上补齐 token、成本、延迟与多轮方差",
        ),
        ("02", "稳定性与鲁棒性矩阵", "系统化覆盖超时、限流、Schema 不兼容、并发用户与审批并发"),
        ("03", "场景与体验扩展", "多城市、复杂换乘、预算边界；审批差异对比与更细粒度的可观测面板"),
    ]
    for index, (num, title, body) in enumerate(roadmap):
        ry = 220 + index * 116
        line(slide, 878, ry, 1496, ry, color=CREAM, alpha=0.1)
        text(slide, 878, ry + 18, 40, 30, num, size=24, color=YELLOW, font=NUM)
        text(slide, 924, ry + 16, 560, 24, title, size=16, color=CREAM, bold=True)
        text(slide, 924, ry + 44, 560, 46, body, size=13, color=CREAM, alpha=0.6, line_spacing=1.45)

    # Closing thanks
    line(slide, 76, 786, 1524, 786, color=CREAM, alpha=0.13)
    rich_text(
        slide,
        76,
        800,
        800,
        34,
        [
            {
                "runs": [
                    (
                        "事实可追溯 · 硬约束可计算 · 副作用可审批 · ",
                        {"size": 18, "color": CREAM, "alpha": 0.62, "font": SERIF},
                    ),
                    ("失败可恢复", {"size": 18, "color": YELLOW, "font": SERIF}),
                ],
                "line_spacing": 1.0,
            }
        ],
        valign="middle",
    )
    rich_text(
        slide,
        960,
        792,
        564,
        44,
        [
            {
                "runs": [
                    ("谢谢聆听 · ", {"size": 31, "color": CREAM, "font": SERIF, "bold": True}),
                    ("欢迎提问", {"size": 31, "color": YELLOW, "font": SERIF, "bold": True}),
                ],
                "align": "right",
                "line_spacing": 1.0,
            }
        ],
        align="right",
        valign="middle",
    )
    add_footer(slide, "0:25", 11, dark=True)


def main() -> None:
    """Build the editable defense deck and attach speaker notes."""
    prs = Presentation()
    prs.slide_width = Emu(12192000)
    prs.slide_height = Emu(6858000)
    build_cover(prs)
    build_why(prs)
    build_architecture(prs)
    build_reviewable(prs)
    build_tools(prs)
    build_trust(prs)
    build_real_run(prs)
    build_eval(prs)
    build_results(prs)
    build_team(prs)
    build_closing(prs)

    source = Path("docs/defense-slides.html").read_text(encoding="utf-8")
    pattern = re.compile(
        r'<section class="slide[^"]*" data-title="([^"]*)" data-time="([^"]*)" data-notes="([^"]*)"'
    )
    notes = pattern.findall(source)
    if len(notes) != len(prs.slides):
        raise ValueError(f"expected {len(prs.slides)} notes, found {len(notes)}")
    for slide, (title, time_hint, note) in zip(prs.slides, notes, strict=True):
        add_notes(slide, time_hint, html.unescape(title), html.unescape(note))

    cp = prs.core_properties
    cp.title = "可复核的旅行规划 Agent · 答辩演示（可编辑元素版）"
    cp.subject = "基于 LangGraph 的多 Agent 旅行规划系统答辩"
    cp.author = "Travel Agent 项目组"
    cp.keywords = "旅行规划, Agent, LangGraph, MCP, 答辩, 可编辑"
    cp.comments = "由 scripts/build_defense_pptx_editable.py 生成；前景文字与卡片为原生可编辑元素。"
    cp.category = "答辩演示"

    out = Path("docs/defense-slides-editable.pptx")
    prs.save(out)
    print("saved", out)


if __name__ == "__main__":
    main()
