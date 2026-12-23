"""OxyPC Assistant — learning layer (2026-12-11, Pankaj).

Sits around services/assistant.py's ask(); nothing here changes data.

1. Platform vocabulary: the words people actually have in the app (model
   names, makes, dealer / account names, part names, lot numbers, user names,
   Master Data values) are collected from the database and refreshed every
   30 minutes. When a question finds nothing, its unknown words are corrected
   to the closest platform word and asked again ("latitud 7420", "protiga").

2. Follow-ups: a short question that only adds to the last one ("and last
   month?", "only grade A", "who sold them?") is joined to the last question
   the chat sends along (prev), so context carries on.

3. Period comparison: a list with a date range gets a line comparing it with
   the same length of time just before ("12 this week vs 9 the week before,
   up 33%"), with the value where the list has one.

Everything goes back through assistant.ask(), so the Permission Matrix and the
own / team scope apply exactly as for any other question.
"""
import difflib
import re
import time
from datetime import timedelta

from sqlalchemy import func, select

_VOCAB = {"at": 0.0, "words": set(), "by_len": {}}
_TTL = 30 * 60
_WORD = re.compile(r"[a-z][a-z0-9]{3,}")


async def vocab(db, force=False) -> dict:
    """{"words": set, "by_len": {n: [words]}} — platform words, 30-minute cache.
    2026-12-13: services/assistant_warmup.py rebuilds it (force=True) every
    10 minutes, so a question uses the copy it has for up to 2 hours instead
    of making the first person after 30 minutes wait for the rebuild."""
    if not force and _VOCAB["words"] and time.time() - _VOCAB["at"] < (_TTL * 4):
        return _VOCAB
    from models.device import Device
    from models.dealers import Dealer
    from models.crm import CRMContact
    from models.spare_parts import SparePart
    from models.master import MasterData
    from models.user import User
    words: set = set()
    sources = [
        select(Device.model).where(Device.model.isnot(None)).distinct().limit(8000),
        select(Device.brand).where(Device.brand.isnot(None)).distinct().limit(500),
        select(Dealer.business_name).where(Dealer.trashed_at.is_(None)).limit(20000),
        select(CRMContact.company_name).where(CRMContact.is_trashed.isnot(True)).limit(20000),
        select(SparePart.name).where(SparePart.is_trashed.isnot(True)).distinct().limit(8000),
        select(MasterData.value).where(MasterData.is_active.isnot(False)).limit(8000),
        select(User.full_name).where(User.status.is_(True)).limit(2000),
    ]
    for stmt in sources:
        try:
            for v in (await db.execute(stmt)).scalars().all():
                if v:
                    words.update(_WORD.findall(str(v).lower()))
        except Exception:      # one missing column must not switch the feature off
            await db.rollback()
    by_len: dict = {}
    for w in words:
        by_len.setdefault(len(w), []).append(w)
    _VOCAB.update(at=time.time(), words=words, by_len=by_len)
    return _VOCAB


def _closest(word, v):
    """The platform word closest to `word` (same first letter, length ±1), or None."""
    cands = [c for n in (len(word) - 1, len(word), len(word) + 1) for c in v["by_len"].get(n, ()) if c[0] == word[0]]
    if not cands:
        return None
    m = difflib.get_close_matches(word, cands, n=1, cutoff=0.82)
    return m[0] if m else None


async def corrected(db, text, known) -> tuple:
    """(new text, [(typed, meant)]) with unknown words swapped for the closest
    platform word. `known` = the engine's own words, never touched."""
    v = await vocab(db)
    changes = []

    def fix(m):
        w = m.group(0)
        lw = w.lower()
        if lw in v["words"] or lw in known or re.search(r"\d", lw):
            return w
        c = _closest(lw, v)
        if c and c != lw:
            changes.append((w, c))
            return c
        return w
    new = re.sub(r"[A-Za-z][A-Za-z0-9]{3,}", fix, text or "")
    return new, changes


def is_miss(r) -> bool:
    """True when an answer found nothing of what was asked."""
    if not r or r.get("deny") or r.get("detail") or r.get("form"):
        return False
    t = (r.get("text") or "")
    if "(no match for" in t:
        return True
    if r.get("zero"):          # understood, and the true answer is none
        return False
    if t.startswith(("Nothing found", "I couldn't find anything", "No ")) or "(no match for" in t:
        return True
    cards = r.get("cards") or []
    return bool(cards) and all(not c.get("total") and not c.get("items") for c in cards)


# ── Follow-ups ───────────────────────────────────────────────────────────────
_LEAD = re.compile(r"^\s*(and|also|but|then|now|what about|how about|same for|same|only|just|show only|"
                   r"for|in|of|from|with|without|by)\b[\s,:]*", re.I)
_REWRITE = [
    (re.compile(r"\bwho\s+(sold|did|made|created|raised|handled|repaired|worked)\b.*", re.I), "by person"),
    (re.compile(r"\b(which|what)\s+(customers?|dealers?|buyers?)\b.*", re.I), "by customer"),
    (re.compile(r"\b(which|what)\s+(models?)\b.*", re.I), "by model"),
    (re.compile(r"\b(which|what)\s+(makes?|brands?)\b.*", re.I), "by make"),
    (re.compile(r"\b(which|what)\s+(stages?)\b.*", re.I), "by stage"),
    (re.compile(r"\bhow\s+(much|many)\b.*", re.I), "how many"),
    (re.compile(r"\b(total|sum)\s+(value|amount)\b.*", re.I), "by value"),
]


async def follow_up(db, A, user, text, prev):
    """The question to really ask: `text` joined to `prev` when `text` only adds
    to it (a date, status, stage, grouping, "only …"), else None."""
    text, prev = (text or "").strip(), (prev or "").strip()
    if not text or not prev or len(text) > 60 or text.lower() == prev.lower():
        return None
    pronoun = bool(re.search(r"\b(them|those|these|it|that|they)\b", text, re.I))
    rewritten = None
    for rx, rep in _REWRITE:
        if rx.search(text) and (pronoun or len(text.split()) <= 4):
            rewritten = rx.sub(rep, text)   # "who sold them" → "by person"
            break
    p = A.parse(rewritten or text, user)
    own_cats = list(p["cats"])
    if own_cats == ["tag"] and (p.get("grade") or p["stage"] is not None or p.get("dtype") or p.get("spec")):
        # "tag" was only assumed from a grade / stage / device type: no tag word was typed
        low = " " + text.lower() + " "
        if not any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in A.CATS["tag"]["words"]
                   if w not in ("laptop", "laptops")):
            own_cats = []
    if not rewritten and (own_cats or p.get("special") or p.get("deal_stage") or re.search(r"\d{4,}", text)):
        return None            # names its own subject or an ID: a new question
    brands = await A._brands(db)
    new_make = [t for t in re.findall(r"[a-z0-9]+", text.lower()) if t in brands]
    lead = bool(_LEAD.match(text))
    adds = bool(rewritten or p["date"] or p["status"] or p["stage"] is not None or p.get("group") or new_make
                or p.get("grade") or p.get("dtype") or p.get("spec"))
    if not (lead or pronoun or adds):
        return None
    base = prev
    q = A.parse(prev, user)
    if not q["cats"] and not q.get("special"):
        return None            # the last question had no subject to carry on
    add = rewritten or text
    add = re.sub(r"\b(them|those|these|it|that|they)\b", " ", add, flags=re.I)
    add = _LEAD.sub("", add).strip(" ?.,") if not re.match(r"^\s*by\b", add, re.I) else add.strip(" ?.,")
    if p["date"]:              # a new date replaces the old one
        _rng, used = A.parse_dates(prev.lower())
        for u in sorted(set(used), key=len, reverse=True):
            base = re.sub(re.escape(u), " ", base, flags=re.I)
    if new_make:               # a new make replaces the old one
        base = " ".join(w for w in base.split() if w.lower().strip(".,?") not in brands)
    if p["stage"] is not None:  # a new stage replaces the old one
        q_stage = A.parse(base, user)
        if q_stage["stage"] is not None:
            lab = A.stage_label(q_stage["stage"]).lower()
            for nm in sorted({lab, lab.replace(" to ", " for "), A.ev(q_stage["stage"]).replace("_", " ")}, key=len, reverse=True):
                base = re.sub(r"\b(in|at|from)?\s*" + re.escape(nm) + r"\b", " ", base, flags=re.I)
    if p.get("dtype"):         # a new device type replaces the old one
        for rx_dt, _v in A.DEVICE_TYPE_WORDS:
            base = re.sub(rx_dt, " ", base, flags=re.I)
        if not re.search(r"\b(tags?|devices?|stock|inventory|items?|units?)\b", base, re.I):
            base = "tags " + base
    if p.get("grade"):         # a new grade replaces the old one
        base = re.sub(r"\bgrade\s*[-:]?\s*[a-e]\b|\b[a-e]\s*[- ]\s*grade\b", " ", base, flags=re.I)
    if p.get("group") or re.match(r"^\s*by\b", add, re.I):   # a new grouping replaces the old one
        base = re.sub(r"\b(by|per)\s+\w+(\s+wise)?\b|\b\w+\s*-?\s*wise\b", " ", base, flags=re.I)
    joined = re.sub(r"\s+", " ", f"{base} {add}").strip()
    return joined if joined.lower() != prev.lower() else None


# ── Period comparison ────────────────────────────────────────────────────────
async def compare_line(db, A, user, text) -> str:
    """"vs the 7 days before: 9 (up 33%)" for a one-list question with a date range."""
    p = A.parse(text, user)
    if not p["date"] or len(p["cats"]) != 1 or p.get("group") or p.get("special") or p.get("move"):
        return ""
    key = p["cats"][0]
    c = A.CATS[key]
    if not c.get("date") or not A._perm(user, c["mods"]):
        return ""
    a, b = p["date"]
    days = (b - a).days + 1
    if days < 1 or days > 366:
        return ""
    make, terms = await A._make_terms(db, p["terms"])
    p = dict(p, terms=terms, make=make)
    if p.get("mine"):
        p["_filters"] = {"user": user.username, "_uid": str(user.id), "_fname": user.full_name or ""}
    elif A._PEOPLE.get():      # "X and his team": compare the same team
        p["_filters"] = {"people": A._PEOPLE.get()["people"]}
    prev = dict(p, date=(a - timedelta(days=days), a - timedelta(days=1)))
    model = c["model"]

    async def tot(q):
        w = A._where(c, q, q.get("_filters"))
        n = (await db.execute(select(func.count()).select_from(model).where(*w))).scalar() or 0
        col = A.SUM_COL.get(key)
        s = None
        if col and key != "lot" and hasattr(model, col):
            s = (await db.execute(select(func.coalesce(func.sum(getattr(model, col)), 0)).where(*w))).scalar() or 0
        return n, s
    try:
        n1, s1 = await tot(p)
        n0, s0 = await tot(prev)
    except Exception:
        await db.rollback()
        return ""
    if not n1 and not n0:
        return ""

    def pct(new, old):
        if not old:
            return "new" if new else "same"
        ch = (float(new) - float(old)) / float(old) * 100
        return "same" if abs(ch) < 0.5 else (f"up {ch:.0f}%" if ch > 0 else f"down {abs(ch):.0f}%")
    span = {1: "the day before", 7: "the 7 days before"}.get(days, f"the {days} days before")
    line = f" Compared with {span} ({A.d(prev['date'][0])} to {A.d(prev['date'][1])}): {n0:,} then, {n1:,} now ({pct(n1, n0)})"
    if s1 is not None and (s1 or s0):
        line += f"; value {A.money(s0)} then, {A.money(s1)} now ({pct(s1, s0)})"
    return line + "."


_INFO_OF = re.compile(r"\b(?:what(?:'s| is)\s+(?:the\s+)?)?(phone|mobile|contact|email|e-mail|address|gstin|gst|pan|whatsapp)"
                      r"(\s*(number|no\.?|num|id|details?))?\s+(of|for)\b", re.I)

_TALK = {k: v for ks, v in (
    (("thanks", "thank you", "thankyou", "thx", "ty", "great", "nice", "ok", "okay", "ok thanks", "good", "perfect"),
     "You're welcome. Ask me anything else about your data."),
    (("hi", "hello", "hey", "hii", "good morning", "good afternoon", "good evening", "namaste"),
     "Hello! Ask me about tags, sales, deals, documents or an ID, or type help."),
    (("bye", "goodbye", "see you"), "Bye! I'm here whenever you need a number or a record."),
) for k in ks}


# ── The wrapper ──────────────────────────────────────────────────────────────
# "sales of somesh and his team", "somesh's team sales", "team of somesh" (2026-12-11, Pankaj)
_TEAM_RX = [
    re.compile(r"((?:[a-z][a-z.]*\s+){1,3})(?:and|&|with|\+)\s+(?:his|her|their|the)\s+team\b", re.I),
    re.compile(r"((?:[a-z][a-z.]*\s+){0,2}[a-z][a-z.]*)['’]s\s+team\b", re.I),
    re.compile(r"\bteam\s+of\s+((?:[a-z][a-z.]*\s*){1,3})", re.I),
]
# "complete / full sales report" is not the status "complete"
_FULL_RX = re.compile(r"\b(complete|full|entire|whole|detailed)\s+(?=(?:\w+\s+){0,2}(?:report|reports|list|summary|details|data)\b)", re.I)


async def team_of(db, text):
    """(text without the "X and his team" words, {"people","label"}) or (text, None).
    X is matched on users' names; the team is everyone below X in Report To."""
    from models.user import User
    from services.report_chain import subordinates
    for rx in _TEAM_RX:
        m = rx.search(text)
        if not m:
            continue
        words = m.group(1).split()
        after = rx is _TEAM_RX[2]            # "team of manoj chauhan sales": the name starts the words
        for i in range(len(words)):          # longest name first: "report of somesh" → "somesh"
            name = " ".join(words[:len(words) - i] if after else words[i:]).strip().lower()
            if len(name) < 3 or name in ("the", "and", "for", "all", "our", "sales"):
                continue
            rows = (await db.execute(select(User.username, User.full_name).where(
                func.lower(func.coalesce(User.full_name, "")).like(f"%{name}%")
                | func.lower(User.username).like(f"%{name.replace(' ', '_')}%")).limit(6))).all()
            if not rows or len(rows) > 5:
                continue
            fulls = {(fn or "").strip().lower() for _u, fn in rows if fn}
            if len(fulls) > 1:               # two different people share the word: not sure who
                continue
            users = {u for u, _fn in rows}
            for u in list(users):
                users |= await subordinates(db, u)
            fn = (await db.execute(select(User.full_name).where(User.username.in_(users)))).scalars().all()
            people = ",".join(sorted(users)) + "|" + "|".join(sorted({x for x in fn if x}))
            if after:
                start, end = m.start(), m.start(1) + len(name)
            else:
                start, end = text.lower().rfind(name.split()[0], 0, m.end()), m.end()
            head = re.sub(r"\b(of|by|for|from)\s*$", "", text[:start].rstrip(), flags=re.I)
            new = (head + " " + text[end:]).strip()
            return re.sub(r"\s+", " ", new), {"people": people, "label": f"{rows[0][1] or rows[0][0]} and team"}
    return text, None


async def smart_ask(db, A, user, text, prev=""):
    """assistant.ask() with follow-up context, a spelling retry from platform
    words, and the period comparison. Returns the reply dict (+ "asked": the
    question actually answered, for the chat to remember)."""
    note = ""
    fu = None
    try:                       # words the Assistant was taught ("lappy" → "laptop")
        text2, used = await apply_learned(db, text)
        if used:
            text = text2
            note = "Understood " + ", ".join(f"“{p}” as “{m}”" for p, m in used[:3]) + ". "
    except Exception:
        await db.rollback()
    # "phone number of Protaiga", "email of X", "address for Y" → find X; its card has those details
    m = _INFO_OF.search(text)
    if m and text[m.end():].strip():
        text = (text[:m.start()] + " " + text[m.end():]).strip()
    text = _FULL_RX.sub("", text).strip() or text
    people = None
    try:
        text, people = await team_of(db, text)
    except Exception:
        await db.rollback()
    A._PEOPLE.set(people)
    if people:
        note += f"Showing {people['label']}. "
    asked = text
    try:
        fu = await follow_up(db, A, user, text, prev)
    except Exception:
        fu = None
    low = (text or "").strip().lower().strip("!. ")
    if low in _TALK:           # small talk: a short reply, not a search
        return {"text": _TALK[low], "chips": ["Help", "Sales today", "Pending approvals"], "asked": prev or ""}
    if fu:                     # a continuation is answered as one, even when it finds nothing
        try:                   # the earlier question's "X and his team" carries over
            fu2, ppl2 = await team_of(db, fu)
            if ppl2 and not people:
                fu, people = fu2, ppl2
                A._PEOPLE.set(people)
        except Exception:
            await db.rollback()
        r = await A.ask(db, user, text=fu)
        asked, note = fu, note + f"(continuing: “{fu}”) "
    else:
        r = await A.ask(db, user, text=text)
    if is_miss(r):             # unknown words → closest platform words, ask once more
        try:
            A.build()
            known = {w for c in A.CATS.values() for ws in c["words"] for w in ws.split()} | set(A.STOP) \
                | set(A.STATUS_WORDS) | {w for ws in A.SPECIAL.values() for x in ws for w in x.split()} \
                | {w for ws in A.DIM_WORDS.values() for x in ws for w in x.split()}
            new, changes = await corrected(db, asked, known)
            if changes:
                r2 = await A.ask(db, user, text=new)
                if not is_miss(r2):
                    r, asked = r2, new
                    note += "Showing results for " + ", ".join(f"“{m}” (you typed “{t}”)" for t, m in changes[:3]) + ". "
        except Exception:
            await db.rollback()
    if not is_miss(r) and not r.get("deny") and not r.get("form") and not r.get("detail"):
        try:                   # a list answer only: not the export form, not one record
            line = await compare_line(db, A, user, asked)
            if line and r.get("text"):
                r["text"] = r["text"].rstrip() + line
        except Exception:
            await db.rollback()
    if note and r.get("text"):
        r["text"] = note + r["text"]
    if people:                 # remembered with the team, so "and last month?" keeps it
        asked = f"{asked} of {people['label'].replace(' and team', '')} and his team"
    A._PEOPLE.set(None)
    r["asked"] = asked
    return r


# ── Learning from chats (2026-12-11, Pankaj — tables in models/assistant_learning.py) ──
_LEARNED = {"at": 0.0, "pairs": []}


async def learned_pairs(db) -> list:
    """Approved (phrase, means) pairs, longest phrase first; 5-minute cache."""
    if _LEARNED["at"] and time.time() - _LEARNED["at"] < 300:
        return _LEARNED["pairs"]
    from models.assistant_learning import AssistantLearned
    try:
        rows = (await db.execute(select(AssistantLearned.phrase, AssistantLearned.means)
                                 .where(AssistantLearned.status == "approved"))).all()
    except Exception:
        await db.rollback()
        rows = []
    _LEARNED.update(at=time.time(), pairs=sorted(((p.lower(), m) for p, m in rows), key=lambda x: -len(x[0])))
    return _LEARNED["pairs"]


def forget_cache():
    _LEARNED["at"] = 0.0


async def apply_learned(db, text) -> tuple:
    """(text with learned phrases swapped for what they mean, [(phrase, means)])."""
    out, used = text or "", []
    for phrase, means in await learned_pairs(db):
        rx = re.compile(r"(?<![\w-])" + re.escape(phrase) + r"(?![\w-])", re.I)
        if rx.search(out):
            out = rx.sub(means, out)
            used.append((phrase, means))
    return out, used


def _cats_of(r) -> str:
    names = [c.get("title", "") for c in (r.get("cards") or [])][:6]
    if r.get("detail"):
        names.insert(0, r["detail"].get("kind", ""))
    return ", ".join(n for n in names if n)[:200]


async def log_query(db, A, user, question, r, answer_ms=None):
    """Record the question (no commit) and learn from a failed one that was
    re-asked successfully. Returns the new row's id (str) or None."""
    from datetime import timedelta as _td
    from models.assistant_learning import AssistantQuery, AssistantLearned
    from utils.timezone import app_now
    if r.get("deny") or (question or "").strip().lower() in _TALK:
        return None
    found = not is_miss(r)
    now = app_now()
    row = AssistantQuery(username=user.username, question=question[:300], asked_as=(r.get("asked") or question)[:300],
                         found=found, categories=_cats_of(r) or None, created_at=now, answer_ms=answer_ms)
    last = None
    if found:                  # this user's question just before (looked up before the new row is added)
        last = (await db.execute(select(AssistantQuery).where(
            AssistantQuery.username == user.username, AssistantQuery.created_at >= now - _td(minutes=3))
            .order_by(AssistantQuery.created_at.desc()).limit(1))).scalars().first()
    db.add(row)
    if found:
        if last is not None and not last.found:
            pair = _derive_pair(A, user, last.question, question)
            if pair:
                ex = (await db.execute(select(AssistantLearned).where(
                    AssistantLearned.phrase == pair[0], AssistantLearned.means == pair[1]))).scalars().first()
                if ex is None:
                    db.add(AssistantLearned(phrase=pair[0], means=pair[1], status="pending", source="auto",
                                            hits=1, created_by=user.username))
                elif ex.status != "rejected":
                    ex.hits = (ex.hits or 0) + 1
                    if ex.status == "pending" and ex.hits >= 3:     # seen 3 times: trusted
                        ex.status, ex.approved_by = "approved", "auto"
                        forget_cache()
    await db.flush()
    return str(row.id)


def _derive_pair(A, user, failed, worked):
    """("lappy", "laptop") from a failed question and the one that then worked."""
    fw = re.findall(r"[a-z0-9][a-z0-9/-]*", (failed or "").lower())
    ww = re.findall(r"[a-z0-9][a-z0-9/-]*", (worked or "").lower())
    if not fw or not ww or fw == ww:
        return None
    unknown = [t for t in A.parse(failed, user)["terms"] if not re.search(r"\d", t)]
    if not 1 <= len(unknown) <= 2:
        return None
    rest = [w for w in fw if w not in unknown]
    if any(w not in ww for w in rest if w not in A.STOP):
        return None                # a different question, not a rewording
    new = [w for w in ww if w not in fw and w not in A.STOP and not re.search(r"\d", w)]
    if not 1 <= len(new) <= 3:
        return None
    phrase, means = " ".join(unknown)[:80], " ".join(new)[:120]
    return (phrase, means) if phrase != means and len(phrase) >= 3 else None


async def frequent_chips(db, user, n=4) -> list:
    """The questions this user asks most (found, last 30 days, asked 2+ times)."""
    from datetime import timedelta as _td
    from models.assistant_learning import AssistantQuery
    from utils.timezone import app_now
    key = func.lower(func.coalesce(AssistantQuery.asked_as, AssistantQuery.question))
    try:
        rows = (await db.execute(
            select(key, func.count()).where(AssistantQuery.username == user.username, AssistantQuery.found.is_(True),
                                            AssistantQuery.created_at >= app_now() - _td(days=30))
            .group_by(key).having(func.count() >= 2).order_by(func.count().desc()).limit(n))).all()
    except Exception:
        await db.rollback()
        return []
    return [q[:1].upper() + q[1:] for q, _c in rows if q and not re.search(r"\d{6,}", q)]
