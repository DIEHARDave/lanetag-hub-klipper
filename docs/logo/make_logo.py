"""Generate the LaneTag Hub for Klipper logos from LaneTag Hub's.

Usage: python make_logo.py HUB_LOGO_DIR Poppins-Bold.ttf OUTPUT_DIR

HUB_LOGO_DIR is lanetag-hub's docs/logo (made by its make_logo.py). Its art
stays as it is: the four-lane unit, the ESP32 board, the blue "Tag" and the
blue "HUB" tag. A "KLIPPER" pill joins the HUB tag in the same row, right-
aligned where the HUB tag was, so the row reads "HUB KLIPPER" like the
repository name. The pill is the slate of "Lane" (light on the dark-
background logo, where slate would vanish); blue stays the hub's. The square
mark gets the pill across its foot. Letters are Poppins Bold (SIL OFL)
converted to outlines, like the rest of the family. Needs fontTools.
"""
import os
import re
import sys

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont

SRC, FONT, OUT = sys.argv[1], sys.argv[2], sys.argv[3]

INK = "#1b2632"
SLATE_D = "#243241"     # "Lane" in the light logo
DARK_TEXT = "#eef2f6"   # "Lane" in the dark logo
WHITE = "#ffffff"
WORD = "KLIPPER"
TITLE = "LaneTag Hub for Klipper (lanetag-hub-klipper)"


def f(v):
    s = "%.2f" % v
    s = s.rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def text_path(text, x, baseline, size, color, path_id, tracking=0.02):
    """Same as lanetag-hub's make_logo.py: text as one outlined path, and
    its advance width."""
    font = TTFont(FONT)
    gs, cmap = font.getGlyphSet(), font.getBestCmap()
    s = size / font["head"].unitsPerEm
    px, ds = x, []
    for ch in text:
        pen = SVGPathPen(gs, ntos=f)
        gs[cmap[ord(ch)]].draw(TransformPen(pen, (s, 0, 0, -s, px, baseline)))
        ds.append(pen.getCommands())
        px += gs[cmap[ord(ch)]].width * s + tracking * size
    return '<path id="%s" fill="%s" d="%s"/>' % (path_id, color, "".join(ds)), px - x - tracking * size


def pill(x, top, size, h, pad_x, fill, text_color, extra=""):
    """A tag like the hub's: rounded rect with the word centred (cap height
    of Poppins Bold ~0.7 em)."""
    _, w = text_path(WORD, 0, 0, size, text_color, "probe")
    tw = w + 2 * pad_x
    glyphs, _ = text_path(WORD, x + pad_x, top + h / 2 + 0.35 * size, size, text_color,
                          "word-klipper")
    rect = '<rect x="%s" y="%s" width="%s" height="%s" rx="%s" fill="%s"%s/>' % (
        f(x), f(top), f(tw), f(h), f(h * 12 / 56), fill, extra)
    return '<g id="klipper-tag">\n%s\n%s\n</g>' % (rect, glyphs), tw


def lockup(svg, fill, text_color):
    """The KLIPPER pill right-aligned where the HUB tag ended; HUB moves left."""
    m = re.search(r'<g id="hub-tag">\n<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" '
                  r'height="([\d.]+)"', svg)
    hx, top, hw, h = (float(v) for v in m.groups())
    right, gap = hx + hw, 12
    _, kw = pill(0, 0, 40, h, 16, fill, text_color)
    kx = right - kw
    tag_svg, _ = pill(kx, top, 40, h, 16, fill, text_color)
    dx = (kx - gap) - right             # HUB tag shifted left by this
    start = svg.index('<g id="hub-tag">')
    end = svg.index("</g>", start) + len("</g>")
    hub = svg[start:end].replace('<g id="hub-tag">',
                                 '<g id="hub-tag" transform="translate(%s 0)">' % f(dx), 1)
    svg = svg[:start] + hub + "\n" + tag_svg + svg[end:]
    return re.sub(r"<title>[^<]*</title>", "<title>%s</title>" % TITLE, svg)


def mark(svg):
    """The unit with the pill under the box, centred on it (not on the
    canvas: the board hangs off the box's left side), white edge to part it
    from whatever it sits on."""
    vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', svg).group(1).split()]
    bx, bw = (float(v) for v in re.search(
        r'<g id="box-back">\n<rect x="([\d.]+)" y="[\d.]+" width="([\d.]+)"', svg).groups())
    size, h = 34, 50
    _, kw = pill(0, 0, size, h, 14, SLATE_D, WHITE)
    cx = bx + bw / 2
    top = vb[1] + vb[3] - h - 8
    tag_svg, _ = pill(cx - kw / 2, top, size, h, 14, SLATE_D, WHITE,
                      ' stroke="%s" stroke-width="5"' % WHITE)
    svg = svg.replace("</svg>", tag_svg + "\n</svg>")
    return re.sub(r"<title>[^<]*</title>", "<title>%s</title>" % TITLE, svg)


def read(name):
    return open(os.path.join(SRC, name), encoding="utf-8").read()


def write(name, svg):
    open(os.path.join(OUT, name), "w", encoding="utf-8").write(svg)


write("lanetag-hub-klipper-logo.svg", lockup(read("lanetag-hub-logo.svg"), SLATE_D, WHITE))
write("lanetag-hub-klipper-logo-dark.svg",
      lockup(read("lanetag-hub-logo-dark.svg"), DARK_TEXT, INK))
write("lanetag-hub-klipper-mark.svg", mark(read("lanetag-hub-mark.svg")))
