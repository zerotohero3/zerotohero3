#!/usr/bin/env python3
"""Compile the profile locally. Use --refresh to check GitHub for new work,
or --preview to build a local HTML preview. Python dependencies are pinned in
.github/workflows/render.yml.
"""

import argparse
import hashlib
import html
import io
import json
import pathlib
import urllib.request
import webbrowser

import uharfbuzz as hb
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

import contributions

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "assets"
CACHE = ROOT / ".cache"
W = 1000

# Tuned to GitHub's own palette so the page reads as one surface, not as cards.
THEMES = {
    "dark": dict(ink="#F1EFEA", mute="#989FA9", acc="#FF592A"),
    "light": dict(ink="#18191C", mute="#656D76", acc="#E34213"),
}
# Fonts are pinned to one google/fonts commit and checked byte for byte, so the
# same source always compiles to the same SVGs.
FONTS_AT = "https://raw.githubusercontent.com/google/fonts/bd8f81ddb5c74d5c8897b36ad88b440266245103/ofl/"
FONTS = {
    "geist/Geist%5Bwght%5D.ttf": "73894e0448cae90a92b6c2f8732b7bb9acb7b94c418bff559dad4a18e1de9659",
    "geistmono/GeistMono%5Bwght%5D.ttf": "d00e590b8eb3a59acc329b2d044fd143ae935090b7da33199ebee27cc7de8196",
    "instrumentserif/InstrumentSerif-Italic.ttf": "08939b8bdf534afec24ae0ef5e03f948940cd9a8fe08e7fecbad040e62327385",
}


def fetch(path):
    dst = CACHE / pathlib.Path(path).name.replace("%5B", "[").replace("%5D", "]")
    if not dst.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(FONTS_AT + path, dst)
    data = dst.read_bytes()
    if hashlib.sha256(data).hexdigest() != FONTS[path]:
        dst.unlink()
        raise SystemExit(f"checksum mismatch: {path}")
    return io.BytesIO(data)


class Face:
    def __init__(self, key, path, wght=None, features=None):
        tt = TTFont(fetch(path))
        if wght:
            tt = instancer.instantiateVariableFont(tt, {"wght": wght})
        buf = io.BytesIO()
        tt.save(buf)
        data = buf.getvalue()
        self.key, self.features = key, features or {}
        self.tt = TTFont(io.BytesIO(data))
        self.hb = hb.Font(hb.Face(data))
        self.glyphs = self.tt.getGlyphSet()
        self.order = self.tt.getGlyphOrder()
        self.upm = self.tt["head"].unitsPerEm

    def layout(self, text, track=0.0):
        """Shape `text`; returns [(gid, x)] and the advance, in font units."""
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.hb, buf, self.features)
        pen, out = 0.0, []
        for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
            out.append((info.codepoint, pen + pos.x_offset))
            pen += pos.x_advance + track * self.upm
        return out, (pen - track * self.upm) if out else 0.0

    def width(self, text, size, track=0.0):
        return self.layout(text, track)[1] * size / self.upm

    def path(self, gid):
        pen = SVGPathPen(self.glyphs, ntos=lambda n: f"{n:.0f}")
        self.glyphs[self.order[gid]].draw(pen)
        return pen.getCommands()

    def bounds(self, gid):
        pen = BoundsPen(self.glyphs)
        self.glyphs[self.order[gid]].draw(pen)
        return pen.bounds

    def ink(self, text, size, track=0.0):
        """Left and right edges of the inked area, in px from the pen origin."""
        glyphs, _ = self.layout(text, track)
        k = size / self.upm
        (g0, x0), (g1, x1) = glyphs[0], glyphs[-1]
        return (x0 + self.bounds(g0)[0]) * k, (x1 + self.bounds(g1)[2]) * k


class Doc:
    def __init__(self, name, title, theme):
        self.name, self.title, self.t = name, title, THEMES[theme]
        self.h, self.defs, self.body, self.css = 0, {}, [], []

    def glyph(self, face, gid):
        ref = f"{face.key}{gid}"
        if ref not in self.defs:
            self.defs[ref] = face.path(gid)
        return ref if self.defs[ref] else None

    def place(self, face, glyphs, x, y, size, cls="ink"):
        """Outlined glyphs at (x, y) baseline; glyph x positions in font units."""
        k = size / face.upm
        uses = "".join(
            f'<use href="#{ref}" x="{gx:.0f}"/>'
            for gid, gx in glyphs
            if (ref := self.glyph(face, gid))
        )
        return f'<g class="{cls}" transform="translate({x:.2f} {y:.2f}) scale({k:.5f} {-k:.5f})">{uses}</g>'

    def text(self, face, s, x, y, size, cls="ink", anchor="start", track=0.0):
        glyphs, adv = face.layout(s, track)
        w = adv * size / face.upm
        x -= {"start": 0, "middle": w / 2, "end": w}[anchor]
        return self.place(face, glyphs, x, y, size, cls)

    def add(self, *markup):
        self.body.extend(markup)

    def clip(self, key, x, y, w, h):
        ref = f"{self.name}-{key}"
        self.add(f'<clipPath id="{ref}"><rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"/></clipPath>')
        return ref

    def svg(self):
        t, title = self.t, html.escape(self.title)
        css = (
            f".ink{{fill:{t['ink']}}}.mute{{fill:{t['mute']}}}.acc{{fill:{t['acc']}}}"
            + "".join(self.css)
            + "@media (prefers-reduced-motion:reduce){*{animation:none!important}}"
        )
        defs = "".join(f'<path id="{k}" d="{d}"/>' for k, d in self.defs.items() if d)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {self.h:.0f}" '
            f'width="{W}" height="{self.h:.0f}" role="img" aria-label="{title}">'
            f"<title>{title}</title><style>{css}</style><defs>{defs}</defs>"
            f'{"".join(self.body)}</svg>\n'
        )


SANS = "geist/Geist%5Bwght%5D.ttf"
display = Face("d", SANS, 625)
sans = Face("a", SANS, 450)
mono = Face("m", "geistmono/GeistMono%5Bwght%5D.ttf", 480, {"calt": False, "liga": False})
serif = Face("s", "instrumentserif/InstrumentSerif-Italic.ttf")


def coil(doc, x, y):
    """The last letter encodes the first.

    Trace a circle at radius 94. Each ellipse crosses it twice, giving exactly
    122 crossings for z and 104 for h. Reverse the winding when the bits flip.
    """
    doc.add(f'<g transform="translate({x} {y}) scale(.9392)">'
            f'<g class="coil" fill="none" stroke="{doc.t["acc"]}" stroke-width="2.7">')
    doc.add('<defs><ellipse id="rib" rx="43" ry="76" transform="translate(94 0) rotate(29)"/></defs>')
    for ch, sign in (("z", 1), ("h", -1)):
        n = ord(ch) // 2
        doc.add(f'<g class="ring-{ch}" transform="scale(1 {sign})">')
        for i in range(n):
            doc.add(f'<use href="#rib" transform="rotate({360 * i / n:.4f})"/>')
        doc.add('</g>')
    doc.add('</g></g>')


def hero(theme):
    doc = Doc("hero", "zero → hero. Two bits apart. precision requires rupture.", theme)
    size, base = 503, 364
    for char, x in zip("zher", (1, 1, 254, 534)):
        left = display.ink(char, size)[0]
        letter = doc.text(display, char, x - left, base, size)
        if char in "zh":
            band = doc.clip(char, 0, 0, 250, base + 3)
            doc.add(f'<g clip-path="url(#{band})"><g class="{char}">{letter}</g></g>')
        else:
            doc.add(letter)
    coil(doc, 855, 230)
    doc.css.append("""
    .bits{transform:translate(998px,45px) scale(.65) translate(-998px,-42px)}
    @media(max-width:420px){
      .letter{display:none}
      .bits{transform:translate(597px,46px) scale(1.1) translate(-566px,-42px)}
      .right{transform:translateX(-85px)}
      .arrow{transform:translateX(-22px)}
      .motto{transform:translateY(486px) scale(1.16) translateY(-486px)}
    }
    .ring-h {opacity:0}
    @keyframes reveal {0%,36%,93%,100%{opacity:0} 42%,86%{opacity:1}}
    @keyframes hide {0%,36%,93%,100%{opacity:1} 42%,86%{opacity:0}}
    .h {transform:translateY(380px)}
    @keyframes swap {0%,33%,95%,100%{transform:translateY(0)} 45%,83%{transform:translateY(-380px)}}
    @keyframes join {0%,33%,95%,100%{transform:translateY(380px)} 45%,83%{transform:translateY(0)}}
    @keyframes spin {0%,33%,95%,100%{transform:rotate(0)} 45%,83%{transform:rotate(90deg)}}
    .z,.h,.coil,.ring-h,.ring-z{animation:swap 8s cubic-bezier(.78,0,.22,1) infinite}
    .ring-h{animation-name:reveal}.ring-z{animation-name:hide}
    .h{animation-name:join}.coil{animation-name:spin}
    """)
    doc.add(doc.text(serif, "Two bits apart.", 254, 45, 41))
    doc.add('<g class="bits">')
    for ch, x, side in (("z", 527, "left"), ("h", 803, "right")):
        doc.add(f'<g class="{side}">',
                '<g class="letter">', doc.text(mono, ch, x, 42, 30), '</g>')
        for i, bit in enumerate(f"{ord(ch):08b}"):
            cls = "acc" if (ord('h') ^ ord('z')) & (128 >> i) else "mute"
            doc.add(doc.text(mono, bit, x + 39 + 19.5 * i, 42, 30, cls))
        doc.add('</g>')
    doc.add('<g class="arrow">', doc.text(mono, "→", 762, 42, 30, "mute", "middle"), '</g></g>')

    doc.add('<g class="motto">')
    phrase = "precision requires"
    y = 486
    doc.add(doc.text(sans, phrase, -3, y, 62, track=-.045))
    x = sans.width(phrase, 62, -.045) + 15
    word = doc.text(serif, "rupture.", x, y, 82, track=-.02)
    cut = y - 21
    up = doc.clip("above", 0, 390, W, cut - 390)
    down = doc.clip("below", 0, cut, W, 90)
    doc.add(f'<g clip-path="url(#{up})"><g transform="translate(3 0)">{word}</g></g>',
            f'<g clip-path="url(#{down})">{word}</g>')
    doc.add('</g>')
    doc.h = 532
    return doc


def heading(theme, count, projects):
    doc = Doc("upstream", f"Open source. {count} contributions to {projects} projects.", theme)
    doc.add('<g class="section">', doc.text(sans, "Open source", -2, 59, 42, track=-.045), '</g>')
    stats = f"{count:02d} patches  /  {projects:02d} projects"
    doc.add('<g class="stats">', doc.text(mono, stats, 998, 55, 19, "mute", anchor="end"), '</g>')
    doc.css.append("""
    @media(max-width:540px){
      .section{transform:translateY(59px) scale(1.38) translateY(-59px)}
      .stats{transform:translate(1000px,55px) scale(1.83) translate(-1000px,-55px)}
    }""")
    doc.h = 78
    return doc


RAW = "https://raw.githubusercontent.com/zerotohero3/zerotohero3/main/assets/"
START, END = "<!-- oss: generated by render.py -->", "<!-- /oss -->"


def picture(name, alt):
    return (
        f'<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="{RAW}{name}.dark.svg">\n'
        f'  <img src="{RAW}{name}.light.svg" width="100%" alt="{html.escape(alt)}">\n</picture>'
    )


def readme(source, grouped, alt):
    if source.count(START) != 1 or source.count(END) != 1 or source.index(START) > source.index(END):
        raise ValueError("Expected exactly one open source block in README.md")
    before, after = source.split(START)[0], source.split(END)[1]
    block = f'<h2>{picture("upstream", alt)}</h2>\n\n{contributions.section(grouped)}'
    return f"{before}{START}\n{block}\n{END}{after}"


def build(refresh=False):
    snapshot = OUT / "oss.json"
    prs = json.loads(snapshot.read_text())["prs"]
    if refresh:
        prs = contributions.discover(prs)
    grouped = contributions.groups(prs)
    count = sum(map(len, grouped.values()))
    files = {}
    for theme in THEMES:
        title = heading(theme, count, len(grouped))
        for doc in (hero(theme), title):
            files[OUT / f"{doc.name}.{theme}.svg"] = doc.svg()
    path = ROOT / "README.md"
    files[path] = readme(path.read_text(), grouped, title.title)
    files[snapshot] = json.dumps({"prs": prs}, indent=2, ensure_ascii=False) + "\n"
    for path, content in files.items():
        if not path.exists() or path.read_text() != content:
            path.write_text(content)
    print(f"{count} contributions across {len(grouped)} projects")
    return files[ROOT / "README.md"]


def preview(body):
    # The README uses GitHub's HTML subset. No Markdown engine or server needed.
    page = CACHE / "preview.html"
    page.parent.mkdir(exist_ok=True)
    template = (ROOT / "preview.html").read_text()
    page.write_text(template.replace("<!-- readme -->", body.replace(RAW, "../assets/")))
    print(page.as_uri())
    webbrowser.open(page.as_uri())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="update the saved contributions from GitHub")
    parser.add_argument("--preview", action="store_true", help="open a local preview in the browser")
    args = parser.parse_args()
    body = build(args.refresh)
    if args.preview:
        preview(body)
