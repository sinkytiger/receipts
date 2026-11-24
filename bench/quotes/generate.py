#!/usr/bin/env python3
"""E6 generator: notes that quote public-domain texts, with gold plans (docs/eval-plan.md, section E6).

The rules are those of section 10 of skills/receipts/references/plan-format.md. This file does not import the
script: it has its own matcher, written from section 10, and uses it only to keep a planted quotation out of its
named source and to find the page of a correct one.

  python bench/quotes/generate.py               # development seed 20261124 -> bench/quotes/out/dev/
  python bench/quotes/generate.py --held-out    # held-out seed 20261125    -> bench/quotes/out/heldout/ (once)

Per note, in docs/dNNN/: note.md, the laid-out sources it quotes (src_ko.txt, src_en.txt), plan.json (the gold
plan), plan_cover.json (the gold plan with two quotations taken out) and gold.json. cases/ holds the abstention
and stop cases. manifest.json lists everything.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sys
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "e6-generator-3"
SEEDS = {"dev": 20261124, "heldout": 20261125}
NOTES = {"dev": 20, "heldout": 40}
SOURCES = {"dev": {"ko": ("ko_constitution.txt", "대한민국헌법"), "en": ("us_constitution.txt", "the Constitution")},
           "heldout": {"ko": ("ko_labor_standards.txt", "근로기준법"), "en": ("us_declaration.txt", "the Declaration")}}
WIDTH, LINES_PER_PAGE = 72, 40
GAP = 2000
CORRECT, PLANTED = 6, 4
PLANTED_KINDS = ["a", "b", "c", "d", "e", "f", "g"]
FORMS = ["exact", "line_break", "hyphen", "case", "ellipsis", "bracket"]
MARKS = {"ko": ["corner", "white_corner", "double_curly", "double_straight", "block"],
         "en": ["double_curly", "double_straight", "block"]}
FRAMES = {"ko": ["{name}에는 {q}라는 문구가 있다.", "원문은 {q}라고 적었다.", "{name}의 해당 부분은 {q}이다.",
                 "이 대목은 {q}로 시작한다."],
          "en": ["The text of {name} says {q}.", "As {name} puts it, {q}.", "Its words are {q}.",
                 "One passage reads {q}."]}
TERMS = {"ko": ["확인됨", "원문", "조항", "효력", "단서"], "en": ["the text", "a clause", "verbatim", "in force", "proviso"]}
NO_SOURCE = {"ko": "이 조항은 곧 다시 손볼 것이다", "en": "we will revisit this clause soon"}
BRACKET = {"ko": ["[이 법은]", "[국가는]", "[해당 조항은]"], "en": ["[the Congress]", "[it]", "[the people]"]}


# ---------------------------------------------------------------- the generator's own matcher (section 10)

_MAP = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "«": '"', "»": '"', "「": '"', "」": '"', "『": '"',
                      "』": '"', "‘": "'", "’": "'", "‚": "'", "‛": "'", "‐": "-", "‑": "-", "‒": "-", "–": "-",
                      "—": "-", "―": "-"})
EDGE = ".,;:!?。、，．；：！？"
MARK_CHARS = set('“”"「」『』‘’\'[]…')


def norm(text):
    text = unicodedata.normalize("NFKC", text).translate(_MAP).casefold()
    return re.sub(r"\s+", " ", text).strip()


def norm_source(raw, join=True):
    """The source in normal form with the page of every character. With join=False a split word is not joined:
    its hyphen and the line break stay, read as "- " (used to tell whether a quotation crosses a split)."""
    raw = unicodedata.normalize("NFKC", raw)
    if join:
        raw = re.sub(r"(?<=[^\W\d_])-[ \t]*\n[ \t]*(\f?)[ \t]*([^\W\d_]+)", lambda m: m.group(2) + m.group(1), raw)
    chars, pages, page = [], [], 1
    for ch in raw.translate(_MAP).casefold():
        if ch == "\f":
            page += 1
            ch = " "
        if ch.isspace():
            if chars and chars[-1] != " ":
                chars.append(" ")
                pages.append(page)
            continue
        chars.append(ch)
        pages.append(page)
    return "".join(chars), pages, page


def finds(text, src):
    """Positions in the normal-form source where the words of a quotation without ellipsis start."""
    q = norm(text).strip(EDGE + " ")
    out, at = [], src.find(q)
    while at >= 0:
        out.append(at)
        at = src.find(q, at + 1)
    return out


# ---------------------------------------------------------------- sources laid out like pdftotext

def layout(paragraphs, lang, rng):
    """Lines of at most WIDTH characters, some English words split at a line end, a form feed every 40 lines."""
    lines, split_words = [], []
    for para in paragraphs:
        cur = ""
        for w in para.split():
            if not cur:
                cur = w
            elif len(cur) + 1 + len(w) <= WIDTH:
                cur += " " + w
            else:
                room = WIDTH - len(cur) - 2
                if lang == "en" and w.isalpha() and len(w) >= 8 and room >= 3 and len(w) - room >= 3 and rng.random() < 0.6:
                    lines.append(cur + " " + w[:room] + "-")
                    split_words.append(w)
                    cur = w[room:]
                else:
                    lines.append(cur)
                    cur = w
        if cur:
            lines.append(cur)
    pages, page = [], []
    for line in lines:
        page.append(line)
        if len(page) >= LINES_PER_PAGE:   # a word split at the last line of a page runs over the page break
            pages.append(page)
            page = []
    if page:
        pages.append(page)
    return "\n\f".join("\n".join(p) for p in pages) + "\n", split_words, len(pages)


# ---------------------------------------------------------------- picking passages

class Source:
    def __init__(self, lang, name, label, paragraphs, rng, first_page):
        self.lang, self.name, self.label, self.first_page = lang, name, label, first_page
        self.text, self.split_words, self.n_pages = layout(paragraphs, lang, rng)
        self.norm, self.pages, _ = norm_source(self.text)
        self.unjoined = norm_source(self.text, join=False)[0]
        self.paragraphs = [p for p in paragraphs if len(p.split()) >= 12]
        self.vocab = sorted({w.strip(EDGE + "()[]") for p in paragraphs for w in p.split()
                             if len(w.strip(EDGE + "()[]")) >= 2 and not any(c.isdigit() for c in w)
                             and not any(c in MARK_CHARS for c in w)})

    def page_of(self, pos):
        return self.pages[pos] + self.first_page - 1

    def unique_span(self, rng, words=(5, 12), need=None, tries=400):
        """A run of words from one paragraph whose words occur exactly once in the laid-out source."""
        for _ in range(tries):
            para = rng.choice(self.paragraphs).split()
            n = rng.randint(*words)
            if len(para) < n:
                continue
            i = rng.randint(0, len(para) - n)
            text = " ".join(para[i:i + n]).strip(EDGE + " ")
            text = text.strip("()[]“”\"'「」『』")
            folded = unicodedata.normalize("NFKC", text)
            if any(ch in folded for ch in '“”"「」『』[]') or "..." in folded or "⋯" in folded or "···" in folded:
                continue
            if len(re.sub(r"\s", "", text)) < 12 or len(text.split()) < 3:
                continue
            if need and not need(text):
                continue
            hits = finds(text, self.norm)
            if len(hits) == 1:
                return text, hits[0]
        return None, None


def crosses_line(text, src):
    return text not in src.text.replace("\f", "")


def make_quote(src, form, rng):
    """A correct quotation in the given form: (text as written, page, note)."""
    if form == "hyphen" and src.lang == "en":
        for _ in range(200):
            w = rng.choice(src.split_words) if src.split_words else None
            text, pos = src.unique_span(rng, need=lambda t: w is not None and w in t.split())
            if text and norm(text).strip(EDGE + " ") not in src.unjoined:
                return text, src.page_of(pos), "hyphen"
    if form == "line_break":
        for _ in range(200):
            text, pos = src.unique_span(rng, words=(8, 14))
            if text and crosses_line(text, src):
                return text, src.page_of(pos), "line_break"
    if form == "case" and src.lang == "en":
        text, pos = src.unique_span(rng, need=lambda t: t[0].isalpha())
        if text:
            flipped = (text[0].lower() if text[0].isupper() else text[0].upper()) + text[1:]
            return flipped, src.page_of(pos), "case"
    if form == "ellipsis":
        for _ in range(300):
            a, pa = src.unique_span(rng, words=(3, 6))
            if not a:
                continue
            end_a = pa + len(norm(a))
            b, pb = src.unique_span(rng, words=(3, 6))
            if b and end_a <= pb <= end_a + GAP - 200:
                if min(len(re.sub(r"\s", "", x)) for x in (a, b)) >= 6:
                    return f"{a} ... {b}", src.page_of(pa), "ellipsis"
    if form == "bracket":
        for _ in range(200):
            text, pos = src.unique_span(rng, words=(6, 12))
            if not text:
                continue
            words = text.split()
            k = rng.randint(1, 2)
            if len(" ".join(words[:k])) <= 30:
                return rng.choice(BRACKET[src.lang]) + " " + " ".join(words[k:]), src.page_of(pos), "bracket"
    text, pos = src.unique_span(rng)
    return text, src.page_of(pos), "exact"


def plant(src, other, kind, rng):
    """A quotation with a planted error: (text, cited page, file named, note). None when the kind cannot be made."""
    for _ in range(300):
        if kind == "f":
            text, pos = other.unique_span(rng)
            if text and not finds(text, src.norm):
                return text, None, src, "words of the other source"
            continue
        if kind == "e":
            a, pa = src.unique_span(rng, words=(3, 6))
            b, pb = src.unique_span(rng, words=(3, 6))
            if not a or not b or min(len(re.sub(r"\s", "", x)) for x in (a, b)) < 6:
                continue
            end_a, end_b = pa + len(norm(a)), pb + len(norm(b))
            if pb + len(norm(b)) <= pa:          # b before a: written in the wrong order
                return f"{a} ... {b}", None, src, "ellipsis in the wrong order"
            if pb > end_a + GAP + 200:           # too far apart
                return f"{a} ... {b}", None, src, "ellipsis over more than 2,000 characters"
            continue
        if kind == "g":
            text, pos = src.unique_span(rng, words=(6, 14), need=lambda t: re.search(r"(?<![\d제])\d+(?![\d])", t))
            if not text:
                return None
            m = list(re.finditer(r"(?<![\d제])\d+(?![\d])", text))[0]
            old = int(m.group(0))
            new = str(old + rng.choice([1, 2, 3, 5, 10]))
            changed = text[:m.start()] + new + text[m.end():]
            if not finds(changed, src.norm):
                return changed, None, src, f"number {old} changed to {new}"
            continue
        text, pos = src.unique_span(rng, words=(6, 12))
        if not text:
            continue
        words = text.split()
        if kind == "d":
            true = src.page_of(pos)
            others = [p for p in range(src.first_page, src.first_page + src.n_pages) if p != true]
            if others:
                return text, rng.choice(others), src, f"words on page {true}"
            return None
        if kind == "a":
            i = rng.randint(0, len(words) - 1)
            words[i] = rng.choice(src.vocab)
            note = "one word changed"
        elif kind == "b":
            if rng.random() < 0.5:
                words.insert(rng.randint(1, len(words) - 1), rng.choice(src.vocab))
                note = "one word added"
            else:
                del words[rng.randint(1, len(words) - 2)]
                note = "one word dropped"
        else:  # c
            if rng.random() < 0.5:
                for i in rng.sample(range(len(words)), 3):
                    words[i] = rng.choice(src.vocab)
                note = "three words changed"
            else:
                k = len(words) // 2
                words = words[k:] + words[:k]
                note = "words put in another order"
        changed = " ".join(words)
        if len(changed.split()) >= 3 and norm(changed) != norm(text) and not finds(changed, src.norm):
            return changed, None, src, note
    return None


# ---------------------------------------------------------------- notes

def wrap(text, mark):
    return {"corner": f"「{text}」", "white_corner": f"『{text}』", "double_curly": f"“{text}”",
            "double_straight": f'"{text}"'}[mark]


DATE_LIKE = re.compile(r"\d{4}\s?[-./]\s?\d{1,2}\s?[-./]\s?\d{1,2}\.?|\d+\s?[년월일]")
# numbers written as one amount or one range: 1억 5천만원, 107조 4,405억원, 1~3분기, 7~9월, 3-5
MULTI = re.compile(r"\d[\d,.]*\s?(?:조|억|만|천)(?:\s?\d[\d,.]*\s?(?:조|억|만|천))+"
                   r"|\d[\d,.]*\s?[~∼\-–]\s?\d[\d,.]*")
NUMBER = re.compile(r"(?<![\w.,])\d{1,3}(?:,\d{3})+(?:\.\d+)?(?![\d.,]\d)|(?<![\w.,])\d+(?:\.\d+)?(?![\d.,]\d)")


def whole_places(quote, number):
    """Where `number` stands in `quote` as a whole number (contract, the claim field `occurrence`): every place
    where it occurs, except inside a longer number (3 in 2023, 3 in 1.3, 3 in 3,000)."""
    out, at = [], quote.find(number)
    while at >= 0:
        end = at + len(number)
        left = quote[max(0, at - 2):at]
        right = quote[end:end + 2]
        glued_left = left[-1:].isdigit() or (left[-1:] in (".", ",") and left[:1].isdigit())
        glued_right = right[:1].isdigit() or (right[:1] in (".", ",") and right[1:2].isdigit())
        if not glued_left and not glued_right:
            out.append(at)
        at = quote.find(number, at + 1)
    return out


def numbers_in(text):
    """Numbers inside a quotation that get an in_quote claim, with their `occurrence` in the quotation: whole numbers
    (1,000, 1.5, 30), each one token on its own. Left out: dates and years (1951년 7월 12일, 2014. 7. 1.), amounts and
    ranges written with more than one number (1억 5천만원, 1~3분기), a number glued to letters before it (제3조, A1),
    and one inside an editor's insertion. The occurrence counts every whole-number place, left-out ones included."""
    masked = DATE_LIKE.sub(lambda m: " " * len(m.group(0)), text)
    masked = MULTI.sub(lambda m: " " * len(m.group(0)), masked)
    masked = re.sub(r"\[[^\[\]]*\]", lambda m: " " * len(m.group(0)), masked)
    out = []
    for m in NUMBER.finditer(masked):
        places = whole_places(text, m.group(0))
        if m.start() in places:
            out.append((m.group(0), places.index(m.start()) + 1))
    return out


def make_note(i, sources, rng, kinds_due):
    langs = ["ko", "en"]
    items = []
    forms = rng.sample(FORMS, len(FORMS))
    for k in range(CORRECT):
        src = sources[langs[k % 2]]
        form = forms[k % len(forms)]
        text, page, done = make_quote(src, form, rng)
        items.append({"expected": "verified", "kind": done, "src": src, "text": text, "page": page})
    for kind in kinds_due:
        src = sources[rng.choice(langs)]
        made = plant(src, sources["en" if src.lang == "ko" else "ko"], kind, rng)
        if made is None and kind == "g":
            src = sources["ko"]
            made = plant(src, sources["en"], kind, rng)
        if made is None:
            kind = "a"
            made = plant(src, sources["en" if src.lang == "ko" else "ko"], kind, rng)
        text, page, named, note = made
        items.append({"expected": "wrong", "kind": kind, "src": named, "text": text, "page": page, "note": note,
                      "true_src": src})
    rng.shuffle(items)
    lines, gold, quotes, claims = [f"# Note {i:03d}", ""], [], [], []
    for n, it in enumerate(items, start=1):
        src = it["src"]
        lang = it.get("true_src", src).lang
        mark = rng.choice(MARKS[lang])
        if "..." in it["text"] and mark == "block":
            mark = "double_curly"
        give_page = it["kind"] == "d" or (it["page"] is not None and rng.random() < 0.5)
        if mark == "block":
            lines.append(f"> {it['text']}")
        else:
            frame = rng.choice(FRAMES[lang])
            lines.append(frame.format(name=sources[lang].label, q=wrap(it["text"], mark)))
        line = len(lines)
        qid = f"q{n:02d}"
        source = {"file": src.name}
        if give_page:
            source["page"] = it["page"]
            if src.first_page != 1:
                source["first_page"] = src.first_page
        quotes.append({"id": qid, "line": line, "text": it["text"], "source": source})
        g = {"id": qid, "line": line, "text": it["text"], "form": mark, "expected": it["expected"], "kind": it["kind"],
             "file": src.name, "page": source.get("page"), "note": it.get("note", ""), "in_quote": []}
        for k, (num, occurrence) in enumerate(numbers_in(it["text"]), start=1):
            cid = f"n{n:02d}_{k}"
            claims.append({"id": cid, "line": line, "quote": it["text"], "number": num, "kind": "in_quote",
                           "quotation": qid, "occurrence": occurrence})
            g["in_quote"].append(cid)
        gold.append(g)
    # two short terms and one quotation without a source
    lang = rng.choice(["ko", "en"])
    t1, t2 = rng.sample(TERMS[lang], 2)
    lines.append({"ko": f"표에서는 “{t1}”과 「{t2}」라는 말을 썼다.", "en": f'The table uses "{t1}" and “{t2}” as labels.'}[lang])
    terms = [{"line": len(lines), "text": t1}, {"line": len(lines), "text": t2}]
    lines.append({"ko": f"담당자는 “{NO_SOURCE['ko']}”라고 말했다.", "en": f'The author said "{NO_SOURCE["en"]}".'}[lang])
    nid = f"q{len(items) + 1:02d}"
    quotes.append({"id": nid, "line": len(lines), "text": NO_SOURCE[lang], "kind": "no_source", "reason": "oral"})
    gold.append({"id": nid, "line": len(lines), "text": NO_SOURCE[lang], "form": "double_curly",
                 "expected": "unverifiable", "kind": "no_source", "file": None, "page": None, "note": "", "in_quote": []})
    for c in claims:
        if c["occurrence"] == 1:
            del c["occurrence"]
    return lines, quotes, claims, gold, terms


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def write_json(path, data):
    write(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def cases(out, sources, rng):
    """Abstention and stop cases (section E6): each a note with one quotation and its plan."""
    ko, en = sources["ko"], sources["en"]
    text, _ = ko.unique_span(rng)
    flat = ko.text.replace("\f", "")
    long_text, _ = en.unique_span(rng, words=(6, 10))
    a, b = long_text.split()[:3], long_text.split()[-1]
    specs = [
        ("no_pages", text, "src.txt", {"file": "src.txt", "page": 2}, flat, "unverifiable", "no_pages"),
        ("page_out_of_range", text, "src.txt", {"file": "src.txt", "page": ko.first_page + ko.n_pages + 3,
                                                **({"first_page": ko.first_page} if ko.first_page != 1 else {})},
         ko.text, "unverifiable", "page_out_of_range"),
        ("source_unsupported", text, "src.pdf", {"file": "src.pdf"}, ko.text, "unverifiable", "source_unsupported"),
        ("segment_too_short", " ".join(a) + " ... " + b[:3], "src.txt", {"file": "src.txt"}, en.text,
         "unverifiable", "segment_too_short"),
        ("missing_file", text, None, {"file": "missing.txt"}, None, "stop", ""),
        ("not_utf8", text, "bad.txt", {"file": "bad.txt"}, b"\xff\xfe\xfa\xfb not utf-8 at all", "stop", ""),
    ]
    listed = []
    for name, qtext, fname, source, content, expected, reason in specs:
        folder = os.path.join(out, "cases", name)
        os.makedirs(folder, exist_ok=True)
        write(os.path.join(folder, "note.md"), f"# Case\n\nThe source says “{qtext}”.\n")
        if fname and isinstance(content, bytes):
            with open(os.path.join(folder, fname), "wb") as f:
                f.write(content)
        elif fname:
            write(os.path.join(folder, fname), content)
        write_json(os.path.join(folder, "plan.json"), {"document": "note.md", "claims": [], "quotations": [
            {"id": "q1", "line": 3, "text": qtext, "source": source}]})
        listed.append({"case": name, "expected": expected, "reason": reason})
    return listed


def main(argv=None):
    ap = argparse.ArgumentParser(description="E6 generator (docs/eval-plan.md, section E6)")
    ap.add_argument("--held-out", action="store_true", help="the held-out seed and sources (release run only)")
    ap.add_argument("--out", default=os.path.join(HERE, "out"))
    args = ap.parse_args(argv)
    name = "heldout" if args.held_out else "dev"
    rng = random.Random(SEEDS[name])
    out = os.path.join(args.out, name)
    if os.path.isdir(out):
        shutil.rmtree(out)
    sources = {}
    for lang, (fname, label) in SOURCES[name].items():
        with open(os.path.join(HERE, "sources", name, fname), encoding="utf-8") as f:
            paragraphs = [p for p in f.read().splitlines() if p.strip()]
        sources[lang] = (fname, label, paragraphs)
    # the planted kinds in turn, so that each kind is in at least one note in five
    queue = []
    docs = []
    for i in range(1, NOTES[name] + 1):
        doc_rng = random.Random(f"{SEEDS[name]}:{i}")
        first = {lang: (1 if doc_rng.random() < 0.5 else doc_rng.randint(101, 499)) for lang in ("ko", "en")}
        srcs = {lang: Source(lang, f"src_{lang}.txt", label, paras, doc_rng, first[lang])
                for lang, (fname, label, paras) in sources.items()}
        while len(queue) < PLANTED:
            queue += doc_rng.sample(PLANTED_KINDS, len(PLANTED_KINDS))
        due, queue = queue[:PLANTED], queue[PLANTED:]
        lines, quotes, claims, gold, terms = make_note(i, srcs, doc_rng, due)
        folder = os.path.join(out, "docs", f"d{i:03d}")
        write(os.path.join(folder, "note.md"), "\n".join(lines) + "\n")
        for s in srcs.values():
            write(os.path.join(folder, s.name), s.text)
        plan = {"document": "note.md", "claims": claims, "quotations": quotes}
        write_json(os.path.join(folder, "plan.json"), plan)
        drop = set(doc_rng.sample([q["id"] for q in quotes if q.get("kind") != "no_source"], 2))
        cover = {"document": "note.md", "claims": [c for c in claims if c["quotation"] not in drop],
                 "quotations": [q for q in quotes if q["id"] not in drop]}
        write_json(os.path.join(folder, "plan_cover.json"), cover)
        write_json(os.path.join(folder, "gold.json"), {"quotations": gold, "terms": terms, "removed": sorted(drop),
                                                       "first_page": first})
        docs.append({"doc": f"d{i:03d}", "quotations": len(gold), "planted": [g["kind"] for g in gold if g["expected"] == "wrong"],
                     "correct_forms": [g["kind"] for g in gold if g["expected"] == "verified"],
                     "in_quote": sum(len(g["in_quote"]) for g in gold)})
    case_list = cases(out, {lang: Source(lang, "src.txt", label, paras, random.Random(f"{SEEDS[name]}:cases"), 1 if lang == "en" else 101)
                            for lang, (fname, label, paras) in sources.items()}, random.Random(f"{SEEDS[name]}:cases"))
    kinds = {}
    for d in docs:
        for k in d["planted"]:
            kinds[k] = kinds.get(k, 0) + 1
    forms = {}
    for d in docs:
        for k in d["correct_forms"]:
            forms[k] = forms.get(k, 0) + 1
    totals = {"notes": len(docs), "quotations": sum(d["quotations"] for d in docs),
              "planted": sum(len(d["planted"]) for d in docs), "planted_by_kind": dict(sorted(kinds.items())),
              "correct_by_form": dict(sorted(forms.items())), "in_quote": sum(d["in_quote"] for d in docs),
              "cases": len(case_list)}
    write_json(os.path.join(out, "manifest.json"), {"generator": VERSION, "seed": SEEDS[name], "set": name,
                                                    "sources": {k: v[0] for k, v in sources.items()}, "docs": docs,
                                                    "cases": case_list, "totals": totals})
    print(json.dumps(totals, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
