"""Safe, tiny text formatter for staff-written pages (Software Terms, 2026-11-29).

Everything is HTML-escaped first, so whatever is typed can never become a
script (Data Security Checklist A4). Supported, one per line:
    # Heading   ## Sub heading   ### Small heading
    - bullet  /  * bullet        1. numbered item
    **bold**   *italic*   [link text](https://… or mailto:…)
    blank line = new paragraph;  --- = divider line
"""
import html
import re

_LINK = re.compile(r"\[([^\]]+)\]\(((?:https?://|mailto:)[^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITAL = re.compile(r"(?<![\*\w])\*(?!\s)(.+?)(?<!\s)\*(?![\*\w])")


def _inline(text: str) -> str:
    t = html.escape(text, quote=True)
    t = _LINK.sub(lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>', t)
    t = _BOLD.sub(r"<strong>\1</strong>", t)
    t = _ITAL.sub(r"<em>\1</em>", t)
    return t


def render(src: str) -> str:
    out, para, lst = [], [], None

    def flush_para():
        if para:
            out.append("<p>" + "<br>".join(_inline(p) for p in para) + "</p>")
            para.clear()

    def close_list():
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = None

    for raw in (src or "").replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        s = line.strip()
        if not s:
            flush_para(); close_list(); continue
        if s == "---":
            flush_para(); close_list(); out.append("<hr>"); continue
        m = re.match(r"^(#{1,3})\s+(.*)$", s)
        if m:
            flush_para(); close_list()
            lvl = len(m.group(1)) + 2           # # -> h3, ## -> h4, ### -> h5
            out.append(f"<h{lvl}>{_inline(m.group(2))}</h{lvl}>"); continue
        m = re.match(r"^[-*]\s+(.*)$", s)
        n = re.match(r"^\d+[.)]\s+(.*)$", s)
        if m or n:
            flush_para()
            kind = "ul" if m else "ol"
            if lst != kind:
                close_list(); out.append(f"<{kind}>"); lst = kind
            out.append(f"<li>{_inline((m or n).group(1))}</li>"); continue
        close_list()
        para.append(s)
    flush_para(); close_list()
    return "\n".join(out)
