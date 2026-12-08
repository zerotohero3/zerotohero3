#!/usr/bin/env python3
"""render.py — compiles every image in this profile's README.

Each letter is shaped with HarfBuzz and outlined to an SVG path at build time.
No web fonts, no JavaScript, no requests at view time: the same pixels on every
machine. Output is deterministic, and the colophon prints its own hash.

    pip install fonttools==4.66.1 uharfbuzz==0.56.3
    python3 render.py             # compile assets/
    python3 render.py --preview   # ...and open a local replica of the GitHub page
"""

import functools
import hashlib
import html
import io
import json
import math
import os
import pathlib
import re
import sys
import urllib.parse
import urllib.request
import webbrowser

import uharfbuzz as hb
from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = pathlib.Path(__file__).resolve().parent
OUT = ROOT / "assets"
CACHE = ROOT / ".cache"
W = 1000

# Tuned to GitHub's own palette so the page reads as one surface, not as cards.
THEMES = {
    "dark": dict(ink="#E6EDF3", mute="#7D8590", line="#30363D", acc="#FF5B1F"),
    "light": dict(ink="#1F2328", mute="#656D76", line="#D0D7DE", acc="#E8460C"),
}
EASE = "cubic-bezier(.76,0,.24,1)"
REVEAL = "cubic-bezier(.16,1,.3,1)"
PERIOD = "7s"


# Fonts are pinned to one google/fonts commit and checked byte for byte, so the
# same source always compiles to the same SVGs (and the same rev).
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

    def gid(self, char):
        return self.layout(char)[0][0][0]

    def ink(self, text, size, track=0.0):
        """Left and right edges of the inked area, in px from the pen origin."""
        glyphs, _ = self.layout(text, track)
        k = size / self.upm
        (g0, x0), (g1, x1) = glyphs[0], glyphs[-1]
        return (x0 + self.bounds(g0)[0]) * k, (x1 + self.bounds(g1)[2]) * k

    def rise(self, text, size):
        """Highest and lowest inked points, in px above (+) and below (-) the baseline."""
        boxes = [b for gid, _ in self.layout(text)[0] if (b := self.bounds(gid))]
        k = size / self.upm
        return max(b[3] for b in boxes) * k, min(b[1] for b in boxes) * k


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

    def rule(self, y, x0=0, x1=W):
        self.add(f'<path class="rule" d="M{x0} {y}H{x1}"/>')

    def clip(self, key, x, y, w, h):
        ref = f"{self.name}-{key}"
        self.add(f'<clipPath id="{ref}"><rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"/></clipPath>')
        return ref

    def svg(self):
        t, title = self.t, html.escape(self.title)
        css = (
            f".ink{{fill:{t['ink']}}}.mute{{fill:{t['mute']}}}.acc{{fill:{t['acc']}}}"
            f".rule{{fill:none;stroke:{t['line']};stroke-width:1;vector-effect:non-scaling-stroke}}"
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
sans = Face("a", SANS, 400)
bold = Face("b", SANS, 500)
mono = Face("m", "geistmono/GeistMono%5Bwght%5D.ttf", 400, {"calt": False, "liga": False})
serif = Face("s", "instrumentserif/InstrumentSerif-Italic.ttf")

LABEL = dict(size=12, track=0.12)
NAME = "Victor Hugo Macedo Paes Leme"


def label(doc, s, x, y, cls="mute", anchor="start", size=LABEL["size"]):
    return doc.text(mono, s.upper(), x, y, size, cls, anchor, LABEL["track"])


def header(doc, left, right, center=None, y=18, left_cls="mute"):
    doc.add(label(doc, left, 0, y, left_cls), label(doc, right, W, y, anchor="end"))
    if center:
        doc.add(label(doc, center, W / 2, y, anchor="middle"))
    doc.rule(y + 16)
    return y + 16


def swap_keyframes(out, inn, d):
    """`out` leaves upward while `inn` rises into place, then back again: a loop."""
    return (
        f"@keyframes {out}{{0%,36%{{transform:translateY(0);animation-timing-function:{EASE}}}"
        f"50%{{transform:translateY(-{d:.1f}px);animation-timing-function:step-end}}"
        f"86%{{transform:translateY({d:.1f}px);animation-timing-function:{EASE}}}"
        f"98%,to{{transform:translateY(0)}}}}"
        f"@keyframes {inn}{{0%,36%{{transform:translateY({d:.1f}px);animation-timing-function:{EASE}}}"
        f"50%,86%{{transform:translateY(0);animation-timing-function:{EASE}}}"
        f"98%{{transform:translateY(-{d:.1f}px);animation-timing-function:step-end}}"
        f"to{{transform:translateY({d:.1f}px)}}}}"
        f".{out}{{animation:{out} {PERIOD} infinite both}}.{inn}{{animation:{inn} {PERIOD} infinite both}}"
    )


# (00) — zero → hero. 'z' is 0111 1010, 'h' is 0110 1000: two bits apart.
def hero(theme):
    doc = Doc("hero", "zero → hero. 'z' (0111 1010) becomes 'h' (0110 1000): zero and hero are two bits apart.", theme)
    top = header(doc, NAME, "Software Engineer — São Paulo", "(00)", left_cls="ink")

    track = -0.035
    zero, _ = bold.layout("zero", track)
    word, _ = bold.layout("hero", track)
    gh, gz, go = bold.gid("h"), bold.gid("z"), bold.gid("o")
    h_box, o_box = bold.bounds(gh), bold.bounds(go)
    span = word[-1][1] + o_box[2] - h_box[0]
    size = W * bold.upm / span
    k = size / bold.upm
    x0 = -h_box[0] * k
    base = top + 56 + h_box[3] * k

    band_top, band_bot = base - h_box[3] * k - 6, base + 6
    dist = band_bot - band_top
    band = doc.clip("word", 0, band_top, W, dist)
    z_x = word[1][1] - zero[1][1]  # z keeps its own advance and kerning against 'e'

    doc.add(
        doc.place(bold, word[1:], x0, base, size),
        f'<g clip-path="url(#{band})">'
        f'<g class="z" transform="translate(0 {-dist:.1f})">{doc.place(bold, [(gz, z_x)], x0, base, size)}</g>'
        f'<g class="h">{doc.place(bold, [(gh, 0)], x0, base, size, "acc")}</g></g>',
    )
    doc.css.append(swap_keyframes("z", "h", dist))

    # Readout: only the cells that differ roll, left to right, in the accent.
    vsize, vb = 20, base + 104
    lb = vb - 34
    cell = mono.width("0", vsize)
    cols = [("char", "'z'", "'h'"), ("binary", "0111 1010", "0110 1000"), ("hex", "0x7A", "0x68")]
    gap = 44
    widths = [max(len(a) * cell, mono.width(n.upper(), LABEL["size"], LABEL["track"])) for n, a, _ in cols]
    x = W - sum(widths) - gap * (len(cols) - 1)
    rd = doc.clip("readout", x - 4, vb - vsize, W - x + 8, vsize * 1.35)
    rdist = vsize * 1.35
    rolls, n = [], 0
    for (name, a, b), w in zip(cols, widths):
        doc.add(label(doc, name, x, lb))
        for i, (ca, cb) in enumerate(zip(a, b)):
            cx = x + i * cell
            if ca == cb:
                doc.add(doc.text(mono, ca, cx, vb, vsize))
                continue
            delay = f' style="animation-delay:{0.12 + 0.05 * n:.2f}s"'
            rolls.append(
                f'<g class="zs" transform="translate(0 {-rdist:.1f})"{delay}>{doc.text(mono, ca, cx, vb, vsize)}</g>'
                f'<g class="hs"{delay}>{doc.text(mono, cb, cx, vb, vsize, "acc")}</g>'
            )
            n += 1
        x += w + gap
    doc.add(f'<g clip-path="url(#{rd})">{"".join(rolls)}</g>')
    doc.css.append(swap_keyframes("zs", "hs", rdist))

    doc.add(
        doc.text(serif, "Zero and hero are", 0, vb - 36, 36),
        doc.text(serif, "two bits apart.", 0, vb, 36),
    )
    doc.h = vb + 34
    return doc


# (01) — precision requires rupture. One cut at 0.618 of the x-height; the upper
# half slides right until it lands exactly on the margin the lower half misses.
def principle(theme):
    doc = Doc("principle", "precision requires rupture.", theme)
    top = header(doc, "(01)", "First principle")

    l1, l2 = "precision requires", "rupture."
    t1, t2 = -0.035, -0.01
    left, right = bold.ink(l1, 1, t1)
    s1 = W / (right - left)
    up1, down1 = bold.rise(l1, s1)
    b1 = top + 48 + up1
    s2 = 1.9 * s1
    up2, down2 = serif.rise(l2, s2)
    b2 = b1 - down1 + 40 + up2
    shift = round(0.065 * s2)
    x2 = W - shift - serif.ink(l2, s2, t2)[1]
    word = doc.text(serif, l2, x2, b2, s2, track=t2)
    cut = b2 - 0.618 * serif.tt["OS/2"].sxHeight * s2 / serif.upm

    lift = 1.3 * s2
    c1 = doc.clip("l1", -10, b1 - up1 - 8, W + 20, up1 - down1 + 16)
    c2 = doc.clip("l2", -10, b2 - up2 - 8, W + 20, up2 - down2 + 16)
    above = doc.clip("above", -10, b2 - up2 - 10, W + 40, cut - (b2 - up2 - 10))
    below = doc.clip("below", -10, cut, W + 40, b2 - down2 + 10 - cut)
    doc.add(
        f'<g clip-path="url(#{c1})"><g class="rv">{doc.text(bold, l1, -left * s1, b1, s1, track=t1)}</g></g>',
        f'<g clip-path="url(#{c2})"><g class="rv" style="animation-delay:.14s">'
        f'<g clip-path="url(#{below})">{word}</g>'
        f'<g clip-path="url(#{above})"><g class="rup" transform="translate({shift} 0)">{word}</g></g></g></g>',
        f'<rect class="acc cut" x="0" y="{cut - 0.5:.1f}" width="{W}" height="1"/>',
        f'<g class="tag">{doc.text(mono, "0.618", 0, cut - 10, 11, "acc", track=0.12)}</g>',
    )
    doc.css.append(
        f"@keyframes rv{{from{{transform:translateY({lift:.0f}px)}}to{{transform:none}}}}"
        f".rv{{animation:rv 1.4s {REVEAL} .1s both}}"
        f"@keyframes cut{{from{{transform:scaleX(0)}}}}"
        f".cut{{transform-box:fill-box;transform-origin:0 50%;animation:cut .8s {EASE} 1.2s both}}"
        f"@keyframes rup{{from{{transform:none}}to{{transform:translateX({shift}px)}}}}"
        f".rup{{animation:rup .7s cubic-bezier(.85,0,.15,1) 1.9s both}}"
        f"@keyframes tag{{from{{opacity:0}}}}.tag{{animation:tag .6s ease 1.9s both}}"
    )
    doc.h = b2 - down2 + 24
    return doc


STACK = [
    ("Backend", ["C#", "ASP.NET Core", "Entity Framework", "SQL Server"]),
    ("Patterns", ["Event-Driven", "Transactional Outbox"]),
    ("Interface", ["TypeScript", "React", "Tailwind CSS"]),
    ("Platform", ["Azure DevOps", "Docker", "Grafana"]),
    ("AI", ["MCP", "RAG", "SDD"]),
]


# (02) — the stack as a spec sheet. Zero-indexed, hex-numbered.
def index(theme):
    total = sum(len(t) for _, t in STACK)
    names = ", ".join(t for _, tools in STACK for t in tools)
    doc = Doc("index", f"Index of {total} tools: {names}.", theme)
    top = header(doc, "(02)", f"Index — {total:02d}")

    row, size, sup, item_gap, x_items = 72, 28, 11, 26, 230
    i, y = 0, top
    for r, (group, tools) in enumerate(STACK):
        b = y + row / 2 + 0.36 * size
        parts = [label(doc, f"{r:02d}", 0, b), label(doc, group, 48, b)]
        x = x_items
        for tool in tools:
            parts.append(doc.text(sans, tool, x, b, size, track=-0.02))
            x += sans.width(tool, size, -0.02) + 3
            parts.append(doc.text(mono, f"{i:X}", x, b - 0.42 * size, sup, "mute"))
            x += mono.width("0", sup) + item_gap
            i += 1
        parts.append(label(doc, f"({len(tools):02d})", W, b, anchor="end"))
        doc.add(f'<g class="up" style="animation-delay:{0.08 + 0.09 * r:.2f}s">{"".join(parts)}</g>')
        y += row
        doc.rule(y)
    doc.css.append(f"@keyframes up{{from{{opacity:0;transform:translateY(18px)}}}}.up{{animation:up 1.1s {REVEAL} both}}")
    doc.h = y + 1
    return doc


# Merged PRs to other people's repos are discovered through the GitHub API on
# every build, and the CI builds daily: merge a PR anywhere and the README picks
# it up the next morning. assets/oss.json keeps the last answer for offline builds.
USER = "zerotohero3"
EXCLUDE = ["digitalinnovationone"]  # owners whose PRs are course exercises, not contributions
HIDE = set()  # "owner/repo#123" to leave a single PR out
# Repos that turned pull requests off (now a read-only mirror, say): GitHub then
# drops every PR there from the API and from search, merged ones included. What
# landed is still on the default branch, as commits by USER titled "... (#123)".
NO_PRS = ["ChromeDevTools/chrome-devtools-mcp"]
QUERY = f"is:pr author:{USER} -user:{USER} " + " ".join(f"-user:{u}" for u in EXCLUDE)


def api(path):
    req = urllib.request.Request(f"https://api.github.com/{path}", headers={"Accept": "application/vnd.github+json"})
    if token := os.environ.get("GITHUB_TOKEN"):
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=10) as res:
        return json.load(res)


def code_spans(title):
    """Wraps identifiers (Error.cause, notifications/cancelled, f()) in backticks,
    unless the author already marked code in the title."""
    if "`" in title:
        return title
    return re.sub(r"(?<![\w`])([A-Za-z_$][\w$]*(?:[./][A-Za-z_$][\w$]*)+(?:\(\))?)(?![\w`])", r"`\1`", title)


def search(q):
    items, page = [], 1
    while True:
        res = api(f"search/issues?per_page=100&page={page}&q={urllib.parse.quote(q)}")
        items += res["items"]
        if len(items) >= res["total_count"] or not res["items"]:
            return items
        page += 1


@functools.cache
def repo_info(name):
    return api(f"repos/{name}")


def landed(repo, number):
    """Some projects (curl, for one) apply the patch to their default branch
    themselves and close the PR, so GitHub reports it unmerged. It counts when it
    was closed by a commit authored by USER that is on the default branch.
    Returns when it was closed, or None."""
    closes = [e for e in api(f"repos/{repo}/issues/{number}/events?per_page=100") if e["event"] == "closed" and e["commit_id"]]
    if not closes:
        return None
    sha = closes[-1]["commit_id"]
    if (api(f"repos/{repo}/commits/{sha}").get("author") or {}).get("login") != USER:
        return None
    branch = repo_info(repo)["default_branch"]
    if api(f"repos/{repo}/compare/{sha}...{branch}")["status"] not in ("ahead", "identical"):
        return None
    return closes[-1]["created_at"]


def mirrored(repo):
    """Merged PRs to a repo in NO_PRS, read back from the commits they left on its
    default branch. The commit date stands in for the merge date, now gone."""
    prs = []
    for c in api(f"repos/{repo}/commits?author={USER}&per_page=100"):
        m = re.fullmatch(r"(.+) \(#(\d+)\)", c["commit"]["message"].split("\n")[0])
        if not m or f"{repo}#{m[2]}" in HIDE:
            continue
        stats = api(f"repos/{repo}/commits/{c['sha']}")["stats"]
        prs.append(dict(
            repo=repo, number=int(m[2]), title=code_spans(m[1]),
            diff=[stats["additions"], stats["deletions"]], merged=c["commit"]["committer"]["date"],
            via="commit",
        ))
    return prs


@functools.cache
def discover():
    snapshot = OUT / "oss.json"
    try:
        prs = []
        for item in search(QUERY + " is:merged") + search(QUERY + " is:closed is:unmerged"):
            repo = item["repository_url"].split("/repos/")[1]
            if f"{repo}#{item['number']}" in HIDE:
                continue
            pr = api(f"repos/{repo}/pulls/{item['number']}")
            when = pr["merged_at"] or landed(repo, item["number"])
            if not when:
                continue  # closed without landing: declined or superseded
            prs.append(dict(
                repo=repo, number=item["number"], title=code_spans(item["title"]),
                diff=[pr["additions"], pr["deletions"]], merged=when,
                via="merge" if pr["merged_at"] else "commit",
            ))
        seen = {(c["repo"], c["number"]) for c in prs}  # in case a repo turns PRs back on
        prs += [c for repo in NO_PRS for c in mirrored(repo) if (repo, c["number"]) not in seen]
        data = dict(
            prs=sorted(prs, key=lambda c: c["merged"], reverse=True),
            stars={r: repo_info(r)["stargazers_count"] for r in sorted({c["repo"] for c in prs})},
            review=api(f"search/issues?per_page=1&q={urllib.parse.quote(QUERY + ' is:open')}")["total_count"],
        )
        snapshot.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        return data
    except (OSError, ValueError, KeyError) as e:
        if not snapshot.exists():
            raise SystemExit(f"GitHub API unreachable ({e}) and no {snapshot.name} to fall back on")
        print(f"offline ({e}): using {snapshot.name}")
        return json.loads(snapshot.read_text())


def star(cx, cy, r, cls="ink"):
    """GitHub's star, computed: no font here has one."""
    pts = " ".join(
        f"{cx + (r if i % 2 == 0 else r * 0.42) * math.cos(math.pi * (i / 5 - 0.5)):.2f},"
        f"{cy + (r if i % 2 == 0 else r * 0.42) * math.sin(math.pi * (i / 5 - 0.5)):.2f}"
        for i in range(10)
    )
    return f'<polygon class="{cls}" points="{pts}"/>'


TIERS = [(50_000, "50K+"), (10_000, "10K+"), (1_000, "1K+"), (0, "Under 1K")]


def short(n):
    return f"{n / 1e6:.2f}m" if n >= 1e6 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def floor_short(n):
    """A total as a floor: 58,815 reads 58K+, never more than is true."""
    if n >= 1e6:
        return f"{math.floor(n / 1e5) / 10:g}M+"
    if n >= 1e4:
        return f"{n // 1000}K+"
    if n >= 1e3:
        return f"{math.floor(n / 100) / 10:g}K+"
    return str(n)


def upstream():
    """Merged PRs grouped by repo, biggest repo first, each tagged with its tier."""
    data, repos = discover(), {}
    for c in data["prs"]:
        r = repos.setdefault(c["repo"], dict(name=c["repo"], stars=data["stars"][c["repo"]], prs=[]))
        r["prs"].append(c)
    out = sorted(repos.values(), key=lambda r: -r["stars"])
    for r in out:
        r["tier"] = next(name for floor, name in TIERS if r["stars"] >= floor)
        r["key"] = "oss-" + r["name"].lower().replace("/", "-")
        # PRs that landed as commits show as closed, not merged, in GitHub's search.
        state = "merged" if all(c.get("via") == "merge" for c in r["prs"]) else "closed"
        r["url"] = (
            f"https://github.com/{r['name']}/commits?author={USER}"  # no PR pages left to link
            if r["name"] in NO_PRS
            else f"https://github.com/{r['name']}/pull/{r['prs'][0]['number']}"
            if len(r["prs"]) == 1
            else f"https://github.com/{r['name']}/pulls?q=is%3Apr+is%3A{state}+author%3A{USER}"
        )
    return out


def rolled(doc, face, s, x, y, size, delay, cls="ink", track=0.0):
    """Text whose glyphs roll up into place one by one, like the hero's readout."""
    glyphs, adv = face.layout(s, track)
    k = size / face.upm
    band = doc.clip(f"roll{len(doc.body)}", x - 4, y - 0.8 * size, adv * k + 8, size)
    cells = "".join(
        f'<g class="ro" style="animation-delay:{delay + 0.06 * i:.2f}s">{doc.place(face, [(gid, gx)], x, y, size, cls)}</g>'
        for i, (gid, gx) in enumerate(glyphs)
    )
    doc.css.append(f"@keyframes ro{{from{{transform:translateY({size:.0f}px)}}}}.ro{{animation:ro .9s {REVEAL} both}}")
    return f'<g clip-path="url(#{band})">{cells}</g>'


# (03) — open source. A summary set as large as the hero, then one row per
# upstream repo, grouped into tiers by stars. render.py writes the README block.
def oss_summary(theme):
    repos, review = upstream(), discover()["review"]
    merged, total = sum(len(r["prs"]) for r in repos), sum(r["stars"] for r in repos)
    in_review = f", {review} open in review" if review else ""
    doc = Doc("oss", f"Open source: {merged} merged pull requests across {len(repos)} external projects, {short(total)} combined stars{in_review}.", theme)
    top = header(doc, "(03)", "Open source")
    size = 68
    b = top + 40 + 0.71 * size
    stats = [(floor_short(total), "Combined stars"), (f"{merged:02d}", "Merged PRs"), (f"{len(repos):02d}", "Projects")]
    if review:
        stats.append((f"{review:02d}", "Open in review"))  # only when something is in review
    # Edge to edge: the first sits on the left margin, the last on the right.
    # Three blocks put the middle one on the page's axis, like the hero's (00);
    # four share the space with equal gaps.
    blocks = [max(bold.width(v, size, -0.04), mono.width(n.upper(), LABEL["size"], LABEL["track"])) for v, n in stats]
    gap, cursor = (W - sum(blocks)) / (len(stats) - 1), 0
    for i, ((value, name), bw) in enumerate(zip(stats, blocks)):
        anchor = "start" if i == 0 else "end" if i == len(stats) - 1 else "middle"
        x = cursor + {"start": 0, "middle": bw / 2, "end": bw}[anchor]
        if len(stats) == 3 and i == 1:
            x = W / 2
        w = bold.width(value, size, -0.04)
        start = x - {"start": 0, "middle": w / 2, "end": w}[anchor]
        doc.add(rolled(doc, bold, value, start, b, size, 0.15 + 0.2 * i, track=-0.04), label(doc, name, x, b + 30, anchor=anchor))
        cursor += bw + gap
    doc.h = b + 52
    return doc


def oss_row(theme, r, first):
    names = ", ".join(f"#{c['number']} {c['title'].replace('`', '')}" for c in r["prs"])
    doc = Doc(r["key"], f"{r['name']} — {short(r['stars'])} stars — {names}", theme)
    y = 0
    if first:
        count = sum(1 for o in upstream() if o["tier"] == r["tier"])
        doc.add(label(doc, f"{r['tier']} stars", 0, 58, "ink"), label(doc, f"({count:02d})", W, 58, anchor="end"))
        y = 74
        doc.rule(y)

    owner, repo = r["name"].split("/")
    size = 30
    y += 56
    doc.add(
        doc.text(sans, owner + "/", 0, y, size, "mute", track=-0.02),
        doc.text(sans, repo, sans.width(owner + "/", size, -0.02), y, size, track=-0.02),
    )
    x = sans.width(r["name"], size, -0.02) + 12
    doc.add(doc.text(mono, "↗", x, y - 2, 18, "acc"))
    value, vs = short(r["stars"]).upper(), 24
    vw = bold.width(value, vs, -0.03)
    doc.add(star(W - vw - 14, y - 0.36 * vs, 6.5), doc.text(bold, value, W, y, vs, anchor="end", track=-0.03))

    # One line per PR: number, title (code spans in mono), diff.
    for c in r["prs"]:
        y += 36
        diff = f"+{c['diff'][0]} −{c['diff'][1]}"
        doc.add(label(doc, f"#{c['number']}", 0, y), label(doc, diff, W, y, anchor="end"))
        runs = [(mono if i % 2 else sans, run) for i, run in enumerate(c["title"].split("`")) if run]
        room = W - 90 - mono.width(diff, LABEL["size"], LABEL["track"]) - 40
        fs = 18
        while sum(f.width(t, fs * (0.9 if f is mono else 1)) for f, t in runs) > room:
            fs -= 0.5
        x = 90
        for face, run in runs:
            doc.add(doc.text(face, run, x, y + 1, fs * (0.9 if face is mono else 1)))
            x += face.width(run, fs * (0.9 if face is mono else 1))
    doc.h = y + 28
    doc.rule(doc.h - 1)
    return doc


def oss(theme):
    repos = upstream()
    docs = [oss_summary(theme)]
    docs += [oss_row(theme, r, i == 0 or r["tier"] != repos[i - 1]["tier"]) for i, r in enumerate(repos)]
    return docs


def colophon(theme, rev):
    doc = Doc("colophon", f"Colophon — rev {rev}", theme)
    y, lh, size = 34, 19, 11
    left = ["Set in Geist, Geist Mono & Instrument Serif", "Shaped by HarfBuzz, outlined to SVG paths", "0 web fonts · 0 JavaScript · 0 trackers"]
    right = [f"Rev {rev}", f"© 2026 {NAME}", "EOF"]
    for i, (l, r) in enumerate(zip(left, right)):
        doc.add(label(doc, l, 0, y + i * lh, size=size), label(doc, r, W, y + i * lh, anchor="end", size=size))
    doc.h = y + 2 * lh + 16
    return doc


RAW = "https://raw.githubusercontent.com/zerotohero3/zerotohero3/main/assets/"

# Mirrors GitHub's README box: same widths, colors and markdown block rules. The
# images load as <img>, exactly as on GitHub, so the animations run for real.
PREVIEW = """<!doctype html><meta charset="utf-8"><title>README preview</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
:root{--bg:#fff;--fg:#1f2328;--line:#d0d7de;--chip:#f6f8fa}
[data-theme=dark]{--bg:#0d1117;--fg:#e6edf3;--line:#30363d;--chip:#151b23}
body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,"Segoe UI",sans-serif}
nav{position:sticky;top:0;display:flex;gap:6px;justify-content:center;padding:12px;background:var(--bg);border-bottom:1px solid var(--line);z-index:1}
button{font:inherit;color:inherit;background:var(--chip);border:1px solid var(--line);border-radius:6px;padding:4px 12px;cursor:pointer}
button[aria-pressed=true]{border-color:var(--fg)}
.box{max-width:var(--w,830px);margin:24px auto;border:1px solid var(--line);border-radius:6px;padding:32px;font-size:16px}
.box p{margin:0 0 16px}.box img{max-width:100%;box-sizing:content-box}
</style>
<nav><button data-theme="dark">Dark</button><button data-theme="light">Light</button>
<button data-w="830px">Desktop</button><button data-w="343px">Mobile</button><button id="replay">Replay</button></nav>
<div class="box">{body}</div>
<script>
const imgs = [...document.querySelectorAll("picture")].map(p => {
  const img = p.querySelector("img"), src = p.querySelector("source");
  img.dataset.light = img.getAttribute("src"); img.dataset.dark = src.srcset; src.remove();
  return img;
});
const press = (attr, v) => document.querySelectorAll(`[data-${attr}]`).forEach(b => b.setAttribute("aria-pressed", b.dataset[attr] === v));
function theme(t) { document.documentElement.dataset.theme = t; imgs.forEach(i => i.src = i.dataset[t]); press("theme", t); }
function width(w) { document.documentElement.style.setProperty("--w", w); press("w", w); }
document.querySelectorAll("[data-theme]").forEach(b => b.onclick = () => theme(b.dataset.theme));
document.querySelectorAll("[data-w]").forEach(b => b.onclick = () => width(b.dataset.w));
document.getElementById("replay").onclick = () => imgs.forEach(i => i.src = i.src.split("?")[0] + "?" + Date.now());
theme(matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"); width("830px");
</script>
"""


def readme(titles):
    """Rewrites the open source block of README.md: one linked image per repo."""
    def pic(key):
        return (
            f'<picture>\n  <source media="(prefers-color-scheme: dark)" srcset="{RAW}{key}.dark.svg">\n'
            f'  <img src="{RAW}{key}.light.svg" width="100%" alt="{html.escape(titles[key])}">\n</picture>'
        )

    lines = [pic("oss")]
    lines += [f'<a href="{html.escape(r["url"])}">{pic(r["key"])}</a>' for r in upstream()]
    block = "<!-- oss: generated by render.py -->\n" + "\n".join(lines) + "\n<!-- /oss -->"
    path = ROOT / "README.md"
    text = path.read_text()
    path.write_text(re.sub(r"<!-- oss: generated by render.py -->.*?<!-- /oss -->", lambda _: block, text, flags=re.S))


def preview():
    md = re.sub(r"<!--.*?-->", "", (ROOT / "README.md").read_text(), flags=re.S)
    md = md.replace(RAW, OUT.as_uri() + "/")
    # cmark emits a block that opens with a lone tag line as raw HTML and wraps the rest in <p>.
    blocks = [b.strip() for b in re.split(r"\n\s*\n", md) if b.strip()]
    body = "\n".join(b if b.split("\n")[0] == "<picture>" else f"<p>{b}</p>" for b in blocks)
    page = CACHE / "preview.html"
    page.write_text(PREVIEW.replace("{body}", body))
    webbrowser.open(page.as_uri())
    print(f"preview → {page}")


def main():
    OUT.mkdir(exist_ok=True)
    files, titles = {}, {}
    for theme in THEMES:
        docs = [hero(theme), principle(theme), index(theme)] + oss(theme)
        for doc in docs:
            files[f"{doc.name}.{theme}.svg"] = doc.svg()
            titles[doc.name] = doc.title
    rev = hashlib.sha1("".join(files[k] for k in sorted(files)).encode()).hexdigest()[:7]
    for theme in THEMES:
        files[f"colophon.{theme}.svg"] = colophon(theme, rev).svg()
    for name, svg in files.items():
        (OUT / name).write_text(svg)
    for stale in OUT.glob("*.svg"):
        if stale.name not in files:
            stale.unlink()
    readme(titles)
    print(f"rev {rev} · {len(files)} files · {sum(map(len, files.values())) / 1024:.0f} KB")


if __name__ == "__main__":
    main()
    if "--preview" in sys.argv:
        preview()
