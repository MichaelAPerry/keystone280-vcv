#!/usr/bin/env python3
"""Generate Rack SVGs and C++ layout headers from layout/*.yaml.

Install the fonttools, brotli, pyclipper and pyyaml packages, then run
python3 tools/panel.py [slug ...] from the repository root.
"""
import math
import sys
from pathlib import Path

import pyclipper
import yaml
from fontTools.pens.basePen import BasePen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "tools" / "fonts" / "BricolageGrotesque.woff2"

PANEL_H = 128.5
HP_MM = 5.08
BG = "#efe9dc"
INK = "#161514"
ACCENT = "#b3262b"   # keystone mark
DIAL_R_KNOB = 6.1    # Davies1900h knob radius, mm (36 px at 75 dpi)


class GlyphContours(BasePen):
    """Flatten TrueType quadratics in font units before a nonzero winding union."""
    def __init__(self, glyphs):
        super().__init__(glyphs)
        self.contours = []

    def _moveTo(self, point):
        self.contours.append([point])

    def _lineTo(self, point):
        self.contours[-1].append(point)

    def _qCurveToOne(self, control, end):
        start = self._getCurrentPoint()
        # Maximum quadratic chord error is |start - 2*control + end| / (4*n*n).
        bend = math.hypot(*(a - 2*b + c for a, b, c in zip(start, control, end)))
        steps = max(1, math.ceil(math.sqrt(bend)))
        for i in range(1, steps + 1):
            t = i / steps
            self._lineTo(tuple(round((1-t)**2*a + 2*t*(1-t)*b + t*t*c)
                               for a, b, c in zip(start, control, end)))

    def outline(self):
        pen = RecordingPen()
        if self.contours:
            union = pyclipper.Pyclipper()
            union.AddPaths(self.contours, pyclipper.PT_SUBJECT, True)
            for loop in union.Execute(pyclipper.CT_UNION, pyclipper.PFT_NONZERO):
                pen.moveTo(loop[0])
                for point in loop[1:]:
                    pen.lineTo(point)
                pen.closePath()
        return pen


class Typesetter:
    def __init__(self, weight=700, width=75):
        font = TTFont(str(FONT))
        self.font = instancer.instantiateVariableFont(font, {"wght": weight, "wdth": width, "opsz": 12})
        self.cmap = self.font.getBestCmap()
        self.glyphs = self.font.getGlyphSet()
        self.outlines = {}
        self.hmtx = self.font["hmtx"]
        self.upm = self.font["head"].unitsPerEm
        self.cap = self.font["OS/2"].sCapHeight

    def width(self, text, size, tracking=0.0):
        s = size / self.upm
        return sum(self.hmtx[self.cmap[ord(c)]][0] * s for c in text) + tracking * size * (len(text) - 1)

    def path(self, text, x, y, size, anchor="middle", tracking=0.04, x_scale=1.0):
        """Path data for text whose cap height is centred on y."""
        missing = [c for c in text if ord(c) not in self.cmap]
        if missing:
            raise SystemExit(f"font lacks glyphs {missing!r} in {text!r}")
        s = size / self.upm
        w = self.width(text, size, tracking) * x_scale
        cx = {"middle": x - w / 2, "start": x, "end": x - w}[anchor]
        base = y + self.cap * s / 2
        pen = SVGPathPen(self.glyphs, ntos=lambda v: f"{v:.3f}".rstrip("0").rstrip("."))
        for c in text:
            g = self.cmap[ord(c)]
            if g not in self.outlines:
                contours = GlyphContours(self.glyphs)
                self.glyphs[g].draw(contours)
                self.outlines[g] = contours.outline()
            self.outlines[g].replay(TransformPen(pen, (s * x_scale, 0, 0, -s, cx, base)))
            cx += (self.hmtx[g][0] * s + tracking * size) * x_scale
        return pen.getCommands()


def wave_path(kind, x, y, w=3.6, h=2.0):
    """Small waveform symbol centred on (x, y)."""
    l, r, t, b = x - w / 2, x + w / 2, y - h / 2, y + h / 2
    if kind == "sine":
        pts = [(l + w * i / 24, y - h / 2 * math.sin(2 * math.pi * i / 24)) for i in range(25)]
        return "M" + " L".join(f"{px:.3f},{py:.3f}" for px, py in pts)
    if kind == "tri":
        return f"M{l:.3f},{b:.3f} L{x:.3f},{t:.3f} L{r:.3f},{b:.3f}"
    if kind == "saw":
        return f"M{l:.3f},{b:.3f} L{r:.3f},{t:.3f} L{r:.3f},{b:.3f}"
    if kind == "invsaw":
        return f"M{l:.3f},{b:.3f} L{l:.3f},{t:.3f} L{r:.3f},{b:.3f}"
    if kind == "rect":
        return f"M{l:.3f},{b:.3f} L{l:.3f},{t:.3f} L{x:.3f},{t:.3f} L{x:.3f},{b:.3f} L{r:.3f},{b:.3f}"
    if kind == "invrect":
        return f"M{l:.3f},{t:.3f} L{l:.3f},{b:.3f} L{x:.3f},{b:.3f} L{x:.3f},{t:.3f} L{r:.3f},{t:.3f}"
    raise SystemExit(f"unknown wave {kind}")


def bay_shape(left, top, right, bottom, radius, bleed_left, bleed_right, color):
    # A zero-radius side ends flush at the panel edge.
    a = 0 if bleed_left else radius
    b = 0 if bleed_right else radius
    path = (f"M{left+a},{top} H{right-b} Q{right},{top} {right},{top+b} "
            f"V{bottom-b} Q{right},{bottom} {right-b},{bottom} "
            f"H{left+a} Q{left},{bottom} {left},{bottom-a} "
            f"V{top+a} Q{left},{top} {left+a},{top} Z")
    return f'<path d="{path}" fill="{color}"/>'


def build(layout_path: Path, ts: Typesetter):
    L = yaml.safe_load(layout_path.read_text())
    slug, hp = L["slug"], L["hp"]
    W = hp * HP_MM
    text, inverted, strokes, fills = [], [], [], []

    label_tops = []

    def label(t, x, y, size, anchor="middle", invert=False, max_width=None):
        label_tops.append(y - size * ts.cap / ts.upm / 2)
        paths = inverted if invert else text
        t = str(t)
        width = ts.width(t, size, 0.04)
        scale = min(1, max_width / width) if max_width and width else 1
        paths.append(ts.path(t, x, y, size, anchor, x_scale=scale))

    mid = W / 2
    # Bounds are outside edges of the ink, including the stroke.
    bays = {}
    for kind in ("inputs", "outputs"):
        ports = L[kind]
        border = .48 if kind == "outputs" else 0
        first = min(j["x"] for j in ports)
        last = max(j["x"] for j in ports)
        clearance = 4.2 + .8 + border
        left = max(1, first - 5.88) if first - clearance >= 1 else 0
        right = min(W - 1, last + 5.88) if last + clearance <= W - 1 else W
        bays[kind] = [left, min(j["y"] for j in ports) - 8.5,
                      right, max(j["y"] for j in ports) + 5.88]
    ins, outs = bays["inputs"], bays["outputs"]
    if outs[0] - ins[2] < 1:
        input_nut = max(j["x"] for j in L["inputs"]) + 4.2
        output_nut = min(j["x"] for j in L["outputs"]) - 4.2
        gap = 1 if output_nut - input_nut >= 1 + 2 * .8 + .48 else 0
        split = (input_nut + output_nut - .48) / 2
        ins[2], outs[0] = split - gap / 2, split + gap / 2
    if slug == "Loyalsock":
        outs[1] = min(light["y"] for light in L["lights"] if light["id"] in
                      ("EOR_LIGHT", "EOC_LIGHT")) - 3.5

    for kind, (left, top, right, bottom) in bays.items():
        bleed_left, bleed_right = left == 0, right == W
        output = kind == "outputs"
        fills.append(bay_shape(left, top, right, bottom, 1.5, bleed_left, bleed_right,
                               ACCENT if output else "#e2daca"))
        if output:
            sw = .48
            fills.append(bay_shape(left if bleed_left else left + sw, top + sw,
                                   right if bleed_right else right - sw, bottom - sw,
                                   1.5 - sw, bleed_left, bleed_right, INK))
    label("KEYSTONE 280", mid + 1.4, 125.0, 2.0)
    for item in L.get("labels", []):
        t, x, y, size, *rest = item
        label(t, x, y, max(size, 1.8 * ts.upm / ts.cap), rest[0] if rest else "middle",
              invert=(slug == "Loyalsock" and outs[0] < x < outs[2] and outs[1] < y < outs[3]))
    # Keystone mark beside the brand line
    kx, ky = W / 2 - ts.width("KEYSTONE 280", 2.0, 0.04) / 2 - 1.0, 125.0
    fills.append(f'<path d="M{kx-1.3:.2f},{ky-1.0:.2f} L{kx+1.3:.2f},{ky-1.0:.2f} L{kx+0.8:.2f},{ky+1.0:.2f} '
                 f'L{kx-0.8:.2f},{ky+1.0:.2f} Z" fill="{ACCENT}"/>')

    header = [f"// Generated by tools/panel.py from layout/{layout_path.name}. Do not edit.",
              "#pragma once", "", f"namespace layout_{slug} {{"]

    if "display" in L:
        x, y, w, h = L["display"]
        fills.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="1" fill="#111113" '
                     f'stroke="{ACCENT}" stroke-width="0.3"/>')
        for key, value in zip(("X", "Y", "W", "H"), (x, y, w, h)):
            header.append(f"constexpr float DISPLAY_{key} = {float(value)}f;")

    for p in L.get("params", []):
        pid, x, y = p["id"], p["x"], p["y"]
        header.append(f"constexpr float {pid}_X = {float(x)}f, {pid}_Y = {float(y)}f;")
        if "label" in p:
            offset = {"knob": 10.1, "snap": 13.4, "button": 6.2, "toggle": 6.5, "rocker": 6.5}
            label(p["label"], x, y + p.get("label_dy", -offset[p["widget"]]), 1.8 * ts.upm / ts.cap)
        if p["widget"] in ("knob", "snap"):
            d = p["dial"]
            labels = d["labels"]
            angles = d.get("angles")          # optional explicit angle per label (uneven dials)
            a0, a1 = (angles[0], angles[-1]) if angles else (d["start"], d["end"])
            n = len(labels)
            kr = d.get("knob_r", DIAL_R_KNOB)   # smaller knobs: set knob_r (mm) in the dial
            r_tick0, r_tick1 = kr + 0.6, kr + 1.3
            r_lab = d.get("r", kr + 3.3)
            for i, lab in enumerate(labels):
                a = math.radians(angles[i] if angles else a0 + (a1 - a0) * i / (n - 1))
                sx, sy = math.sin(a), -math.cos(a)
                strokes.append(f'<line x1="{x + sx * r_tick0:.3f}" y1="{y + sy * r_tick0:.3f}" '
                               f'x2="{x + sx * r_tick1:.3f}" y2="{y + sy * r_tick1:.3f}" '
                               f'stroke="{INK}" stroke-width="0.3"/>')
                lx, ly = x + sx * r_lab, y + sy * r_lab
                if lab.startswith("wave:"):
                    strokes.append(f'<path d="{wave_path(lab[5:], lx, ly, 2.6, 1.6)}" fill="none" '
                                   f'stroke="{INK}" stroke-width="0.3" stroke-linejoin="round"/>')
                elif lab:                # an empty label leaves just the tick
                    label(lab, lx, ly, 2.02)
            header.append(f"constexpr float {pid}_MIN_DEG = {float(a0)}f, {pid}_MAX_DEG = {float(a1)}f;")
        elif p["widget"] == "toggle":
            label(p["up"], x + 3.6, y - 2.4, 2.2, "start", max_width=W - x - 4.1)
            label(p["down"], x + 3.6, y + 2.4, 2.2, "start", max_width=W - x - 4.1)
        elif p["widget"] == "rocker":    # horizontal rocker: left/right captions at (+-dx, dy)
            dx, dy = p.get("dx", 12.5), p.get("dy", 0.0)
            label(p["left"], x - dx, y + dy, 2.2)
            label(p["right"], x + dx, y + dy, 2.2)

    for lt in L.get("lights", []):       # LEDs: position only, VCV draws the light
        header.append(f"constexpr float {lt['id']}_X = {float(lt['x'])}f, {lt['id']}_Y = {float(lt['y'])}f;")

    for kind in ("inputs", "outputs"):
        for j in L.get(kind, []):
            jid, x, y = j["id"], j["x"], j["y"]
            header.append(f"constexpr float {jid}_X = {float(x)}f, {jid}_Y = {float(y)}f;")
            left, _, right, _ = bays[kind]
            neighbors = [abs(x - other["x"]) for other in L[kind]
                         if other["y"] == y and other["x"] != x]
            width = min(2 * (x - left), 2 * (right - x), *neighbors) - 0.65
            label(j["label"], x, y - 6, 1.5 * ts.upm / ts.cap,
                  invert=(kind == "outputs"), max_width=width)
    header += ["}", ""]

    # Compress the header only as far as the highest control legend requires.
    scale = min(1, (min(label_tops) - 1.25) / 16.12)
    title_size = 4.1 * scale
    half = ts.width(L["title"], title_size, .04) / 2 + 2.8
    fills.append(f'<path transform="scale(1 {scale})" d="M{mid-half},3.4 h{2*half} l-.5,1.4 h1.2 l-1.8,5.1 '
                 f'H{mid-half+1.1} l-1.8,-5.1 h1.2 Z" fill="{ACCENT}" stroke="{INK}" stroke-width=".35"/>')
    label(L["title"], mid, 6.8 * scale, title_size, invert=True)
    label(L["subtitle"], mid, 12.4 * scale, 2.4 * scale)
    for y, color, height in [(15.04, ACCENT, .52), (15.88, INK, .24)]:
        fills.append(f'<rect x="3" y="{y*scale}" width="{W-6}" height="{height*scale}" fill="{color}"/>')

    svg = [f'<?xml version="1.0" encoding="UTF-8"?>',
           f'<!-- Generated by tools/panel.py from layout/{layout_path.name}. Do not edit. -->',
           f'<svg xmlns="http://www.w3.org/2000/svg" width="{W:.2f}mm" height="{PANEL_H}mm" '
           f'viewBox="0 0 {W:.2f} {PANEL_H}">',
           f'<rect width="{W:.2f}" height="{PANEL_H}" fill="{BG}"/>',
           *fills, *strokes,
           *(f'<path d="{d}" fill="{INK}"/>' for d in text),
           *(f'<path d="{d}" fill="{BG}"/>' for d in inverted),
           "</svg>", ""]
    (ROOT / "res" / f"{slug}.svg").write_text("\n".join(svg))
    out = ROOT / "src" / "layout" / f"{slug}.hpp"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(header))
    print(f"{slug}: res/{slug}.svg, src/layout/{slug}.hpp")


def main():
    ts = Typesetter()
    wanted = set(sys.argv[1:])
    for f in sorted((ROOT / "layout").glob("*.yaml")):
        if not wanted or f.stem in wanted:
            build(f, ts)


if __name__ == "__main__":
    main()
