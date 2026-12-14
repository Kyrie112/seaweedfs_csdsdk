#!/usr/bin/env python3
"""Apply a restrained system-conference figure style to SVG output."""

import re


COLOR_MAP = {
    "#3B6EA8": "#3F6590",
    "#E28E2B": "#B57C31",
    "#3A9B63": "#4F8067",
    "#8C6BB1": "#77638A",
    "#D35D6E": "#A65360",
    "#94A3B8": "#8C8C8C",
    "#1F2937": "#111111",
    "#374151": "#222222",
    "#4B5563": "#333333",
    "#5B6573": "#444444",
    "#6B7280": "#555555",
    "#E5E7EB": "#D8D8D8",
    "#F1F5F9": "#ECECEC",
    "#FBFCFE": "#FFFFFF",
}

FONT_SIZE_MAP = {
    "25": "18",
    "17": "12",
    "16": "12",
    "15": "11",
    "14": "10.5",
    "13": "10",
    "12.5": "10",
    "12": "9.5",
    "11.5": "9.5",
    "11": "9",
    "10.5": "9",
    "10": "8.5",
}


def _font_size(match):
    size = match.group(1)
    return f'font-size="{FONT_SIZE_MAP.get(size, size)}"'


def apply_paper_style(svg):
    """Return a plain, CCF-A-like figure with solid colors and no decoration."""
    text = svg
    for old, new in COLOR_MAP.items():
        text = text.replace(old, new)

    text = re.sub(
        r'font-family="[^"]+"',
        'font-family="DejaVu Sans, sans-serif"',
        text,
    )
    text = re.sub(r'\s+font-weight="600"', "", text)
    text = re.sub(r'font-size="([0-9.]+)"', _font_size, text)

    # Academic figures rely on the caption instead of a second sentence inside
    # the plotting area. The y-axis label and values already carry the unit.
    text = re.sub(
        r'\n<text x="[0-9.]+" y="6[24]" text-anchor="middle"[^>]*>.*?</text>',
        "",
        text,
        count=1,
    )
    text = text.replace(
        'y="38" text-anchor="middle"',
        'y="31" text-anchor="middle" font-weight="bold"',
        1,
    )

    # Solid colors, square corners, and no decorative outlines.
    text = re.sub(r'\s+rx="[^"]+"', "", text)
    text = text.replace('stroke-width="3.5"', 'stroke-width="2.0"')
    text = text.replace('stroke-width="3"', 'stroke-width="1.8"')
    text = re.sub(
        r'(<rect\b[^>]*fill="(?:#3F6590|#B57C31|#4F8067)"[^>]*?)\s+stroke="[^"]+"'
        r'\s+stroke-width="[^"]+"',
        r"\1",
        text,
    )
    return text
