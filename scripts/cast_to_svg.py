"""Render an asciinema v2 recording as a self-contained animated SVG.

  python scripts/cast_to_svg.py docs/demo/injection-demo.cast docs/demo/injection-demo.svg

No dependencies. Lines appear at their recorded timestamps, the animation
holds on the final frame, then loops. Supports the basic ANSI SGR codes the
demo scripts emit (bold, dim, red/green/yellow/cyan). The result renders on
GitHub (README ``<img>``), in browsers and in most Markdown viewers.
"""

import json
import re
import sys
from html import escape

FONT_SIZE = 14
LINE_HEIGHT = 19
CHAR_WIDTH = 8.43  # monospace advance at 14px
PAD_X, PAD_TOP, PAD_BOTTOM = 18, 46, 18
HOLD_SECONDS = 4.0

COLORS = {
    "fg": "#d6d3cc",
    "dim": "#8a877f",
    "31": "#ff6b61",
    "32": "#5fd38d",
    "33": "#f2c14e",
    "36": "#5cc8e0",
    "bg": "#16161a",
    "bar": "#25252b",
}

_SGR = re.compile(r"\x1b\[([0-9;]*)m")


def parse_line(text: str):
    """Split ANSI-styled text into (segment, fill, bold) spans."""
    spans, pos = [], 0
    fill, bold = COLORS["fg"], False
    for m in _SGR.finditer(text):
        if m.start() > pos:
            spans.append((text[pos : m.start()], fill, bold))
        for code in (m.group(1) or "0").split(";"):
            if code in ("0", ""):
                fill, bold = COLORS["fg"], False
            elif code == "1":
                bold = True
            elif code == "2":
                fill = COLORS["dim"]
            elif code in COLORS:
                fill = COLORS[code]
        pos = m.end()
    if pos < len(text):
        spans.append((text[pos:], fill, bold))
    return spans


def load_cast(path: str):
    with open(path, encoding="utf-8") as f:
        header = json.loads(f.readline())
        lines, buffer = [], ""
        for raw in f:
            t, kind, data = json.loads(raw)
            if kind != "o":
                continue
            buffer += data
            while "\r\n" in buffer:
                text, buffer = buffer.split("\r\n", 1)
                lines.append((float(t), text))
    return header, lines


def render(header: dict, lines: list) -> str:
    visible_len = max(len(_SGR.sub("", text)) for _, text in lines) if lines else 40
    width = int(PAD_X * 2 + visible_len * CHAR_WIDTH) + 10
    height = PAD_TOP + PAD_BOTTOM + LINE_HEIGHT * len(lines)
    total = (lines[-1][0] if lines else 0) + HOLD_SECONDS

    styles, texts = [], []
    for i, (t, text) in enumerate(lines):
        start = max(0.0, min(99.0, t / total * 100))
        styles.append(
            f"@keyframes l{i}{{0%,{start:.2f}%{{opacity:0}}"
            f"{min(start + 0.4, 99.5):.2f}%,98%{{opacity:1}}100%{{opacity:0}}}}"
            f".l{i}{{animation:l{i} {total:.2f}s linear infinite}}"
        )
        y = PAD_TOP + LINE_HEIGHT * (i + 1) - 5
        tspans = "".join(
            f'<tspan fill="{fill}"{" font-weight=\"700\"" if bold else ""}>'
            f"{escape(seg)}</tspan>"
            for seg, fill, bold in parse_line(text)
        )
        texts.append(
            f'<text class="l{i}" x="{PAD_X}" y="{y}" xml:space="preserve">{tspans}</text>'
        )

    title = escape(header.get("title", "terminal"))
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{title}">
<title>{title}</title>
<style>
text{{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;font-size:{FONT_SIZE}px}}
{"".join(styles)}
@media (prefers-reduced-motion: reduce){{text{{animation:none!important;opacity:1!important}}}}
</style>
<rect width="{width}" height="{height}" rx="10" fill="{COLORS['bg']}"/>
<rect width="{width}" height="30" rx="10" fill="{COLORS['bar']}"/>
<rect y="20" width="{width}" height="10" fill="{COLORS['bar']}"/>
<circle cx="20" cy="15" r="6" fill="#ff5f57"/><circle cx="40" cy="15" r="6" fill="#febc2e"/><circle cx="60" cy="15" r="6" fill="#28c840"/>
<text x="{width / 2}" y="19" text-anchor="middle" fill="{COLORS['dim']}" style="font-size:12px">{title}</text>
{"".join(texts)}
</svg>
"""


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    header, lines = load_cast(sys.argv[1])
    with open(sys.argv[2], "w", encoding="utf-8") as f:
        f.write(render(header, lines))
    print(f"wrote {sys.argv[2]} ({len(lines)} lines)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
