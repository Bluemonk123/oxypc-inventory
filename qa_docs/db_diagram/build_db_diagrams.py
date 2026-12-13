"""Rebuild the Database Diagram pictures (Product Management › UX Journeys ›
Database Diagram) from the app's own models (2026-12-13).

    OXYPC_DATABASE_URL=postgresql+asyncpg://u@h/db PYTHONPATH=. python qa_docs/db_diagram/build_db_diagrams.py

(The models need a database address to import; nothing connects to it.)
Writes static/qa/journeys/<module>.svg (one per module) and combined.svg.
Which module a table belongs to: table_modules.json beside this file — a new
table must be added there (the script stops and names any table that is
missing, so a diagram never silently drops one).

Same look as the first hand-made set: module boxes in the module colour,
one card per table with its PK, FK and UK columns ("+ N more fields" for the
rest), and a line from each parent's key to each child's FK, coloured by the
parent table's module and marked 1 → ∞.
"""
from __future__ import annotations

import json
import math
import os
import sys
from html import escape

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(ROOT, "static", "qa", "journeys")
sys.path.insert(0, ROOT)

# key, name, colour, fill, svg file (same order and colours as services/qa_journeys.py)
MODULES = [
    ("inv", "Inventory & Lots", "#2F6DB5", "#EAF2FB", "inventory.svg"),
    ("q", "Quality & Repair", "#C9771E", "#FDF1E4", "quality.svg"),
    ("p", "Spare Parts", "#3E8E41", "#EEF7EC", "parts.svg"),
    ("pr", "Products & Pricing", "#7B4FB0", "#F4EEFB", "product.svg"),
    ("crm", "CRM", "#1F7A93", "#E8F4F8", "crm.svg"),
    ("s", "Sales & Dealers", "#B24A6D", "#FBEFF3", "sales.svg"),
    ("tp", "Trade Partners", "#A7801A", "#FFF8E1", "partner.svg"),
    ("c", "Care & Tickets", "#2E7D6B", "#EDF5F3", "care.svg"),
    ("u", "Users & Access", "#55566A", "#F1F1F4", "people.svg"),
    ("sy", "System & Settings", "#7A6A45", "#F6F3EC", "system.svg"),
]
MOD = {m[0]: m for m in MODULES}
# combined picture: modules row by row (as in the first set)
COMBINED_ROWS = [["pr", "crm", "s", "tp"], ["q", "inv", "c", "p"], ["sy", "u"]]

BOX_W, HEAD, ROW, PAD_B = 300, 28, 19, 8
COL_PITCH, GAP_Y = 500, 48
M_PAD_X, M_PAD_TOP, M_PAD_B = 64, 96, 64
LEGEND = ("PK = primary key · FK = foreign key · UK = column other tables link to · "
          "lines read 1 parent → ∞ child rows, coloured by the parent table's module")


def load_tables():
    import main  # noqa: F401  — imports every model
    from database import Base
    tables = Base.metadata.tables
    mods = json.load(open(os.path.join(HERE, "table_modules.json")))
    missing = sorted(n for n in tables if n not in mods)
    if missing:
        sys.exit("Add these tables to table_modules.json first: " + ", ".join(missing))
    referenced = {}   # table -> set of columns other tables point at
    info = {}
    for name, t in tables.items():
        fks = []
        for c in t.columns:
            for fk in c.foreign_keys:
                fks.append((c.name, fk.column.table.name, fk.column.name))
                referenced.setdefault(fk.column.table.name, set()).add(fk.column.name)
        info[name] = {"cols": [c.name for c in t.columns],
                      "pk": [c.name for c in t.columns if c.primary_key], "fks": fks}
    for name, d in info.items():
        rows = [("PK", c, "") for c in d["pk"]]
        rows += [("FK", c, p) for c, p, _pc in d["fks"] if c not in d["pk"]]
        rows += [("UK", c, "") for c in sorted(referenced.get(name, ())) if c not in d["pk"]
                 and c not in {r[1] for r in rows}]
        d["rows"] = rows
        d["more"] = max(0, len(d["cols"]) - len(rows))
        d["h"] = HEAD + ROW * (len(rows) + (1 if d["more"] else 0)) + PAD_B + 4
        d["module"] = mods[name]
    return info


def box_height(d):
    return d["h"]


def layout_module(names, info):
    """Parents left of children: one or more columns per FK depth inside the
    module, a deep level split over extra columns when it is too tall."""
    inside = set(names)
    depth = {}

    def dep(n, seen=()):
        if n in depth:
            return depth[n]
        ps = [p for _c, p, _pc in info[n]["fks"] if p in inside and p != n and p not in seen]
        depth[n] = 0 if not ps else 1 + max(dep(p, seen + (n,)) for p in ps)
        return depth[n]

    for n in names:
        dep(n)
    ncols = max(1, min(5, round(math.sqrt(len(names) / 1.6))))
    if len(names) >= 3:
        ncols = max(ncols, 2)
    order = sorted(names, key=lambda n: (depth[n], n))
    total = sum(box_height(info[n]) + GAP_Y for n in order)
    target = max(total / ncols, max(box_height(info[n]) + GAP_Y for n in order))
    cols = []
    for lv in sorted(set(depth.values())):
        level = [n for n in order if depth[n] == lv]
        lh = sum(box_height(info[n]) + GAP_Y for n in level)
        parts = max(1, math.ceil(lh / (target * 1.1)))
        per = lh / parts
        cur, h = [], 0
        for n in level:
            bh = box_height(info[n]) + GAP_Y
            if cur and h + bh > per * 1.05 and parts > 1:
                cols.append(cur)
                parts -= 1
                cur, h = [], 0
            cur.append(n)
            h += bh
        cols.append(cur)
    pos = {}
    for ci, col in enumerate(cols):
        y = 0
        for n in col:
            pos[n] = (ci * COL_PITCH, y)
            y += box_height(info[n]) + GAP_Y
    w = (len(cols) - 1) * COL_PITCH + BOX_W
    h = max(sum(box_height(info[n]) + GAP_Y for n in col) for col in cols) - GAP_Y
    return pos, w, h


def card(x, y, name, d, colour):
    out = [f'<rect x="{x}" y="{y}" width="{BOX_W}" height="{d["h"]}" rx="4" fill="#ffffff" stroke="#9AA5B1"/>',
           f'<rect x="{x}" y="{y}" width="{BOX_W}" height="{HEAD}" rx="4" fill="{colour}"/>',
           f'<text x="{x + 8}" y="{y + 19}" font-size="14" font-weight="bold" fill="#fff">{escape(name)}</text>']
    ty = y + 42
    for kind, col, parent in d["rows"]:
        fill = {"PK": "#8a5a00", "FK": "#1F5FA8", "UK": "#2E7D6B"}[kind]
        extra = f'<tspan fill="#7A8696" font-size="10" dx="4">→ {escape(parent)}</tspan>' if parent else ""
        out.append(f'<text x="{x + 8}" y="{ty}" font-size="11"><tspan fill="{fill}" font-weight="bold">{kind}</tspan>'
                   f'<tspan fill="#17202b" dx="6">{escape(col)}</tspan>{extra}</text>')
        ty += ROW
    if d["more"]:
        out.append(f'<text x="{x + 8}" y="{ty}" font-size="11" fill="#7A8696">+ {d["more"]} more field{"s" if d["more"] != 1 else ""}</text>')
    return out


def row_y(col, d, y):
    for i, (_k, c, _p) in enumerate(d["rows"]):
        if c == col:
            return y + 38 + i * ROW
    return y + 14


def edges(abs_pos, info, only=None):
    out = []
    for child, d in info.items():
        if child not in abs_pos:
            continue
        for col, parent, pcol in d["fks"]:
            if parent not in abs_pos or parent == child:
                continue
            if only and (info[parent]["module"] != only or d["module"] != only):
                continue
            px, py = abs_pos[parent]
            cx, cy = abs_pos[child]
            y1 = row_y(pcol, info[parent], py)
            y2 = row_y(col, d, cy)
            if px + BOX_W <= cx:
                x1, x2, k = px + BOX_W, cx, 1
            elif cx + BOX_W <= px:
                x1, x2, k = px, cx + BOX_W, -1
            else:   # same column: loop out on the right
                x1, x2, k = px + BOX_W, cx + BOX_W, 0
            colour = MOD[info[parent]["module"]][2]
            if k == 0:
                bend = x1 + 60
                out.append(f'<path d="M{x1},{y1} C{bend},{y1} {bend},{y2} {x2},{y2}" fill="none" stroke="{colour}" stroke-opacity="0.7" stroke-width="1.6"/>')
                lx1, lx2 = x1 + 8, x2 + 8
            else:
                dx = abs(x2 - x1) * 0.4
                out.append(f'<path d="M{x1},{y1} C{x1 + k * dx},{y1} {x2 - k * dx},{y2} {x2},{y2}" fill="none" stroke="{colour}" stroke-opacity="0.7" stroke-width="1.6"/>')
                lx1, lx2 = (x1 + 8, x2 - 18) if k == 1 else (x1 - 16, x2 + 8)
            out.append(f'<text x="{lx1}" y="{y1 - 3}" font-size="11" fill="{colour}">1</text>'
                       f'<text x="{lx2}" y="{y2 - 3}" font-size="13" fill="{colour}">∞</text>')
    return out


def module_block(key, ox, oy, pos, w, h, names):
    _k, title, colour, fill, _f = MOD[key]
    bw, bh = w + 2 * M_PAD_X, h + M_PAD_TOP + M_PAD_B
    out = [f'<rect x="{ox}" y="{oy}" width="{bw}" height="{bh}" rx="18" fill="{fill}" stroke="{colour}" stroke-width="3"/>',
           f'<text x="{ox + M_PAD_X}" y="{oy + 56}" font-size="34" font-weight="bold" fill="{colour}">{escape(title)} '
           f'<tspan font-size="18" font-weight="normal" fill="#5b6878">{len(names)} tables</tspan></text>']
    abs_pos = {n: (ox + M_PAD_X + x, oy + M_PAD_TOP + y) for n, (x, y) in pos.items()}
    return out, abs_pos, bw, bh


def svg(w, h, title, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" font-family="Helvetica,Arial,sans-serif">\n'
            f'<rect width="100%" height="100%" fill="#ffffff"/>\n'
            f'<text x="100" y="80" font-size="52" font-weight="bold" fill="#0e3a7a">{escape(title)}</text>\n'
            f'<text x="100" y="120" font-size="22" fill="#5b6878">{LEGEND}</text>\n' + "\n".join(body) + "\n</svg>\n")


def main_():
    info = load_tables()
    by_mod = {k: sorted(n for n, d in info.items() if d["module"] == k) for k in MOD}
    lay = {k: layout_module(by_mod[k], info) for k in MOD if by_mod[k]}
    os.makedirs(OUT, exist_ok=True)
    for key, (pos, w, h) in lay.items():
        blk, abs_pos, bw, bh = module_block(key, 140, 240, pos, w, h, by_mod[key])
        cards = [c for n in by_mod[key] for c in card(*abs_pos[n], n, info[n], MOD[key][2])]
        body = blk + edges(abs_pos, info, only=key) + cards
        open(os.path.join(OUT, MOD[key][4]), "w", encoding="utf-8").write(
            svg(140 + bw + 100, 240 + bh + 80, f"Database Map — {MOD[key][1]}", body))
    blocks, all_pos, y, maxw = [], {}, 240, 0
    for row in COMBINED_ROWS:
        x, rh = 140, 0
        for key in row:
            pos, w, h = lay[key]
            blk, abs_pos, bw, bh = module_block(key, x, y, pos, w, h, by_mod[key])
            blocks += blk
            all_pos.update(abs_pos)
            x += bw + 380
            rh = max(rh, bh)
        maxw = max(maxw, x - 380)
        y += rh + 380
    cards = [c for n in all_pos for c in card(*all_pos[n], n, info[n], MOD[info[n]["module"]][2])]
    body = blocks + edges(all_pos, info) + cards
    open(os.path.join(OUT, "combined.svg"), "w", encoding="utf-8").write(
        svg(maxw + 100, y - 380 + 80, f"Database Map — all {len(info)} tables", body))
    print(f"{len(info)} tables, {len(lay)} module diagrams + combined.svg written to {OUT}")


if __name__ == "__main__":
    main_()
