#!/usr/bin/env python3
"""Apply a plain, system-conference figure style to generated SVG."""

import re


COLOR_MAP = {
    "#3B6EA8": "#4477AA",
    "#E28E2B": "#EE7733",
    "#3A9B63": "#228833",
    "#8C6BB1": "#AA3377",
    "#D35D6E": "#CC6677",
    "#94A3B8": "#888888",
    "#1F2937": "#111111",
    "#374151": "#222222",
    "#4B5563": "#333333",
    "#5B6573": "#444444",
    "#6B7280": "#555555",
    "#E5E7EB": "#D8D8D8",
    "#F1F5F9": "#ECECEC",
    "#FBFCFE": "#FFFFFF",
}


def apply_paper_style(svg):
    """Normalize fonts and colors while preserving restrained plot geometry."""
    text = svg
    for old, new in COLOR_MAP.items():
        text = text.replace(old, new)
    text = re.sub(
        r'font-family="[^"]+"',
        'font-family="DejaVu Sans, sans-serif"',
        text,
    )
    text = re.sub(r'\s+font-weight="600"', "", text)
    text = re.sub(r'\s+rx="[^"]+"', "", text)
    return text
