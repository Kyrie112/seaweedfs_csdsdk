#!/usr/bin/env python3
"""Apply a consistent journal-figure style to generated SVG charts."""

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
    "25": "20",
    "17": "15",
    "16": "14",
    "15": "12.5",
    "14": "12",
    "13": "11.5",
    "12.5": "11.5",
    "12": "11",
    "11.5": "10.5",
    "11": "10",
    "10.5": "10",
    "10": "9.5",
}

PATTERN_DEFS = """
<defs>
  <pattern id="hatch-cpu" patternUnits="userSpaceOnUse" width="7" height="7">
    <rect width="7" height="7" fill="#B57C31"/>
    <path d="M-1,7 L7,-1 M3,10 L10,3" stroke="#F8F4EC" stroke-width="1.3" stroke-opacity="0.9"/>
  </pattern>
  <pattern id="hatch-p2p" patternUnits="userSpaceOnUse" width="7" height="7">
    <rect width="7" height="7" fill="#4F8067"/>
    <circle cx="2" cy="2" r="1.05" fill="#F7FAF8"/>
    <circle cx="5.4" cy="5.4" r="1.05" fill="#F7FAF8"/>
  </pattern>
</defs>
"""


def _font_size(match):
    size = match.group(1)
    return f'font-size="{FONT_SIZE_MAP.get(size, size)}"'


def _add_bar_stroke(match):
    tag = match.group(0)
    if "stroke=" in tag:
        return tag
    if tag.endswith("/>"):
        return tag[:-2] + ' stroke="#333333" stroke-width="0.55"/>'
    return tag[:-1] + ' stroke="#333333" stroke-width="0.55">'


def apply_paper_style(svg):
    """Return SVG text styled for a journal or thesis figure."""
    text = svg
    for old, new in COLOR_MAP.items():
        text = text.replace(old, new)

    text = re.sub(
        r'font-family="[^"]+"',
        'font-family="DejaVu Serif, serif"',
        text,
    )
    text = re.sub(r'\s+font-weight="600"', "", text)
    text = re.sub(r'font-size="([0-9.]+)"', _font_size, text)
    text = text.replace(
        'y="64" text-anchor="middle"',
        'y="62" text-anchor="middle"',
    )
    text = re.sub(
        r'(<text x="[0-9.]+" y="62" text-anchor="middle" font-size="12")',
        r'\1 font-style="italic"',
        text,
    )
    text = re.sub(r'\s+rx="[^"]+"', "", text)
    text = text.replace('stroke-width="3.5"', 'stroke-width="2.4"')
    text = text.replace('stroke-width="3"', 'stroke-width="2.0"')

    # Convert CPU/P2P bar swatches to printable patterns after line marks have
    # already received their solid colors.
    text = re.sub(
        r'(<rect\b[^>]*\bfill=")#B57C31(")',
        r'\1url(#hatch-cpu)\2',
        text,
    )
    text = re.sub(
        r'(<rect\b[^>]*\bfill=")#4F8067(")',
        r'\1url(#hatch-p2p)\2',
        text,
    )
    text = re.sub(
        r'<rect\b[^>]*fill="(?:#3F6590|url\(#hatch-cpu\)|url\(#hatch-p2p\))"[^>]*>',
        _add_bar_stroke,
        text,
    )

    marker = '<rect width="100%" height="100%" fill="#FFFFFF"/>'
    if marker in text and "<defs>" not in text:
        text = text.replace(marker, marker + PATTERN_DEFS, 1)
    return text
