#!/usr/bin/env python3
"""
brand_icons.py - generates the four brand icons as SVG (and optionally PNG).

Icons
  tick_stack   : 3-disk data stack (navy -> blue, bottom to top) with a pixel tick (forest -> green)
  laptop_swap  : laptop with a chip and swap arrows on screen
  chip_swap    : chip with swap arrows (no laptop)
  tick_refresh : refresh arrows with a green tick in the centre

Usage
  python3 brand_icons.py                       # writes all icons + variants to ./icons
  python3 brand_icons.py --out build --png     # also rasterise to 1024px PNG (needs rsvg-convert or cairosvg)
  python3 brand_icons.py --only chip_swap tick_refresh

From code
  from brand_icons import ICONS, svg
  html = svg(*ICONS["chip_swap"](bg="#0F1430", tile=True))

Each icon function accepts:
  bg    : background colour (None = transparent)
  tile  : True draws a rounded-square tile behind the icon
  mono  : single colour for the whole icon (e.g. "#FFFFFF"), overrides gradients
  blue / green : (dark, light) gradient pairs
and returns (defs, body) for use with svg(defs, body).
"""
import math, os, sys, argparse, subprocess, shutil

# ---------------------------------------------------------------- palette
BLUE        = ("#1B2A6B", "#1FA6E0")   # navy -> blue
GREEN       = ("#1B5E20", "#43D17A")   # forest -> green
BLUE_DARKBG = ("#2A85C8", "#5FC8F0")   # lifted for dark backgrounds
GREEN_DARKBG= ("#2E7D32", "#6EE7A0")
NAVY_BG     = "#0F1430"
VIEW        = "-110 -110 220 220"

_uid = [0]
def _id():
    _uid[0] += 1
    return f"i{_uid[0]}"

def _bgrect(bg, tile, radius=44):
    if not bg:
        return ""
    r = f' rx="{radius}"' if tile else ""
    return f'<rect x="-110" y="-110" width="220" height="220"{r} fill="{bg}"/>'

def _grad(uid, pair, x1, y1, x2, y2):
    return (f'<linearGradient id="{uid}" gradientUnits="userSpaceOnUse" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">'
            f'<stop offset="0" stop-color="{pair[0]}"/><stop offset="1" stop-color="{pair[1]}"/></linearGradient>')

def _arrows(R, sw, color, head_len=24, head_w=20):
    """Two refresh arcs with arrowheads, centred on the origin."""
    def arc(a0, a1):
        p = lambda a: (R * math.cos(math.radians(a)), R * math.sin(math.radians(a)))
        x0, y0 = p(a0); x1, y1 = p(a1)
        return (f'<path d="M{x0:.1f} {y0:.1f} A{R} {R} 0 0 1 {x1:.1f} {y1:.1f}" fill="none" '
                f'stroke="{color}" stroke-width="{sw}" stroke-linecap="round"/>')
    def head(a):
        x, y = R * math.cos(math.radians(a)), R * math.sin(math.radians(a))
        return (f'<g transform="translate({x:.1f},{y:.1f}) rotate({a + 90})">'
                f'<path d="M-8 -{head_w} L{head_len} 0 L-8 {head_w} Z" fill="{color}"/></g>')
    return arc(205, 318) + head(322) + arc(25, 138) + head(142)

def svg(defs, body, size=1024):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{VIEW}" width="{size}" height="{size}">'
            f'<defs>{defs}</defs>{body}</svg>')

# ---------------------------------------------------------------- 1. tick stack
def tick_stack(bg=None, tile=False, mono=None, disks=None, green=GREEN, scale=0.80):
    """3-disk data stack with a 3-block-thick pixel tick above it (square footprint)."""
    uid = _id()
    disks = disks or (BLUE_DARKBG if bg and bg != "#FFFFFF" else None) or ("#1B2A6B", "#1766A8", "#1FA6E0")
    if len(disks) == 2:   # expand a (dark, light) pair to three bands
        disks = (disks[0], "#1766A8", disks[1])
    defs = _grad(uid + "p", green, 0, 1, 1, 0).replace('gradientUnits="userSpaceOnUse" ', "")
    W, H, RY, GAP = 150, 16, 14, 6
    sep = bg or "#fff"
    parts = []
    top_cols = list(reversed(disks))
    for k in range(3):
        y = k * (H + GAP); c = mono or top_cols[k]
        parts.append(f'<path d="M-{W/2} {y} a{W/2} {RY} 0 0 0 {W} 0 v{H} a{W/2} {RY} 0 0 1 -{W} 0 z" fill="{c}"/>')
        if k == 0:
            parts.append(f'<ellipse cx="0" cy="{y}" rx="{W/2}" ry="{RY}" fill="{c}"/>')
            if not mono:
                parts.append(f'<ellipse cx="0" cy="{y}" rx="{W/2}" ry="{RY}" fill="#fff" opacity=".2"/>')
        if not mono:
            parts.append(f'<path d="M-{W/2} {y} a{W/2} {RY} 0 0 0 {W} 0" fill="none" stroke="#000" stroke-opacity=".18" stroke-width="3"/>')
        parts.append(f'<circle cx="{W/2-17}" cy="{y+H/2+RY-1.5}" r="3" fill="{sep}"/>')
    T = ["........XXX", ".......XXX.", "......XXX..", "XXX..XXX...", ".XXXXXX....", "..XXXX.....", "...XX......"]
    s, g = 11, 3
    cols, rows = len(T[0]), len(T)
    gw, gh = cols * (s + g) - g, rows * (s + g) - g
    x0, y0 = -gw / 2 + 2, -RY - 10 - gh
    px = []
    for r, row in enumerate(T):
        for c, ch in enumerate(row):
            if ch == "X":
                op = 1 if mono else 0.72 + 0.28 * (c / (cols - 1))
                px.append(f'<rect x="{x0+c*(s+g):.1f}" y="{y0+r*(s+g):.1f}" width="{s}" height="{s}" rx="2.6" '
                          f'fill="{mono or f"url(#{uid}p)"}" opacity="{op:.2f}"/>')
    stack_h = 2 * (H + GAP) + H + RY
    ty = -(y0 + stack_h) / 2
    body = f'{_bgrect(bg, tile)}<g transform="scale({scale}) translate(0,{ty:.1f})">{"".join(parts)}{"".join(px)}</g>'
    return defs, body

# ---------------------------------------------------------------- 2. laptop with chip + swap arrows
def laptop_swap(bg=None, tile=False, mono=None, blue=None, green=None):
    uid = _id()
    dark = bool(bg) and bg != "#FFFFFF"
    blue = blue or (BLUE_DARKBG if dark else BLUE)
    green = green or (GREEN_DARKBG if dark else GREEN)
    defs = _grad(uid + "b", blue, -80, 80, 80, -80) + _grad(uid + "g", green, -30, 30, 30, -30)
    bc = mono or f"url(#{uid}b)"; gc = mono or f"url(#{uid}g)"; screen = bg or "#fff"
    lap = (f'<rect x="-72" y="-78" width="144" height="100" rx="10" fill="{bc}"/>'
           f'<rect x="-62" y="-68" width="124" height="80" rx="4" fill="{screen}"/>'
           f'<path d="M-96 34 h192 a6 6 0 0 1 6 6 v4 a10 10 0 0 1 -10 10 h-184 a10 10 0 0 1 -10 -10 v-4 a6 6 0 0 1 6 -6 z" fill="{bc}"/>'
           f'<rect x="-22" y="34" width="44" height="6" rx="3" fill="{screen}" opacity=".55"/>')
    arrows = f'<g transform="translate(0,-28)">{_arrows(27, 6, gc, head_len=11, head_w=9)}</g>'
    chip = (f'<rect x="-12" y="-40" width="24" height="24" rx="3" fill="{bc}"/>'
            f'<rect x="-6" y="-34" width="12" height="12" rx="1.5" fill="{screen}" opacity=".85"/>'
            f'<g stroke="{bc}" stroke-width="2.4" stroke-linecap="round"><path d="M-6 -44 v-4 M0 -44 v-4 M6 -44 v-4 '
            f'M-6 -12 v4 M0 -12 v4 M6 -12 v4 M-16 -34 h-4 M-16 -28 h-4 M-16 -22 h-4 M16 -34 h4 M16 -28 h4 M16 -22 h4"/></g>')
    body = f'{_bgrect(bg, tile)}<g transform="translate(0,12) scale(0.95)">{lap}{arrows}{chip}</g>'
    return defs, body

# ---------------------------------------------------------------- 3. chip + swap arrows
def chip_swap(bg=None, tile=False, mono=None, blue=None, green=None):
    uid = _id()
    dark = bool(bg) and bg != "#FFFFFF"
    blue = blue or (BLUE_DARKBG if dark else BLUE)
    green = green or (GREEN_DARKBG if dark else GREEN)
    defs = _grad(uid + "b", blue, -40, 40, 40, -40) + _grad(uid + "g", green, -80, 80, 80, -80)
    bc = mono or f"url(#{uid}b)"; gc = mono or f"url(#{uid}g)"; hole = bg or "#fff"
    chip = (f'<rect x="-34" y="-34" width="68" height="68" rx="8" fill="{bc}"/>'
            f'<rect x="-17" y="-17" width="34" height="34" rx="4" fill="{hole}" opacity=".9"/>'
            f'<g stroke="{bc}" stroke-width="6" stroke-linecap="round"><path d="M-18 -42 v-10 M0 -42 v-10 M18 -42 v-10 '
            f'M-18 42 v10 M0 42 v10 M18 42 v10 M-42 -18 h-10 M-42 0 h-10 M-42 18 h-10 M42 -18 h10 M42 0 h10 M42 18 h10"/></g>')
    body = f'{_bgrect(bg, tile)}<g transform="scale(0.92)">{_arrows(78, 13, gc)}{chip}</g>'
    return defs, body

# ---------------------------------------------------------------- 4. refresh arrows + tick
def tick_refresh(bg=None, tile=False, mono=None, blue=None, green=None, arrows_green=False):
    uid = _id()
    dark = bool(bg) and bg != "#FFFFFF"
    blue = blue or (BLUE_DARKBG if dark else BLUE)
    green = green or (GREEN_DARKBG if dark else GREEN)
    defs = _grad(uid + "b", blue, -80, 80, 80, -80) + _grad(uid + "g", green, -40, 40, 40, -40)
    ac = mono or (f"url(#{uid}g)" if arrows_green else f"url(#{uid}b)")
    tc = mono or (f"url(#{uid}b)" if arrows_green else f"url(#{uid}g)")
    tick = (f'<path d="M-34 2 L-10 26 L36 -24" fill="none" stroke="{tc}" stroke-width="18" '
            f'stroke-linecap="round" stroke-linejoin="round"/>')
    body = f'{_bgrect(bg, tile)}<g transform="scale(0.92)">{_arrows(78, 13, ac)}{tick}</g>'
    return defs, body

ICONS = {
    "tick_stack": tick_stack,
    "laptop_swap": laptop_swap,
    "chip_swap": chip_swap,
    "tick_refresh": tick_refresh,
}

# the standard variant set exported for every icon
VARIANTS = {
    "color":        dict(),
    "on_navy":      dict(bg=NAVY_BG),
    "mono_navy":    dict(mono="#1B2A6B"),
    "mono_white":   dict(mono="#FFFFFF", bg=NAVY_BG),
    "tile_white":   dict(bg="#FFFFFF", tile=True),
    "tile_navy":    dict(bg=NAVY_BG, tile=True),
}

# ---------------------------------------------------------------- export
def to_png(svg_path, png_path, size=1024):
    """Rasterise with rsvg-convert if present, else cairosvg; returns True on success."""
    if shutil.which("rsvg-convert"):
        subprocess.run(["rsvg-convert", "-w", str(size), "-h", str(size), svg_path, "-o", png_path], check=True)
        return True
    try:
        import cairosvg
        cairosvg.svg2png(url=svg_path, write_to=png_path, output_width=size, output_height=size)
        return True
    except ImportError:
        return False

def main():
    ap = argparse.ArgumentParser(description="Export brand icons")
    ap.add_argument("--out", default="icons")
    ap.add_argument("--png", action="store_true", help="also write PNG files")
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--only", nargs="*", choices=list(ICONS), help="subset of icons")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    names = a.only or list(ICONS)
    for name in names:
        for vname, kw in VARIANTS.items():
            defs, body = ICONS[name](**kw)
            p = os.path.join(a.out, f"{name}_{vname}.svg")
            with open(p, "w") as f:
                f.write(svg(defs, body, a.size))
            if a.png and not to_png(p, p[:-4] + ".png", a.size):
                print("PNG export needs rsvg-convert or `pip install cairosvg`", file=sys.stderr)
                a.png = False
    print(f"wrote {len(names) * len(VARIANTS)} icons to {a.out}/")

if __name__ == "__main__":
    main()
