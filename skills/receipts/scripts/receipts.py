#!/usr/bin/env python3
"""receipts: every number in a document gets a receipt, or gets flagged.

The model writes a plan (claims.json) that says where each number comes from.
This script reads the sources, recomputes, and gives the verdict.
Contract: skills/receipts/references/plan-format.md. Standard library only.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import http.client
import io
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, getcontext

getcontext().prec = 60

VERSION = "0.3.0.dev0"


class StopError(Exception):
    """The run cannot continue (exit code 2). Nothing is passed."""


class LocatorError(Exception):
    """One claim cannot be checked. The verdict is `unverifiable` with this reason."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        self.reason = reason
        self.detail = detail


# --------------------------------------------------------------------------- numbers in text

NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
K_SMALL = {"십": Decimal(10), "백": Decimal(100), "천": Decimal(1000)}
K_BIG = {"만": Decimal(10) ** 4, "억": Decimal(10) ** 8, "조": Decimal(10) ** 12}
KGROUP = rf"{NUM}\s?(?:[십백천]?[만억조]|[십백천])"
KOR = rf"{KGROUP}(?:\s?{KGROUP})*"
SUFFIX = (
    r"(?:\s?(?P<pp>%p|%\s?포인트|퍼센트\s?포인트|(?i:percentage\s+points?)|pp(?![A-Za-z]))"
    r"|\s?(?P<bp>bps?(?![A-Za-z]))"
    r"|\s?(?P<pct>%|(?i:percent)(?![A-Za-z])|퍼센트)"
    r"|(?P<scale>[KkMBT])(?![A-Za-z])"
    r"|\s?(?P<sword>(?i:thousand|million|billion|trillion|mn|bn))(?![A-Za-z])"
    r"|(?P<mult>x(?![A-Za-z])|배))"
)
TOKEN_RE = re.compile(
    r"(?P<sign>(?<![\w.,%$])[-−+])?(?:(?P<cur>US\$|\$|₩|€|£|¥)(?P<sign2>[-−+])?)?"
    rf"(?:(?P<kor>{KOR})|(?P<num>{NUM}){SUFFIX}?)"
)
KGROUP_RE = re.compile(rf"(?P<n>{NUM})\s?(?:(?P<s>[십백천])?(?P<b>[만억조])|(?P<s2>[십백천]))")
SCALE = {"K": 3, "k": 3, "M": 6, "B": 9, "T": 12,
         "thousand": 3, "million": 6, "mn": 6, "billion": 9, "bn": 9, "trillion": 12}
KNOWN_UNITS = {"kg", "g", "mg", "km", "m", "cm", "mm", "ms", "s", "h", "hr", "hrs", "min", "GB", "MB", "KB", "TB",
               "GW", "MW", "kW", "kWh", "MWh", "GWh", "Hz", "kHz", "MHz", "GHz", "px", "pt"}
HEDGE_RE = re.compile(r"(?i)(?:\b(?:about|approximately|roughly|around|nearly|almost)|~|약|대략|거의)\s*$")
UP_EN = r"rose|risen|increased|increase|grew|grown|growth|up|higher|gained|climbed|jumped|surged|expanded"
DOWN_EN = r"fell|fallen|decreased|decrease|declined|decline|dropped|drop|down|lower|shrank|contracted|slipped|plunged|reduced"
UP_RE = re.compile(rf"(?i)\b(?:{UP_EN})\b|증가|늘었|늘어|늘며|늘고|상승|올랐|올라|오른(?!쪽)|성장|확대|높아|급등")
DOWN_RE = re.compile(rf"(?i)\b(?:{DOWN_EN})\b|감소|줄었|줄어|줄며|줄고|하락|내렸|내려|내린|떨어|축소|낮아|급락")

MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?"
         r"|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?")
SKIP_RULES = [  # (rule, regex, group to mark). Order is priority: an earlier match wins.
    ("code", re.compile(r"`[^`]+`"), 0),
    ("url", re.compile(r"(?:https?://|www\.)\S+|\b[\w.+-]+@[\w-]+\.[\w.-]+\b"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?![A-Za-z0-9_])\.?"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])\d{4}\.\s\d{1,2}\.\s\d{1,2}\.?(?!\d)"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])\d{1,2}/\d{1,2}/\d{4}(?![A-Za-z0-9_])"), 0),
    ("date", re.compile(rf"(?i:\b{MONTH})\s+\d{{1,2}}(?:st|nd|rd|th)?(?:,?\s+\d{{4}})?(?!\d)"), 0),
    ("date", re.compile(rf"(?<![A-Za-z0-9_.])\d{{1,2}}(?:st|nd|rd|th)?\s+(?i:{MONTH})(?:,?\s+\d{{4}})?(?!\d)"), 0),
    ("date", re.compile(rf"(?i:\b{MONTH}),?\s+\d{{4}}(?!\d)"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])\d{4}\s?년\s?\d{1,2}\s?월(?:\s?\d{1,2}\s?일)?"), 0),
    # a Korean month range: 7~9월, 1-9월, 10∼12월, 7 ~ 9월 (the first number is a month too)
    ("date", re.compile(r"(?<![A-Za-z0-9_.,])\d{1,2}\s?(?:월\s?)?[~∼〜\-–—]\s?\d{1,2}\s?월(?:\s?\d{1,2}\s?일)?"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.,])\d{1,2}\s?월(?:\s?\d{1,2}\s?일)?"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])(?:(?:19|20)\d{2}\s?)?(?:[1-4]Q|Q[1-4]|H[12])(?![A-Za-z0-9])"
                        r"(?:\s?(?:(?:19|20)\d{2}|['’]\d{2})(?!\d))?"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.])(?:FY|CY)\s?['’]?\d{2,4}(?!\d)"), 0),
    ("date", re.compile(r"(?<![A-Za-z0-9_.,])[1-4]\s?[~∼〜\-–—]\s?[1-4]\s?분기"), 0),  # 1~3분기
    ("date", re.compile(r"(?<![A-Za-z0-9_.,])[1-4]\s?(?:/\s?4\s?)?분기"), 0),
    ("year", re.compile(r"(?<![A-Za-z0-9_.,])(?:19|20)\d{2}\s?년(?:도)?"), 0),
    ("time", re.compile(r"(?<![A-Za-z0-9_.:])\d{1,2}:\d{2}(?::\d{2})?(?![A-Za-z0-9_:])(?:\s?(?i:am|pm)(?![A-Za-z]))?"), 0),
    ("version", re.compile(r"(?<![A-Za-z0-9_])[vV]\d+(?:\.\d+)+(?![A-Za-z0-9_])"
                           r"|(?<![A-Za-z0-9_.])\d+\.\d+\.\d+(?:\.\d+)*(?![A-Za-z0-9_]|\.\d)"), 0),
    ("heading_number", re.compile(r"^(#{1,6}\s+)(\d+(?:\.\d+)*[.)]|\d+(?:\.\d+)+)(?=\s|$)"), 2),
    ("list_marker", re.compile(r"^(\s*)(\d+[.)]|\(\d+\))(?=\s)"), 2),
    ("reference", re.compile(r"\[\^?\d+\]"), 0),
    ("identifier", re.compile(r"(?<![A-Za-z0-9_-])\d{2,4}-\d{3,4}-\d{4}(?![A-Za-z0-9_-])"), 0),
    ("identifier", re.compile(r"(?<![A-Za-z0-9_.,$-])\d{1,3}-[A-Z]{1,2}(?:/A)?(?![A-Za-z0-9_-])"), 0),  # 10-K, 8-K, 20-F
]
PRE_YEAR_RE = re.compile(
    r"(?i)(?:\b(?:in|since|during|until|through|year|fiscal|versus|vs\.?|end of|as of|start of"
    r"|beginning of|half of|quarter of|months of)\s+|\b(?:FY|CY)\s?)$")
# "by" and "from" also come before amounts ("fell by 2000", "rose from 1950"), so they do not count
# when a direction word governs them directly. "up 12% from 2024" still reads 2024 as a year.
PRE_YEAR_WEAK_RE = re.compile(r"(?i)\b(?:by|from)\s+$")
WEAK_CANCEL_RE = re.compile(rf"(?i)\b(?:{UP_EN}|{DOWN_EN})\s+(?:[^\W\d]+\s+){{0,2}}(?:by|from)\s+$")
UNIT_AFTER_RE = re.compile(
    r"(?i)^\s?(?:units?|people|persons?|employees|customers|users|stores|shares|orders|items|cases|dollars|won"
    r"|명|건|개|원|달러|주|대|곳|가구|톤|kg|km|%)")
POST_YEAR_RE = re.compile(r"^(?:\s?년|\s+(?:fiscal|calendar)(?![A-Za-z])|\s?(?:Q[1-4]|H[12])(?![A-Za-z0-9]))")
YEAR_JOIN_AFTER_RE = re.compile(r"^\s*(?:and\b|to\b|or\b|[-–~/·]|과|와|및)\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


class Token:
    __slots__ = ("line", "start", "end", "text", "rule", "claim")

    def __init__(self, line, start, end, text, rule=None):
        self.line, self.start, self.end, self.text, self.rule = line, start, end, text, rule
        self.claim = None

    def as_dict(self, with_rule=False):
        d = {"line": self.line, "start": self.start, "end": self.end, "text": self.text}
        if with_rule:
            d["rule"] = self.rule
        return d


def _plain_year(m) -> bool:
    if m.group("kor") or m.group("sign") or m.group("sign2") or m.group("cur"):
        return False
    if any(m.group(g) for g in ("pp", "bp", "pct", "scale", "sword", "mult")):
        return False
    n = m.group("num")
    return bool(n) and len(n) == 4 and n.isdigit() and 1900 <= int(n) <= 2100


def scan_line(line: str, lineno: int):
    """Return (numbers, skipped) for one line that is not inside a code fence."""
    mask = [False] * len(line)
    skipped = []
    for rule, rx, grp in SKIP_RULES:
        for m in rx.finditer(line):
            a, b = m.span(grp)
            if a == b or any(mask[a:b]) or not any(ch.isdigit() for ch in line[a:b]):
                continue
            for i in range(a, b):
                mask[i] = True
            skipped.append(Token(lineno, a, b, line[a:b], rule))
    cands = []
    for m in TOKEN_RE.finditer(line):
        a, b = m.span()
        if any(mask[a:b]):
            continue
        prev = line[a - 1] if a > 0 else ""
        tail = re.match(r"[A-Za-z]+", line[b:])
        tail = tail.group(0) if tail else ""
        has_suffix = bool(m.group("kor")) or any(m.group(g) for g in ("pp", "bp", "pct", "scale", "sword", "mult"))
        rule = None
        prev2 = line[a - 2] if a > 1 else ""
        if (prev.isascii() and (prev.isalpha() or prev == "_")) and not m.group("cur"):
            rule = "identifier"
        elif prev == "-" and prev2.isascii() and prev2.isalpha() and not m.group("cur"):
            rule = "identifier"  # COVID-19, top-10
        elif line[:a].endswith("제") or line[b:].startswith("번째"):
            rule = "ordinal"
        elif tail and not has_suffix:
            if re.fullmatch(r"(?i)st|nd|rd|th", tail):
                rule = "ordinal"
            elif tail not in KNOWN_UNITS:
                rule = "identifier"
        cands.append([m, rule])
    # years: context before or after, then years joined to a known year
    year_spans = set()
    for item in cands:
        m, rule = item
        if rule is None and _plain_year(m):
            a, b = m.span()
            before, after = line[:a], line[b:]
            if UNIT_AFTER_RE.match(after):
                continue
            weak = PRE_YEAR_WEAK_RE.search(before)
            if weak and WEAK_CANCEL_RE.search(before):
                weak = None
            if (PRE_YEAR_RE.search(before) or weak or POST_YEAR_RE.match(after)
                    or re.match(r"^\s?[-–~]\s?(?:19|20)\d{2}(?!\d)", after)
                    or re.search(r"(?<!\d)(?:19|20)\d{2}\s?[-–~]\s?$", before)):
                item[1] = "year"
                year_spans.add((a, b))
    changed = True
    while changed:
        changed = False
        for idx, item in enumerate(cands):
            m, rule = item
            if rule is not None or not _plain_year(m):
                continue
            a, b = m.span()
            if UNIT_AFTER_RE.match(line[b:]):
                continue
            for (ya, yb) in list(year_spans):
                between = line[yb:a] if yb <= a else line[b:ya]
                if YEAR_JOIN_AFTER_RE.match(between):
                    item[1] = "year"
                    year_spans.add((a, b))
                    changed = True
                    break
    numbers = []
    for m, rule in cands:
        a, b = m.span()
        tok = Token(lineno, a, b, line[a:b], rule)
        (skipped if rule else numbers).append(tok)
    return numbers, skipped


def scan_lines(lines):
    numbers, skipped = [], []
    in_code = False
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_code = not in_code
            continue
        if in_code:
            for m in TOKEN_RE.finditer(line):
                skipped.append(Token(i, m.start(), m.end(), m.group(0), "code"))
            continue
        n, s = scan_line(line, i)
        numbers.extend(n)
        skipped.extend(s)
    return numbers, skipped


class Written:
    """A written number: value w, quantum q (one unit of the last written digit), unit."""

    def __init__(self, text: str):
        m = TOKEN_RE.fullmatch(text.strip())
        if not m:
            m = TOKEN_RE.search(text)
            if not m:
                raise LocatorError("unsupported", f"cannot read the number in {text!r}")
        self.text = text
        neg = (m.group("sign") in ("-", "−")) or (m.group("sign2") in ("-", "−"))
        self.signed = bool(m.group("sign") or m.group("sign2"))
        self.unit = "plain"
        self.scale = Decimal(1)
        self.suffix = ""
        self.korean = bool(m.group("kor"))
        self.integer_digits = None
        if self.korean:
            total, q = Decimal(0), Decimal(1)
            for g in KGROUP_RE.finditer(m.group("kor")):
                n = g.group("n").replace(",", "")
                mult = K_SMALL.get(g.group("s") or g.group("s2") or "", Decimal(1)) * K_BIG.get(g.group("b") or "", Decimal(1))
                dec = len(n.split(".")[1]) if "." in n else 0
                total += Decimal(n) * mult
                q = Decimal(10) ** -dec * mult
            self.value, self.q, self.decimals = total, q, 0
        else:
            n = m.group("num").replace(",", "")
            self.decimals = len(n.split(".")[1]) if "." in n else 0
            if m.group("scale") or m.group("sword"):
                key = m.group("scale") or m.group("sword").lower()
                self.scale = Decimal(10) ** SCALE[key]
                self.suffix = m.group(0)[m.end("num") - m.start():]
            elif m.group("pp"):
                self.unit, self.suffix = "pp", "%p"
            elif m.group("bp"):
                self.unit, self.suffix = "bp", "bp"
            elif m.group("pct"):
                self.unit, self.suffix = "percent", "%"
            elif m.group("mult"):
                self.unit, self.suffix = "multiple", m.group("mult")
            else:
                if self.decimals == 0:
                    self.integer_digits = n
            self.value = Decimal(n) * self.scale
            self.q = Decimal(10) ** -self.decimals * self.scale
        if neg:
            self.value = -self.value

    def hedge(self):
        """An integer ending in zeros after a hedge word: the zeros are not significant."""
        if self.integer_digits:
            zeros = len(self.integer_digits) - len(self.integer_digits.rstrip("0"))
            if zeros and zeros < len(self.integer_digits):
                self.q = Decimal(10) ** zeros

    def show(self, v: Decimal) -> str:
        """Format a recomputed value the way the number was written."""
        r = _round(v, self.q, ROUND_HALF_UP)
        if self.korean or self.q > self.scale:
            return _fmt(r, 0)
        return _fmt(r / self.scale, self.decimals) + self.suffix


def _round(v: Decimal, q: Decimal, mode) -> Decimal:
    return (v / q).quantize(Decimal(1), rounding=mode) * q


def _fmt(d: Decimal, decimals: int) -> str:
    s = f"{d.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP):,f}"
    return s


def _plain(d: Decimal) -> str:
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


# --------------------------------------------------------------------------- sources

_CACHE = {}


def _read_bytes(path: str) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError as e:
        raise StopError(f"cannot read {path}: {e.strerror or e}") from None


def _read_text(path: str) -> str:
    try:
        return _read_bytes(path).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise StopError(f"{path} is not valid UTF-8") from None


def _md_tables(text: str):
    tables, block = [], []

    def flush():
        if len(block) >= 2 and re.match(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$", block[1]):
            rows = [[c.strip() for c in re.split(r"(?<!\\)\|", ln.strip().strip("|"))] for ln in block]
            header = rows[0]
            body = [dict(zip(header, r + [""] * (len(header) - len(r)))) for r in rows[2:]]
            tables.append((header, body))
        block.clear()

    for ln in text.splitlines():
        if re.match(r"^\s*\|.*\|\s*$", ln):
            block.append(ln)
        else:
            flush()
    flush()
    return tables


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}


def _col_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch.upper()) - 64)
    return n


def _xlsx(path: str):
    """Return {sheet name: {(row, col): value}} with stored values. Formulas are not evaluated."""
    try:
        with zipfile.ZipFile(path) as z:
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            targets = {r.get("Id"): r.get("Target") for r in rels.findall("p:Relationship", _NS)}
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                    parts = [t.text or "" for t in si.findall("m:t", _NS)]
                    parts += [t.text or "" for t in si.findall("m:r/m:t", _NS)]
                    shared.append("".join(parts))
            sheets = {}
            for sh in wb.findall("m:sheets/m:sheet", _NS):
                target = targets[sh.get(f"{{{_NS['r']}}}id")]
                target = target.lstrip("/") if target.startswith("/") else "xl/" + target
                grid = {}
                root = ET.fromstring(z.read(target))
                for ri, row in enumerate(root.findall("m:sheetData/m:row", _NS), start=1):
                    r = int(row.get("r") or ri)
                    for ci, c in enumerate(row.findall("m:c", _NS), start=1):
                        ref = c.get("r")
                        col = _col_index(re.match(r"[A-Za-z]+", ref).group(0)) if ref else ci
                        t, v = c.get("t"), c.find("m:v", _NS)
                        if t == "inlineStr":
                            val = "".join(x.text or "" for x in c.findall("m:is/m:t", _NS)
                                          + c.findall("m:is/m:r/m:t", _NS))
                        elif v is None or v.text is None:
                            continue
                        elif t == "s":
                            val = shared[int(v.text)]
                        elif t in ("str", "e"):
                            val = v.text
                        elif t == "b":
                            val = "TRUE" if v.text == "1" else "FALSE"
                        else:
                            val = Decimal(v.text)
                        grid[(r, col)] = val
                sheets[sh.get("name")] = grid
            return sheets
    except OSError as e:
        raise StopError(f"cannot read {path}: {e.strerror or e}") from None
    except (zipfile.BadZipFile, KeyError, ET.ParseError, InvalidOperation, ValueError, IndexError, AttributeError) as e:
        raise StopError(f"{path} is not a readable .xlsx file ({type(e).__name__})") from None


def load_source(path: str):
    """Return (kind, data). Raises StopError if the file is missing, unreadable or corrupt."""
    key = os.path.abspath(path)
    if key in _CACHE:
        return _CACHE[key]
    ext = os.path.splitext(path)[1].lower()
    if ext in (".csv", ".tsv"):
        text = _read_text(path)
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t" if ext == ".tsv" else ","))
        except csv.Error as e:
            raise StopError(f"{path} is not a readable {ext[1:].upper()} file ({e})") from None
        if not rows or "\x00" in text:
            raise StopError(f"{path} is empty or not a text table")
        header = [h.strip() for h in rows[0]]
        body = [dict(zip(header, r + [""] * (len(header) - len(r)))) for r in rows[1:] if any(c.strip() for c in r)]
        out = ("table", (header, body))
    elif ext == ".json":
        try:
            out = ("json", json.loads(_read_text(path), parse_float=Decimal, parse_int=Decimal))
        except ValueError as e:
            raise StopError(f"{path} is not valid JSON ({e})") from None
    elif ext == ".md":
        out = ("md", _md_tables(_read_text(path)))
    elif ext == ".xlsx":
        out = ("xlsx", _xlsx(path))
    else:
        out = ("text", _read_text(path).splitlines())
    _CACHE[key] = out
    return out


def _key_equal(cell, want) -> bool:
    a, b = _cell_str(cell), str(want).strip()
    if a == b:
        return True
    num = re.compile(r"^-?\d+(?:\.\d+)?$")
    if num.match(a) and num.match(b):
        return Decimal(a) == Decimal(b)
    return False


def _cell_str(cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, Decimal):
        return _plain(cell)
    return str(cell).strip()


def to_number(cell) -> Decimal:
    if isinstance(cell, bool):
        raise LocatorError("cell_not_numeric", "the cell is true/false")
    if isinstance(cell, Decimal):
        return cell
    s = _cell_str(cell).strip("*_` ")
    if not s:
        raise LocatorError("cell_not_numeric", "the cell is empty")
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()").replace("−", "-").replace(",", "")
    s = re.sub(r"^(-?)(?:US\$|\$|₩|€|£|¥)", r"\1", s).rstrip("%").strip()
    if not re.fullmatch(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", s):
        raise LocatorError("cell_not_numeric", f"the cell holds {_cell_str(cell)!r}")
    d = Decimal(s)
    return -d if neg else d


def _json_pointer(doc, pointer: str):
    if pointer in ("", "/"):
        return doc
    if not pointer.startswith("/"):
        raise LocatorError("locator_no_match", f"pointer {pointer!r} must start with /")
    node = doc
    for part in pointer[1:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list):
            if not part.isdigit() or int(part) >= len(node):
                raise LocatorError("locator_no_match", f"pointer {pointer!r}: no item {part}")
            node = node[int(part)]
        elif isinstance(node, dict):
            if part not in node:
                raise LocatorError("locator_no_match", f"pointer {pointer!r}: no key {part!r}")
            node = node[part]
        else:
            raise LocatorError("locator_no_match", f"pointer {pointer!r} goes past a value")
    return node


def _not_the_cache(name: str) -> str:
    """The script's own cache of EDGAR and DART answers is read through edgar and dart locators only. As a
    plain file it would give any row and column, without the rules those locators apply."""
    if ".receipts" in re.split(r"[\\/]+", name):
        raise LocatorError("unsupported", "a file inside .receipts is the script's own cache: use an edgar or dart locator")
    return name


def _table(loc: dict, base: str):
    """Return (header, rows, label) for a locator that addresses a table."""
    if isinstance(loc, dict) and "edgar" in loc:
        raise LocatorError("unsupported", "an EDGAR locator is a single cell: list the facts under items")
    if isinstance(loc, dict) and "dart" in loc:
        raise LocatorError("unsupported", "a DART locator is a single cell: list the amounts under items")
    if not isinstance(loc, dict) or not isinstance(loc.get("file"), str):
        raise LocatorError("locator_no_match", "the locator has no file")
    name = _not_the_cache(loc["file"])
    kind, data = load_source(os.path.join(base, name))
    if kind == "table":
        return data[0], data[1], name
    if kind == "json":
        node = _json_pointer(data, loc.get("pointer", ""))
        if not isinstance(node, list) or not all(isinstance(x, dict) for x in node):
            raise LocatorError("locator_no_match", "the pointer does not lead to a list of objects")
        header = []
        for obj in node:
            for k in obj:
                if k not in header:
                    header.append(k)
        return header, node, f"{name} {loc.get('pointer', '')}".strip()
    if kind == "md":
        idx = loc.get("table", 1)
        if not isinstance(idx, int) or isinstance(idx, bool) or not 1 <= idx <= len(data):
            raise LocatorError("locator_no_match", f"{name} has {len(data)} table(s), asked for {idx!r}")
        return data[idx - 1][0], data[idx - 1][1], f"{name} table {idx}"
    if kind == "xlsx":
        sheet = loc.get("sheet")
        if sheet is None and len(data) == 1:
            sheet = next(iter(data))
        if sheet not in data:
            raise LocatorError("locator_no_match", f"{name} has no sheet {sheet!r}")
        grid = data[sheet]
        hr = loc.get("header_row", 1)
        if not isinstance(hr, int) or isinstance(hr, bool) or hr < 1:
            raise LocatorError("locator_no_match", "header_row must be a positive integer")
        cols = {c: _cell_str(v) for (r, c), v in grid.items() if r == hr and _cell_str(v)}
        header = [cols[c] for c in sorted(cols)]
        last = max((r for r, _ in grid), default=0)
        rows = []
        for r in range(hr + 1, last + 1):
            row = {cols[c]: grid.get((r, c)) for c in cols}
            if any(v not in (None, "") for v in row.values()):
                rows.append(row)
        return header, rows, f"{name} [{sheet}]"
    raise LocatorError("locator_no_match", f"{name} is plain text: use contains / nth")


def _filter(header, rows, cond: dict):
    if not isinstance(cond, dict):
        raise LocatorError("locator_no_match", "row / where must be an object")
    for k in cond:
        if k not in header:
            raise LocatorError("locator_no_match", f"no column {k!r}")
    return [r for r in rows if all(_key_equal(r.get(k), v) for k, v in cond.items())]


def _cond_label(cond: dict) -> str:
    return "[" + ", ".join(f"{k}={v}" for k, v in cond.items()) + "]"


def _multiplier(loc: dict) -> Decimal:
    if "multiplier" not in loc:
        return Decimal(1)
    try:
        mult = Decimal(str(loc["multiplier"]))
    except InvalidOperation:
        raise LocatorError("unsupported", "multiplier is not a number") from None
    if not mult.is_finite():
        raise LocatorError("unsupported", "multiplier is not a finite number")
    if mult != 0 and not Decimal("1e-30") <= abs(mult) <= Decimal("1e30"):
        raise LocatorError("unsupported", "multiplier is out of range (1e-30 to 1e30)")
    return mult


def resolve_cell(loc: dict, base: str):
    """One cell. Returns (value, description)."""
    if isinstance(loc, dict) and "edgar" in loc and "dart" in loc:
        raise LocatorError("locator_no_match", "a locator names one source: edgar or dart, not both")
    if isinstance(loc, dict) and "dart" in loc:
        return resolve_dart(loc, base)
    if isinstance(loc, dict) and "edgar" in loc:
        return resolve_edgar(loc, base)
    if not isinstance(loc, dict) or not isinstance(loc.get("file"), str):
        raise LocatorError("locator_no_match", "the locator has no file")
    name = _not_the_cache(loc["file"])
    kind, data = load_source(os.path.join(base, name))
    mult = _multiplier(loc)
    if kind == "text":
        want = loc.get("contains")
        if not isinstance(want, str) or not want:
            raise LocatorError("locator_no_match", "a text source needs contains")
        hits = [(i, ln) for i, ln in enumerate(data, start=1) if want in ln]
        if not hits:
            raise LocatorError("locator_no_match", f"no line of {name} contains {want!r}")
        if len(hits) > 1:
            raise LocatorError("locator_multiple", f"{len(hits)} lines of {name} contain {want!r}")
        nums, _ = scan_line(hits[0][1], hits[0][0])
        nth = loc.get("nth", 1)
        if not isinstance(nth, int) or not 1 <= nth <= len(nums):
            raise LocatorError("locator_no_match", f"line {hits[0][0]} of {name} has {len(nums)} number(s)")
        val = Written(nums[nth - 1].text).value
        label = f"{name} line {hits[0][0]} number {nth}"
    elif kind == "xlsx" and "cell" in loc:
        sheet = loc.get("sheet")
        if sheet is None and len(data) == 1:
            sheet = next(iter(data))
        if sheet not in data:
            raise LocatorError("locator_no_match", f"{name} has no sheet {sheet!r}")
        ref = re.fullmatch(r"\$?([A-Za-z]+)\$?(\d+)", str(loc["cell"]))
        if not ref or (int(ref.group(2)), _col_index(ref.group(1))) not in data[sheet]:
            raise LocatorError("locator_no_match", f"{name} [{sheet}] has no value at {loc['cell']!r}")
        val = to_number(data[sheet][(int(ref.group(2)), _col_index(ref.group(1)))])
        label = f"{name} [{sheet}] {str(loc['cell']).upper()}"
    elif kind == "json" and "row" not in loc and "column" not in loc:
        val = to_number(_json_pointer(data, loc.get("pointer", "")))
        label = f"{name} {loc.get('pointer', '')}"
    else:
        header, rows, where = _table(loc, base)
        col = loc.get("column")
        if col not in header:
            raise LocatorError("locator_no_match", f"{where} has no column {col!r}")
        cond = loc.get("row", {})
        hits = _filter(header, rows, cond)
        if not hits:
            raise LocatorError("locator_no_match", f"{where}: no row {_cond_label(cond)}")
        if len(hits) > 1:
            raise LocatorError("locator_multiple", f"{where}: {len(hits)} rows {_cond_label(cond)}")
        val = to_number(hits[0].get(col))
        label = f"{where} {_cond_label(cond)} {col}"
    desc = f"{label} = {_plain(val)}" + (f" x {_plain(mult)}" if mult != 1 else "")
    return val * mult, desc


def resolve_many(loc: dict, base: str):
    """Many cells of one column. Returns (values, description)."""
    header, rows, where = _table(loc, base)
    col = loc.get("column")
    if col not in header:
        raise LocatorError("locator_no_match", f"{where} has no column {col!r}")
    cond = loc.get("where", {})
    hits = _filter(header, rows, cond)
    mult = _multiplier(loc)
    vals = [to_number(r.get(col)) * mult for r in hits if _cell_str(r.get(col)) != ""]
    if not vals:
        raise LocatorError("locator_no_match", f"{where}: no rows {_cond_label(cond)} with a value in {col}")
    return vals, f"{where} {_cond_label(cond)} {col}: {len(vals)} cells"


def resolve_count(loc: dict, base: str):
    header, rows, where = _table(loc, base)
    cond = loc.get("where", {})
    hits = _filter(header, rows, cond)
    test = loc.get("test")
    label = f"{where} {_cond_label(cond)}"
    if test is not None:
        ops = {"==": lambda a, b: a == b, "!=": lambda a, b: a != b, ">": lambda a, b: a > b,
               ">=": lambda a, b: a >= b, "<": lambda a, b: a < b, "<=": lambda a, b: a <= b}
        if not isinstance(test, dict) or test.get("op") not in ops or test.get("column") not in header:
            raise LocatorError("locator_no_match", "test needs a known column and op")
        try:
            ref = Decimal(str(test.get("value")).replace(",", ""))
        except InvalidOperation:
            raise LocatorError("unsupported", "test value is not a number") from None
        kept = []
        for r in hits:
            if _cell_str(r.get(test["column"])) == "":
                continue
            if ops[test["op"]](to_number(r.get(test["column"])), ref):
                kept.append(r)
        hits = kept
        label += f" {test['column']} {test['op']} {test.get('value')}"
    return Decimal(len(hits)), f"{label}: {len(hits)} rows"


# --------------------------------------------------------------------------- SEC EDGAR (contract sections 2 and 8)

UA_ENV = "RECEIPTS_SEC_USER_AGENT"
EDGAR_FIELDS = ("edgar", "concept", "unit", "period", "accession", "version", "multiplier")
EDGAR_GAP = 0.2  # seconds between requests: at most 5 a second, the SEC allows 10
_EDGAR = {"cache": None, "refresh": False, "last": 0.0, "files": {}, "fetched": set(), "missing": set()}
DATE = r"\d{4}-\d{2}-\d{2}"


class _NotFound(Exception):
    pass


class _SameHostRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect to another host, or from https to http, is not followed, so the contact string and the DART key
    go nowhere but the address asked."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new.netloc.lower() != old.netloc.lower() or new.scheme.lower() != old.scheme.lower():
            return None  # urllib then reports the 3xx answer as an error, which stops the run
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_SameHostRedirects)


def edgar_setup(cache=None, refresh=False):
    _EDGAR.update(cache=cache, refresh=bool(refresh), files={}, fetched=set(), missing=set())


def _edgar_hosts():
    data = os.environ.get("RECEIPTS_EDGAR_DATA_URL", "").strip().rstrip("/") or "https://data.sec.gov"
    www = os.environ.get("RECEIPTS_EDGAR_WWW_URL", "").strip().rstrip("/") or "https://www.sec.gov"
    return data, www


def _edgar_cache_dir(base: str) -> str:
    return _EDGAR["cache"] or os.environ.get("RECEIPTS_EDGAR_CACHE", "").strip() or os.path.join(base, ".receipts", "edgar")


def _edgar_get(url: str) -> bytes:
    """One request to the SEC. Raises StopError when EDGAR cannot be read, _NotFound on HTTP 404."""
    agent = os.environ.get(UA_ENV, "").strip()
    if not agent:
        raise StopError(f"EDGAR data is needed and {UA_ENV} is not set. The SEC asks automated clients to say who "
                        f"they are: set {UA_ENV} to your name and e-mail address. Nothing was requested.")
    if not url.startswith(("https://", "http://")):
        raise StopError(f"not an http(s) address: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip",
                                               "Accept": "application/json"})
    for attempt in (1, 2):
        wait = EDGAR_GAP - (time.monotonic() - _EDGAR["last"])
        if wait > 0:
            time.sleep(wait)
        _EDGAR["last"] = time.monotonic()
        try:
            with _OPENER.open(req, timeout=30) as resp:
                body = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    body = gzip.decompress(body)
                return body
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise _NotFound() from None
            if e.code in (429, 500, 502, 503, 504) and attempt == 1:
                time.sleep(2)
                continue
            hint = f" (the SEC refuses clients it cannot identify: check {UA_ENV})" if e.code == 403 else ""
            raise StopError(f"EDGAR answered HTTP {e.code} for {url}{hint}") from None
        except (OSError, EOFError, ValueError, http.client.HTTPException, zlib.error) as e:  # no connection, timeout, broken body
            if attempt == 1:
                time.sleep(2)
                continue
            raise StopError(f"cannot read EDGAR at {url} ({type(e).__name__}: {getattr(e, 'reason', e)})") from None
    raise StopError(f"cannot read EDGAR at {url}")


def _edgar_file(rel: str, url: str, base: str, check):
    """A cached EDGAR response as parsed JSON. Fetched when it is not in the cache, or once per run with --refresh."""
    path = os.path.join(_edgar_cache_dir(base), *rel.split("/"))
    key = os.path.abspath(path)
    if key in _EDGAR["missing"]:
        raise _NotFound()
    if (_EDGAR["refresh"] and key not in _EDGAR["fetched"]) or not os.path.exists(path):
        try:
            body = _edgar_get(url)
        except _NotFound:
            _EDGAR["missing"].add(key)
            raise
        try:
            doc = json.loads(body.decode("utf-8-sig"), parse_float=Decimal, parse_int=Decimal)
        except ValueError:
            raise StopError(f"EDGAR sent something that is not JSON for {url}") from None
        if not check(doc):
            raise StopError(f"EDGAR sent an unexpected answer for {url}")
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".part", "wb") as f:
                f.write(body)
            os.replace(path + ".part", path)
        except OSError as e:
            raise StopError(f"cannot write the EDGAR cache {path}: {e.strerror or e}") from None
        _EDGAR["fetched"].add(key)
        _CACHE[key] = doc
        _edgar_dates(base, {rel: time.strftime("%Y-%m-%d", time.gmtime())})
    if key not in _CACHE:
        try:
            doc = json.loads(_read_text(path), parse_float=Decimal, parse_int=Decimal)
        except ValueError:
            raise StopError(f"the cached EDGAR file {path} is not valid JSON. Delete it or run with --refresh.") from None
        if not check(doc):
            raise StopError(f"the cached EDGAR file {path} is not what EDGAR sends. Delete it or run with --refresh.")
        _CACHE[key] = doc
    noted = _edgar_dates(base).get(rel)
    try:
        _EDGAR["files"][rel] = noted or time.strftime("%Y-%m-%d", time.gmtime(os.path.getmtime(path)))
    except OSError:
        _EDGAR["files"][rel] = ""
    return _CACHE[key]


def _edgar_dates(base: str, add: dict = None) -> dict:
    return _dates_file(_edgar_cache_dir(base), add)


def _is_date(text: str) -> bool:
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return False
    try:
        time.strptime(text, "%Y-%m-%d")
    except ValueError:
        return False
    return True


def _dates_file(folder: str, add: dict = None) -> dict:
    """Fetch dates by cached file, kept in <cache>/fetched.json. A file without an entry shows its modification date."""
    path = os.path.join(folder, "fetched.json")
    try:
        with open(path, encoding="utf-8") as f:
            dates = json.load(f)
        dates = {k: v for k, v in dates.items() if isinstance(v, str) and _is_date(v)}
    except (OSError, ValueError, AttributeError):
        dates = {}
    if add:
        dates.update(add)
        try:
            with open(path + ".part", "w", encoding="utf-8", newline="\n") as f:
                json.dump(dates, f, indent=1, sort_keys=True)
            os.replace(path + ".part", path)
        except OSError:
            pass  # the modification date still tells when the file was fetched
    return dates


def _edgar_cik(ident, base: str):
    """A ticker or a CIK -> (cik, how the locator named it)."""
    if isinstance(ident, bool) or not isinstance(ident, (str, int)):
        raise LocatorError("locator_no_match", "edgar must be a ticker or a CIK")
    text = str(ident).strip()
    m = re.fullmatch(r"(?i)(?:CIK)?\s*(\d{1,10})", text)
    if m:
        return int(m.group(1)), ""
    if not text:
        raise LocatorError("locator_no_match", "edgar must be a ticker or a CIK")
    data, www = _edgar_hosts()
    try:
        listing = _edgar_file("company_tickers.json", f"{www}/files/company_tickers.json", base,
                              lambda d: isinstance(d, dict) and all(isinstance(v, dict) for v in d.values()))
    except _NotFound:
        raise StopError("the SEC's ticker list was not found (HTTP 404)") from None
    want = text.upper().replace(".", "-")
    for row in listing.values():
        if str(row.get("ticker", "")).upper() == want and row.get("cik_str") is not None:
            return int(row["cik_str"]), want
    raise LocatorError("locator_no_match", f"{text!r} is not in the SEC's ticker list")


def _edgar_facts(cik: int, base: str) -> dict:
    data, www = _edgar_hosts()
    rel = f"companyfacts/CIK{cik:010d}.json"
    try:
        return _edgar_file(rel, f"{data}/api/xbrl/companyfacts/CIK{cik:010d}.json", base,
                           lambda d: isinstance(d, dict) and isinstance(d.get("facts"), dict))
    except _NotFound:
        raise LocatorError("locator_no_match", f"EDGAR has no facts for CIK {cik}") from None


def _edgar_period(text):
    """'2026-09-26' -> (None, end); '2025-09-28..2026-09-26' -> (start, end)."""
    m = re.fullmatch(rf"({DATE})(?:\.\.({DATE}))?", text.strip()) if isinstance(text, str) else None
    if not m:
        raise LocatorError("locator_no_match", "period must be YYYY-MM-DD or YYYY-MM-DD..YYYY-MM-DD")
    return (m.group(1), m.group(2)) if m.group(2) else (None, m.group(1))


def _edgar_filing(r: dict) -> str:
    return f"{r.get('form', '?')} {r.get('accn', '?')}, filed {r.get('filed', '?')}"


def _edgar_concept(facts: dict, concept, unit):
    """Return (unit name, fact rows) of one concept."""
    if not isinstance(concept, str) or ":" not in concept:
        raise LocatorError("locator_no_match", "concept must be written taxonomy:Tag, for example us-gaap:Assets")
    tax, tag = concept.split(":", 1)
    group = facts["facts"].get(tax)
    node = group.get(tag) if isinstance(group, dict) else None
    units = node.get("units") if isinstance(node, dict) else None
    if not isinstance(units, dict) or not units:
        raise LocatorError("locator_no_match", f"the company has not reported {concept}")
    if unit is None:
        if len(units) > 1:
            raise LocatorError("locator_multiple", f"{concept} is reported in {', '.join(sorted(units))}: add unit")
        name = next(iter(units))
    else:
        hits = [u for u in units if u.lower() == str(unit).strip().lower()]
        if not hits:
            raise LocatorError("locator_no_match", f"{concept} is reported in {', '.join(sorted(units))}, not {unit}")
        name = hits[0]
    rows = units[name]
    return name, [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def resolve_edgar(loc: dict, base: str):
    """One fact a company reported to the SEC. Returns (value, description)."""
    if "where" in loc or "rows" in loc:
        raise LocatorError("unsupported", "an EDGAR locator is a single cell: list the facts under items")
    extra = sorted(str(k) for k in loc if k not in EDGAR_FIELDS)
    if extra:
        # A field the script does not know is not skipped: a misspelled accession would drop the pin without a word.
        raise LocatorError("locator_no_match", f"an EDGAR locator has no field {extra[0]!r}: the fields are "
                                               + ", ".join(EDGAR_FIELDS))
    mult = _multiplier(loc)
    start, end = _edgar_period(loc.get("period"))
    accession = loc.get("accession")
    if accession is not None:
        accession = str(accession).replace("-", "").strip()
        if not re.fullmatch(r"\d{18}", accession):
            raise LocatorError("locator_no_match", "accession must look like 0000320193-26-000026")
    version = loc.get("version")
    if version not in (None, "first", "latest"):
        raise LocatorError("locator_no_match", "version must be first or latest")
    cik, ticker = _edgar_cik(loc.get("edgar"), base)
    facts = _edgar_facts(cik, base)
    name = str(facts.get("entityName") or "").strip()
    who = f"{ticker} ({name}, CIK {cik})" if ticker else f"CIK {cik}" + (f" ({name})" if name else "")
    concept = loc.get("concept")
    unit, rows = _edgar_concept(facts, concept, loc.get("unit"))
    period = f"{start}..{end}" if start else end
    if start is None or start == end:
        # One date, or a range of one day. The SEC's API stores a one-day period under a single date,
        # so both ways of writing it name the same fact.
        rows = [r for r in rows if r.get("end") == end and r.get("start") in (None, end)]
    else:
        rows = [r for r in rows if r.get("end") == end and r.get("start") == start]
    if not rows:
        raise LocatorError("locator_no_match", f"EDGAR has no {concept} in {unit} for {period} ({who})")
    if accession:
        rows = [r for r in rows if str(r.get("accn", "")).replace("-", "") == accession]
        if not rows:
            raise LocatorError("locator_no_match", f"that filing does not report {concept} for {period}")
    everywhere = len({to_number(r.get("val")) for r in rows})
    note = ""
    if everywhere > 1 and version and not accession:
        dates = sorted(str(r.get("filed", "")) for r in rows)
        pick = dates[0] if version == "first" else dates[-1]
        rows = [r for r in rows if str(r.get("filed", "")) == pick]
        note = f"; {version} report, other filings give another value"
    values = {}
    for r in rows:
        values.setdefault(to_number(r.get("val")), []).append(r)
    if len(values) > 1:
        shown = "; ".join(f"{_plain(v)} ({_edgar_filing(max(rs, key=lambda r: str(r.get('filed', ''))))})"
                          for v, rs in list(values.items())[:4])
        more = f"; and {len(values) - 4} more" if len(values) > 4 else ""
        raise LocatorError("edgar_versions_differ",
                           f"filings give {len(values)} values for {concept} {period}: {shown}{more}. "
                           "Pin one with accession, or choose version first or latest.")
    val, same = next(iter(values.items()))
    last = max(same, key=lambda r: str(r.get("filed", "")))
    if not note and len(same) > 1:
        note = f"; same in {len(same)} filings"
    desc = f"EDGAR {who} {concept} [{period}] {unit} = {_plain(val)}" + (f" x {_plain(mult)}" if mult != 1 else "")
    return val * mult, f"{desc} ({_edgar_filing(last)}{note})"


def edgar_lookup(what: str, ident: str, base: str, concept=None, match=None, unit=None, since=None, until=None,
                 limit=60) -> dict:
    """The three look-up commands: company, concepts, facts."""
    try:
        cik, ticker = _edgar_cik(ident, base)
        facts = _edgar_facts(cik, base)
        out = {"cik": cik, "name": facts.get("entityName"), "fetched": _EDGAR["files"].get(f"companyfacts/CIK{cik:010d}.json")}
        if ticker:
            out["ticker"] = ticker
        if what == "concepts":
            found = []
            for tax, group in sorted(facts["facts"].items()):
                for tag, node in sorted(group.items()) if isinstance(group, dict) else []:
                    if not isinstance(node, dict) or not isinstance(node.get("units"), dict):
                        continue
                    label = str(node.get("label") or "")
                    if match and match.lower() not in tag.lower() and match.lower() not in label.lower():
                        continue
                    units = node.get("units") or {}
                    rows = [r for rs in units.values() for r in rs]
                    found.append({"concept": f"{tax}:{tag}", "label": label, "units": sorted(units),
                                  "facts": len(rows), "latest_end": max((str(r.get("end", "")) for r in rows), default="")})
            out.update(matched=len(found), concepts=found[:limit] if limit else found)
        elif what == "facts":
            name, rows = _edgar_concept(facts, concept, unit)
            rows = [r for r in rows if (not since or str(r.get("end", "")) >= since)
                    and (not until or str(r.get("end", "")) <= until)]
            seen = {}
            for r in rows:
                seen.setdefault((r.get("start"), r.get("end")), set()).add(_cell_str(r.get("val")))
            out.update(concept=concept, unit=name, facts=[
                {"period": f"{r['start']}..{r.get('end')}" if r.get("start") else r.get("end"),
                 "value": _cell_str(r.get("val")), "form": r.get("form"), "accession": r.get("accn"),
                 "filed": r.get("filed"), "filings_differ": len(seen[(r.get("start"), r.get("end"))]) > 1}
                for r in sorted(rows, key=lambda r: (str(r.get("end", "")), str(r.get("start", "")), str(r.get("filed", ""))))])
        return out
    except LocatorError as e:
        raise StopError(e.detail or e.reason) from None


# --------------------------------------------------------------------------- DART (contract sections 2 and 9)

DART_KEY_ENV = "RECEIPTS_DART_KEY"
DART_HOME = "https://opendart.fss.or.kr"
DART_GAP = 0.2  # seconds between requests: at most 5 a second
DART_MAX_BYTES = 64 * 1024 * 1024  # DART's largest answer is a few megabytes; a body beyond this is refused
DART_REPORTS = {"q1": "11013", "half": "11012", "q3": "11014", "annual": "11011"}
DART_STATEMENTS = ("BS", "IS", "CIS", "CF")
# Each amount column and the field in which DART names its period.
DART_COLUMNS = {"thstrm_amount": "thstrm_nm", "thstrm_add_amount": "thstrm_nm", "frmtrm_amount": "frmtrm_nm",
                "frmtrm_q_amount": "frmtrm_q_nm", "frmtrm_add_amount": "frmtrm_q_nm", "bfefrmtrm_amount": "bfefrmtrm_nm"}
DART_FIELDS = ("dart", "year", "report", "fs", "statement", "account", "name", "column", "rcept_no", "multiplier")
DART_NO_CODE = "-표준계정코드 미사용-"  # what DART writes in account_id for a row without a standard code
# DART's status codes in the script's own words. The message DART sends with a status is text from a server
# and is never shown.
DART_STATUS = {"010": "the key is not registered", "011": "the key cannot be used",
               "012": "this address is not allowed to use the key", "014": "DART has no such file",
               "020": "the request limit is exceeded", "021": "too many companies in one request",
               "100": "a field has a value DART does not accept", "101": "DART refused the access",
               "800": "DART is under maintenance", "900": "DART reports an undefined error",
               "901": "the account behind the key has expired"}
_DART = {"cache": None, "refresh": False, "last": 0.0, "files": {}, "fetched": set()}


def _dart_holds(report: str, statement: str, column: str) -> str:
    """What a column holds, in the words of the contract's table (section 2). '' when the table has no entry."""
    if report == "annual":
        table = ({"thstrm_amount": "the year end", "frmtrm_amount": "the previous year end",
                  "bfefrmtrm_amount": "the year end two years back"} if statement == "BS" else
                 {"thstrm_amount": "the year", "frmtrm_amount": "the previous year",
                  "bfefrmtrm_amount": "the year two years back"})
    elif statement == "BS":
        table = {"thstrm_amount": "the period end", "frmtrm_amount": "the end of the previous business year"}
    elif statement == "CF":
        table = {"thstrm_amount": "from the start of the business year to the period end",
                 "frmtrm_amount": "the same period a year earlier"}
    else:
        table = {"thstrm_amount": "the three months",
                 "thstrm_add_amount": "from the start of the business year to the period end",
                 "frmtrm_q_amount": "the same three months a year earlier",
                 "frmtrm_add_amount": "the same cumulative period a year earlier"}
    return table.get(column, "")


def dart_setup(cache=None, refresh=False):
    _DART.update(cache=cache, refresh=bool(refresh), files={}, fetched=set())


def _dart_home() -> str:
    return os.environ.get("RECEIPTS_DART_URL", "").strip().rstrip("/") or DART_HOME


def _dart_cache_dir(base: str) -> str:
    return _DART["cache"] or os.environ.get("RECEIPTS_DART_CACHE", "").strip() or os.path.join(base, ".receipts", "dart")


def _key_forms() -> list:
    """The DART key as it may appear in text: as given, and as it is written inside an address."""
    key = os.environ.get(DART_KEY_ENV, "").strip()
    if not key:
        return []
    forms = {key, urllib.parse.quote(key, safe=""), urllib.parse.quote_plus(key), urllib.parse.quote(key)}
    return sorted(forms, key=len, reverse=True)


def _no_key(text) -> str:
    """A message with the DART key taken out, in case some error text ever carried it."""
    text = str(text)
    for form in _key_forms():
        text = text.replace(form, "[key]")
    return text


def _dart_get(endpoint: str, params: dict) -> bytes:
    """One request to OpenDART. The address carries the key, so no message from here shows the address or an
    error text that could repeat it: only the endpoint and the kind of error."""
    key = os.environ.get(DART_KEY_ENV, "").strip()
    if not key:
        raise StopError(f"DART data is needed and {DART_KEY_ENV} is not set. DART gives every user a free key at "
                        f"opendart.fss.or.kr: set {DART_KEY_ENV} to yours. Nothing was requested.")
    home = _dart_home()
    if not home.startswith(("https://", "http://")):
        raise StopError("RECEIPTS_DART_URL is not an http(s) address")
    try:
        req = urllib.request.Request(f"{home}/api/{endpoint}?" + urllib.parse.urlencode({"crtfc_key": key, **params}),
                                     headers={"Accept-Encoding": "gzip"})
    except Exception as e:
        raise StopError(f"cannot build the DART request for {endpoint} ({type(e).__name__})") from None
    for attempt in (1, 2):
        wait = DART_GAP - (time.monotonic() - _DART["last"])
        if wait > 0:
            time.sleep(wait)
        _DART["last"] = time.monotonic()
        try:
            with _OPENER.open(req, timeout=60) as resp:
                body = resp.read(DART_MAX_BYTES + 1)
                announced = resp.headers.get("Content-Length") or ""
                if re.fullmatch(r"[0-9]+", announced) and len(body) < min(int(announced), DART_MAX_BYTES + 1):
                    raise EOFError("the body ended early")
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" and len(body) <= DART_MAX_BYTES:
                    unpack = zlib.decompressobj(16 + zlib.MAX_WBITS)
                    body = unpack.decompress(body, DART_MAX_BYTES + 1)
                    if not unpack.eof and len(body) <= DART_MAX_BYTES:
                        raise EOFError("the gzip stream ended early")
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (429, 500, 502, 503, 504) and attempt == 1:
                time.sleep(2)
                continue
            raise StopError(f"DART answered HTTP {e.code} for {endpoint}") from None
        except Exception as e:  # no connection, timeout, broken body
            if attempt == 1:
                time.sleep(2)
                continue
            why = type(e).__name__
            if isinstance(getattr(e, "reason", None), BaseException):
                why += f": {type(e.reason).__name__}"
            raise StopError(f"cannot read DART ({endpoint}: {why})") from None
        if len(body) > DART_MAX_BYTES:
            raise StopError(f"DART sent more than {DART_MAX_BYTES // (1024 * 1024)} MB for {endpoint}. Nothing was used.")
        return body
    raise StopError(f"cannot read DART ({endpoint})")


def _dart_stop_status(status, endpoint: str):
    """Any status but 000 and 013 stops the run. Only a three-digit code and the script's own words are shown."""
    code = status if isinstance(status, str) and re.fullmatch(r"[0-9]{3}", status) else None
    raise StopError((f"DART answered status {code} for {endpoint}" if code else
                     f"DART answered with a status that is not a three-digit code for {endpoint}") +
                    (f": {DART_STATUS[code]}" if code in DART_STATUS else "") +
                    ". Only 000 (data) and 013 (nothing for the request) are answers the check can use.")


def _dart_companies_in(body: bytes):
    """The company code file (a zip holding one XML file) -> [(company code, name, stock code, English name)].
    None when the bytes are not that file, or when a company in it cannot be read."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".xml")]
            if names and zf.getinfo(names[0]).file_size > 8 * DART_MAX_BYTES:
                return None   # DART's file unpacks to about 30 MB
            text = zf.read(names[0]).decode("utf-8-sig") if names else ""
    except (zipfile.BadZipFile, OSError, ValueError, KeyError, IndexError, zlib.error, EOFError):
        return None
    blocks = text.count("<list>")
    # The fields in the order DART writes them. One pass over the file, which holds about 120,000 companies.
    out = [(c, _unescape(n).strip(), s.strip().upper(), _unescape(e).strip()) for c, n, e, s in re.findall(
        r"<corp_code>\s*([0-9]{8})\s*</corp_code>\s*<corp_name>([^<]*)</corp_name>\s*"
        r"(?:<corp_eng_name>([^<]*)</corp_eng_name>\s*)?<stock_code>([^<]*)</stock_code>", text)]
    if len(out) != blocks:  # another order or form of the fields: read each company's block on its own
        out = []
        for block in re.findall(r"<list>(.*?)</list>", text, re.S):
            got = dict(re.findall(r"<(corp_code|corp_name|corp_eng_name|stock_code)>([^<]*)</\1>", block))
            code = got.get("corp_code", "").strip()
            if not re.fullmatch(r"[0-9]{8}", code):
                return None
            if any(f"<{tag}" in block and tag not in got for tag in ("corp_name", "stock_code")):
                return None   # a name or a stock code written in a form this does not read
            out.append((code, _unescape(got.get("corp_name", "")).strip(), got.get("stock_code", "").strip().upper(),
                        _unescape(got.get("corp_eng_name", "")).strip()))
    return out if out and len(out) == blocks else None


def _unescape(text: str) -> str:
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        text = text.replace(a, b)
    return text


def _dart_origin(folder: str, add: dict = None, drop: str = None) -> dict:
    """Which cached files were fetched from another address than DART's, kept in <cache>/origin.json."""
    path = os.path.join(folder, "origin.json")
    try:
        with open(path, encoding="utf-8") as f:
            origin = json.load(f)
        origin = {k: v for k, v in origin.items() if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        origin = {}
    if add or (drop and drop in origin):
        origin.update(add or {})
        if drop:
            origin.pop(drop, None)
        try:
            if origin:
                with open(path + ".part", "w", encoding="utf-8", newline="\n") as f:
                    json.dump(origin, f, indent=1, sort_keys=True)
                os.replace(path + ".part", path)
            else:
                os.remove(path)   # the file exists only while some cached file came from another address
        except OSError as e:
            raise StopError(f"cannot write the DART cache {path}: {e.strerror or e}") from None
    return origin


def _dart_file(rel: str, endpoint: str, params: dict, base: str, parse):
    """A cached DART response, parsed. Fetched when it is not in the cache, or once per run with --refresh.
    `parse(body)` returns the parsed answer, or None when the bytes are not what DART sends for this endpoint."""
    folder = _dart_cache_dir(base)
    path = os.path.join(folder, *rel.split("/"))
    key = ("dart", os.path.abspath(path))   # source files are cached under their bare path, in another shape
    if (_DART["refresh"] and key not in _DART["fetched"]) or not os.path.exists(path):
        body = _dart_get(endpoint, params)
        if any(form.encode("utf-8") in body for form in _key_forms()):
            raise StopError(f"DART's answer for {endpoint} repeats the key. It was not used and not cached.")
        doc = parse(body)
        if doc is None:
            status = re.search(rb'"?status"?\s*[>:]\s*"?([0-9]{3})', body[:400])
            if status and status.group(1) not in (b"000", b"013"):
                _dart_stop_status(status.group(1).decode(), endpoint)
            raise StopError(f"DART sent an unexpected answer for {endpoint}")
        home = _dart_home()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            # First the note on where the file comes from, then the file: a file from another address
            # is never in the cache without its note.
            if home != DART_HOME:
                _dart_origin(folder, add={rel: home})
            else:
                _dart_origin(folder, drop=rel)
            with open(path + ".part", "wb") as f:
                f.write(body)
            os.replace(path + ".part", path)
        except OSError as e:
            raise StopError(f"cannot write the DART cache {path}: {e.strerror or e}") from None
        _DART["fetched"].add(key)
        _CACHE[key] = doc
        _dates_file(folder, {rel: time.strftime("%Y-%m-%d", time.gmtime())})
    if key not in _CACHE:
        try:
            with open(path, "rb") as f:
                doc = parse(f.read())
        except OSError as e:
            raise StopError(f"cannot read the cached DART file {path}: {e.strerror or e}") from None
        except StopError as e:
            raise StopError(f"the cached DART file {path} cannot be used ({e}) Delete it or run with --refresh.") from None
        if doc is None:
            raise StopError(f"the cached DART file {path} is not what DART sends. Delete it or run with --refresh.")
        _CACHE[key] = doc
    noted = _dates_file(folder).get(rel)
    try:
        fetched = noted or time.strftime("%Y-%m-%d", time.gmtime(os.path.getmtime(path)))
    except OSError:
        fetched = ""
    info = _DART["files"].setdefault(rel, {})
    info["fetched"] = fetched
    address = _dart_origin(folder).get(rel)
    if address:
        info["address"] = address
    return _CACHE[key]


def _dart_statements(corp: str, year: int, code: str, fs: str, base: str) -> dict:
    endpoint = "fnlttSinglAcntAll.json"
    rel = f"fnlttSinglAcntAll/{corp}_{year}_{code}_{fs}.json"

    def parse(body):
        try:
            doc = json.loads(body.decode("utf-8-sig"))
        except ValueError:
            return None
        if not isinstance(doc, dict):
            return None
        status = doc.get("status")
        if status == "013":
            return {"status": "013"}
        if status != "000":
            if isinstance(status, str):
                _dart_stop_status(status, endpoint)
            return None
        rows = doc.get("list")
        if not isinstance(rows, list) or not rows:
            return None
        for r in rows:
            if not isinstance(r, dict) or not isinstance(r.get("rcept_no"), str) \
                    or not re.fullmatch(r"[0-9]{14}", r["rcept_no"]) or not isinstance(r.get("sj_div"), str):
                return None
            if (r.get("corp_code"), r.get("bsns_year"), r.get("reprt_code")) != (corp, str(year), code):
                # The rows say which report they belong to. An answer for another one is never used.
                raise StopError(f"the DART answer for {rel} holds rows of another company, year or report. "
                                "Nothing was used.")
        return {"status": "000", "list": rows}

    doc = _dart_file(rel, endpoint, {"corp_code": corp, "bsns_year": str(year), "reprt_code": code, "fs_div": fs},
                     base, parse)
    numbers = sorted({r["rcept_no"] for r in doc.get("list") or []})
    if numbers:
        _DART["files"][rel]["rcept_no"] = ", ".join(numbers)
    return doc


def _dart_companies(base: str):
    return _dart_file("corpCode.zip", "corpCode.xml", {}, base, _dart_companies_in)


def _dart_company(ident, base: str):
    """A stock code or a company code -> (company code, how the receipt names the company)."""
    text = ident.strip() if isinstance(ident, str) else ""
    if re.fullmatch(r"[0-9]{8}", text):
        return text, text
    if not re.fullmatch(r"[0-9A-Za-z]{6}", text):
        raise LocatorError("locator_no_match", "dart must be a stock code (6 characters) or a DART company code "
                                               "(8 digits), written as a string")
    hits = [c for c in _dart_companies(base) if c[2] == text.upper()]
    if not hits:
        raise LocatorError("locator_no_match", f"no company in DART's code file has the stock code {text}")
    if len(hits) > 1:
        raise LocatorError("locator_multiple", f"{len(hits)} companies in DART's code file have the stock code {text}: "
                                               "use the company code")
    return hits[0][0], f"{hits[0][0]} ({hits[0][1]}, {hits[0][2]})"


def _dart_report_fields(loc: dict):
    """year, report, fs of a locator, checked. Returns (year, report word, DART report code, fs)."""
    year = loc.get("year")
    if isinstance(year, bool) or not isinstance(year, (int, str)) or not re.fullmatch(r"[0-9]{4}", str(year).strip()):
        raise LocatorError("locator_no_match", "year must be the business year, four digits")
    year = int(str(year).strip())
    if year < 2015:
        raise LocatorError("locator_no_match", "DART's API has statements from business year 2015")
    report = loc.get("report").strip().lower() if isinstance(loc.get("report"), str) else None
    if report not in DART_REPORTS:
        raise LocatorError("locator_no_match", "report must be q1, half, q3 or annual")
    fs = loc.get("fs").strip().upper() if isinstance(loc.get("fs"), str) else None
    if fs not in ("CFS", "OFS"):
        raise LocatorError("locator_no_match", "fs must be CFS (consolidated) or OFS (separate)")
    return year, report, DART_REPORTS[report], fs


def _dart_usable(report: str, statement: str, column: str):
    """Refuse a column the contract gives no meaning in this report and statement."""
    if report != "annual" and statement == "CF" and column == "frmtrm_q_amount":
        raise LocatorError("unsupported", "in an interim cash flow statement DART fills frmtrm_q_amount with the three "
                                          "months in some rows and the cumulative period in others: use frmtrm_amount")
    if not _dart_holds(report, statement, column):
        raise LocatorError("locator_no_match", f"the contract's table gives {column} no meaning in the {statement} of "
                                               f"{'an annual' if report == 'annual' else 'an interim'} report")


def _dart_text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def resolve_dart(loc: dict, base: str):
    """One amount in the statements of a report filed with DART. Returns (value, description)."""
    if "where" in loc or "rows" in loc:
        raise LocatorError("unsupported", "a DART locator is a single cell: list the amounts under items")
    extra = sorted(str(k) for k in loc if k not in DART_FIELDS)
    if extra:
        # A field the script does not know is not skipped: a misspelled rcept_no would drop the pin without a word.
        raise LocatorError("locator_no_match", f"a DART locator has no field {extra[0]!r}: the fields are "
                                               + ", ".join(DART_FIELDS))
    mult = _multiplier(loc)
    year, report, code, fs = _dart_report_fields(loc)
    statement = loc.get("statement").strip().upper() if isinstance(loc.get("statement"), str) else None
    if statement == "SCE":
        raise LocatorError("unsupported", "the statement of changes in equity (SCE) is not covered in this version")
    if statement not in DART_STATEMENTS:
        raise LocatorError("locator_no_match", "statement must be BS, IS, CIS or CF")
    account, name = loc.get("account"), loc.get("name")
    for field, value in (("account", account), ("name", name)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise LocatorError("locator_no_match", f"{field} must be text")
    if account is None and name is None:
        raise LocatorError("locator_no_match", "a DART locator needs account or name")
    account, name = (account.strip() if account else None), (name.strip() if name else None)
    column = loc.get("column")
    if not isinstance(column, str) or column not in DART_COLUMNS:
        raise LocatorError("locator_no_match", "column must be one of " + ", ".join(DART_COLUMNS))
    _dart_usable(report, statement, column)
    pin = loc.get("rcept_no")
    if pin is not None:
        pin = str(pin).strip() if isinstance(pin, (str, int)) and not isinstance(pin, bool) else ""
        if not re.fullmatch(r"[0-9]{14}", pin):
            raise LocatorError("locator_no_match", "rcept_no must be the receipt number, 14 digits")
    corp, who = _dart_company(loc.get("dart"), base)
    doc = _dart_statements(corp, year, code, fs, base)
    what = f"{who} {year} {report} {fs}"
    if doc["status"] == "013":
        raise LocatorError("locator_no_match", f"DART has no statements for {what} (as fetched; --refresh asks again)")
    rows = doc["list"]
    served = sorted({r["rcept_no"] for r in rows})
    if pin and pin not in served:
        raise LocatorError("dart_receipt_differs",
                           f"DART serves {what} under receipt number {', '.join(served)}, not {pin}. "
                           "Its API holds only the latest version of a report.")
    if not pin and len(served) > 1:
        raise LocatorError("dart_receipt_differs",
                           f"DART's answer for {what} carries {len(served)} receipt numbers ({', '.join(served)}). "
                           "Name one with rcept_no.")
    hits = [r for r in rows if r["sj_div"].strip().upper() == statement
            and (account is None or (account != DART_NO_CODE and _dart_text(r.get("account_id")) == account))
            and (name is None or _dart_text(r.get("account_nm")) == name)
            and (not pin or r["rcept_no"] == pin)]
    asked = " ".join(x for x in (account, name) if x)
    if not hits:
        raise LocatorError("locator_no_match", f"{what} {statement} has no row {asked}")
    if len(hits) > 1:
        raise LocatorError("locator_multiple", f"{what} {statement} has {len(hits)} rows {asked}")
    row = hits[0]
    if _cell_str(row.get(column)) == "":
        raise LocatorError("locator_no_match", f"the row {asked} of {what} {statement} has no {column}")
    val = to_number(row.get(column))
    row_id = _dart_text(row.get("account_id"))
    label = " ".join(x for x in ("" if row_id == DART_NO_CODE else row_id, _dart_text(row.get("account_nm"))) if x)
    period = ", ".join(x for x in (_dart_text(row.get(DART_COLUMNS[column])), _dart_holds(report, statement, column)) if x)
    desc = (f"DART {what} {statement} {label} {column}" + (f" [{period}]" if period else "") +
            f" = {_plain(val)} {_dart_text(row.get('currency'))}".rstrip() +
            (f" x {_plain(mult)}" if mult != 1 else ""))
    return val * mult, f"{desc} (receipt number {row['rcept_no']})"


def dart_lookup(what: str, ident: str, base: str, year=None, report=None, fs=None, statement=None, match=None,
                limit=60) -> dict:
    """The two look-up commands: company, accounts. Neither prints an amount: a plan is written from what a row
    and a column mean, not from their values."""
    if not isinstance(limit, int) or limit < 0:
        raise StopError("--limit must be 0 (all) or a positive number")
    try:
        if what == "company":
            text = str(ident).strip()
            everyone = _dart_companies(base)
            if re.fullmatch(r"[0-9]{8}", text):
                found = [c for c in everyone if c[0] == text]
            elif re.fullmatch(r"[0-9A-Za-z]{6}", text) and any(c[2] == text.upper() for c in everyone):
                found = [c for c in everyone if c[2] == text.upper()]
            else:
                found = sorted((c for c in everyone if text and (text.lower() in c[1].lower() or text.lower() in c[3].lower())),
                               key=lambda c: (not c[2], c[1], c[0]))
            if not found:
                raise StopError(f"no company in DART's code file matches {text!r}")
            return {"query": text, "fetched": _DART["files"].get("corpCode.zip", {}).get("fetched"), "matched": len(found),
                    "companies": [{"corp_code": c[0], "name": c[1], "name_en": c[3] or None, "stock_code": c[2] or None}
                                  for c in (found[:limit] if limit else found)]}
        year, word, code, fs = _dart_report_fields({"year": year, "report": report, "fs": fs})
        want = statement.strip().upper() if statement else None
        if want and want not in DART_STATEMENTS:
            raise StopError("statement must be BS, IS, CIS or CF")
        corp, who = _dart_company(ident, base)
        doc = _dart_statements(corp, year, code, fs, base)
        if doc["status"] == "013":
            raise StopError(f"DART has no statements for {who} {year} {word} {fs}")
        rows, left_out = [], 0
        for r in doc["list"]:
            sj = r["sj_div"].strip().upper()
            if sj not in DART_STATEMENTS:
                left_out += 1
                continue
            row_id, row_nm = _dart_text(r.get("account_id")), _dart_text(r.get("account_nm"))
            if (want and sj != want) or (match and match.lower() not in row_id.lower() and match.lower() not in row_nm.lower()):
                continue
            columns = {}
            for c, nm in DART_COLUMNS.items():   # only the columns a locator may name here
                holds = _dart_holds(word, sj, c)
                if holds and _cell_str(r.get(c)) != "":
                    columns[c] = {"period": _dart_text(r.get(nm)), "holds": holds}
            rows.append({"statement": sj, "account": None if row_id == DART_NO_CODE else (row_id or None), "name": row_nm,
                         "columns": columns})
        rel = f"fnlttSinglAcntAll/{corp}_{year}_{code}_{fs}.json"
        return {"company": who, "corp_code": corp, "year": year, "report": word, "fs": fs,
                "rcept_no": _DART["files"].get(rel, {}).get("rcept_no"),
                "currency": ", ".join(sorted({_dart_text(r.get("currency")) for r in doc["list"]} - {""})),
                "fetched": _DART["files"].get(rel, {}).get("fetched"), "rows_not_listed_other_statements": left_out,
                "matched": len(rows), "rows": rows[:limit] if limit else rows}
    except LocatorError as e:
        raise StopError(e.detail or e.reason) from None


# --------------------------------------------------------------------------- formulas and verdicts

def compute(formula: str, ops, base: str):
    """Return (value, [source descriptions])."""
    if not isinstance(ops, dict):
        raise LocatorError("unsupported", "operands must be an object")

    def cell(name):
        if name not in ops:
            raise LocatorError("unsupported", f"{formula} needs operand {name!r}")
        loc = ops[name]
        if isinstance(loc, dict) and "where" in loc and "row" not in loc:  # many cells in a one-cell slot: summed
            vals, d = resolve_many(loc, base)
            return sum(vals, Decimal(0)), d + " (summed)"
        return resolve_cell(loc, base)

    def many():
        if "items" in ops:
            if not isinstance(ops["items"], list) or not ops["items"]:
                raise LocatorError("unsupported", "items must be a non-empty list")
            got = [resolve_cell(x, base) for x in ops["items"]]
            return [g[0] for g in got], [g[1] for g in got]
        if "cells" in ops:
            vals, d = resolve_many(ops["cells"], base)
            return vals, [d]
        raise LocatorError("unsupported", f"{formula} needs items or cells")

    if formula == "value":
        v, d = cell("of")
        return v, [d]
    if formula == "difference":
        (a, da), (b, db) = cell("a"), cell("b")
        return a - b, [da, db]
    if formula == "pct_change":
        (n, dn), (o, do) = cell("new"), cell("old")
        if o == 0:
            raise LocatorError("division_by_zero", "the old value is 0")
        return (n - o) / abs(o), [dn, do]
    if formula == "ratio":
        (n, dn), (d, dd) = cell("num"), cell("den")
        if d == 0:
            raise LocatorError("division_by_zero", "the denominator is 0")
        return n / d, [dn, dd]
    if formula == "share":
        (p, dp), (w, dw) = cell("part"), cell("whole")
        if w == 0:
            raise LocatorError("division_by_zero", "the whole is 0")
        return p / w, [dp, dw]
    if formula in ("sum", "mean", "min", "max"):
        vals, descs = many()
        if formula == "sum":
            return sum(vals, Decimal(0)), descs
        if formula == "mean":
            return sum(vals, Decimal(0)) / len(vals), descs
        return (min(vals) if formula == "min" else max(vals)), descs
    if formula == "count":
        if "rows" not in ops:
            raise LocatorError("unsupported", "count needs rows")
        v, d = resolve_count(ops["rows"], base)
        return v, [d]
    raise LocatorError("unsupported", f"unknown formula {formula!r}")


def in_written_unit(v: Decimal, unit: str, formula: str) -> Decimal:
    fractional = formula in ("pct_change", "ratio", "share")
    if unit == "percent":
        return v * 100 if fractional else v
    if unit in ("plain", "multiple"):
        return v
    if unit == "pp" and formula == "difference":
        return v
    if unit == "bp" and formula == "difference":
        return v * 100
    raise LocatorError("unsupported", f"a number written in {unit} cannot be checked with {formula}")


def direction_of(quote: str, planned):
    up, down = bool(UP_RE.search(quote)), bool(DOWN_RE.search(quote))
    seen = "up" if up and not down else "down" if down and not up else None
    if planned not in (None, "up", "down"):
        raise LocatorError("unsupported", "direction must be up or down")
    if seen and planned and seen != planned:
        raise LocatorError("direction_conflict", f"the sentence says {seen}, the plan says {planned}")
    return seen or planned


def compare(w: Decimal, q: Decimal, v: Decimal, mode: str):
    if w in (_round(v, q, ROUND_HALF_UP), _round(v, q, ROUND_HALF_EVEN)):
        return "match"
    if mode == "default" and w == _round(v, q, ROUND_DOWN):
        return "truncated"
    return None


def judge(claim: dict, tok: Token, line_text: str, base: str, mode: str) -> dict:
    out = {"verdict": "unverifiable", "reason": "", "recomputed": "", "recomputed_raw": "", "sources": [], "note": ""}
    try:
        kind = claim.get("kind")
        if kind == "no_source":
            out.update(reason="declared_no_source", note=str(claim.get("reason", "")))
            return out
        formula = "value" if kind == "lookup" else claim.get("formula")
        if kind not in ("lookup", "derived") or not isinstance(formula, str):
            raise LocatorError("unsupported", "kind must be lookup, derived or no_source")
        written = Written(tok.text)
        if HEDGE_RE.search(line_text[:tok.start]):
            written.hedge()
        v, out["sources"] = compute(formula, claim.get("operands"), base)
        v = in_written_unit(v, written.unit, formula)
        out["recomputed"], out["recomputed_raw"] = written.show(v), _plain(v)
        direction = None
        if formula in ("difference", "pct_change") and not written.signed:
            direction = direction_of(claim.get("quote", ""), claim.get("direction"))
        if direction:
            how = compare(abs(written.value), written.q, abs(v), mode)
            sign_ok = (v > 0) if direction == "up" else (v < 0)
            if how and sign_ok:
                out.update(verdict="verified", reason=how)
            else:
                out.update(verdict="wrong", reason="mismatch" if not how else "direction_mismatch")
                if how:
                    out["note"] = f"the sentence says {direction}, the recomputed change is {_plain(v)}"
        else:
            how = compare(written.value, written.q, v, mode)
            out.update(verdict="verified" if how else "wrong", reason=how or "mismatch")
    except LocatorError as e:
        out.update(verdict="unverifiable", reason=e.reason, note=e.detail)
    except StopError:
        raise
    except Exception as e:  # a malformed claim or a bug: abstain, never guess
        out.update(verdict="unverifiable", reason="internal_error", note=_no_key(f"{type(e).__name__}: {e}"))
    return out


# --------------------------------------------------------------------------- quotations (contract section 10)

QUOTE_PAIRS = (("“", "”", "double"), ("「", "」", "corner"), ("『", "』", "white_corner"))
QUOTE_MIN_WORDS, QUOTE_MIN_CHARS = 3, 12
QUOTE_GAP = 2000            # an ellipsis may skip at most this many characters of the source
QUOTE_BRACKET = 40          # an editor's insertion stands for up to this many characters
QUOTE_PART_MIN = 6          # characters that are not spaces, in each part, outside square brackets
QUOTE_SOURCES = (".txt", ".md")
QUOTE_EDGE = ".,;:!?。、，．；：！？\"'"
_SPLIT = ""           # in the normal form of a source: where a split hyphen was; read both with and without it
_PAGE = ""            # a page break moved behind a word split over it: counts a page, stands for nothing
_OWN = {"": "�", "": "�"}   # these two characters, where a text already has them
_QMARK = str.maketrans({"“": '"', "”": '"', "„": '"', "‟": '"', "«": '"', "»": '"', "「": '"', "」": '"', "『": '"',
                        "』": '"', "‘": "'", "’": "'", "‚": "'", "‛": "'", "‐": "-", "‑": "-", "‒": "-", "–": "-",
                        "—": "-", "―": "-", "­": None})
# after NFKC: "…" is "...", and Korean texts also write "⋯" and "···"
_DOTS = r"(?:\.{3,}|⋯+|·{3,})"
ELLIPSIS_RE = re.compile(r"\[\s*%s\s*\]|\(\s*%s\s*\)|%s" % (_DOTS, _DOTS, _DOTS))
BRACKET_RE = re.compile(r"\[[^\[\]]*\]")
# an ellipsis splits a quotation; an insertion (square brackets that are not an ellipsis) stays inside its part,
# dots inside it included
_CUT_RE = re.compile(r"\[\s*%s\s*\]|\(\s*%s\s*\)|(\[[^\[\]]*\])|%s" % (_DOTS, _DOTS, _DOTS))
# a word split with a hyphen (or a soft hyphen) at a line end, maybe also at a page break (step 3)
_LINE_HYPHEN = re.compile(r"(?<=[^\W\d_])([-‐­])[ \t]*\r?\n[ \t]*(\f?)[ \t]*([^\W\d_]+)")


class Quotation:
    __slots__ = ("line", "start", "end", "text", "form", "claim")

    def __init__(self, line, start, end, text, form):
        self.line, self.start, self.end, self.text, self.form = line, start, end, text, form
        self.claim = None

    def as_dict(self):
        return {"line": self.line, "start": self.start, "end": self.end, "text": self.text, "form": self.form}


def _code_spans(line: str):
    return [m.span() for m in re.finditer(r"`[^`]+`", line)]


def scan_quotations(lines):
    """Return (quotations, terms): the quoted passages of a document, by the rules of section 10."""
    quotations, terms = [], []
    in_code = False
    for i, line in enumerate(lines, start=1):
        if FENCE_RE.match(line):
            in_code = not in_code
            continue
        if in_code:
            continue
        found = []
        block = re.match(r"^\s*>\s?", line)
        if block:
            text = line[block.end():]
            a = block.end() + (len(text) - len(text.lstrip()))
            b = block.end() + len(text.rstrip())
            if b > a:
                found.append((a, b, "block"))
        else:
            in_code_span = bytearray(len(line))
            for x, y in _code_spans(line):
                in_code_span[x:y] = b"\x01" * (y - x)
            for left, right, form in QUOTE_PAIRS:
                opened = []
                for k, ch in enumerate(line):
                    if in_code_span[k]:
                        continue
                    if ch == left:
                        opened.append(k)
                    elif ch == right and opened:
                        found.append((opened.pop() + 1, k, form))
            straight = [k for k, ch in enumerate(line) if ch == '"' and not in_code_span[k]]
            for k in range(0, len(straight) - 1, 2):
                found.append((straight[k] + 1, straight[k + 1], "double"))
            # a passage inside another one (a quotation within a quotation) is part of the outer one; a pair inside
            # a mark that is never closed stays a quotation of its own
            found.sort(key=lambda f: (f[0], -f[1]))
            kept, reach = [], -1
            for f in found:
                if f[1] <= reach:
                    continue
                kept.append(f)
                reach = f[1]
            found = kept
        for a, b, form in sorted(found):
            raw = line[a:b]
            text = raw.strip()
            if not text:
                continue
            a += len(raw) - len(raw.lstrip())
            b = a + len(text)
            q = Quotation(i, a, b, text, form)
            words, chars = len(text.split()), len(re.sub(r"\s", "", text))
            (quotations if words >= QUOTE_MIN_WORDS or chars >= QUOTE_MIN_CHARS else terms).append(q)
    return quotations, terms


def _fold(text: str, fold: bool) -> str:
    """Steps 1, 4 and 6 for the quotation (it has no line ends and is not Markdown)."""
    text = unicodedata.normalize("NFKC", text).translate(str.maketrans(_OWN)).translate(_QMARK)
    return text.casefold() if fold else text


def _qnorm_source(raw: str, markdown: bool, fold: bool = True):
    """The source in normal form (steps 1 to 6), with the page of every character, and the number of pages.
    Pages are split at form feeds; a page with nothing but white space after it is not counted. A split hyphen is
    kept as _SPLIT, so that each split word can be read joined or with its hyphen; a soft hyphen is joined only."""
    raw = unicodedata.normalize("NFKC", raw).translate(str.maketrans(_OWN))
    if markdown:
        raw = re.sub(r"(?m)^[ \t]*(?:#{1,6}|>|-)[ \t]+", "", raw).replace("*", "").replace("`", "")
    # a word that runs over a page break counts as on the page it starts on: the break moves behind the word
    raw = _LINE_HYPHEN.sub(lambda m: ("" if m.group(1) == "­" else _SPLIT) + m.group(3)
                           + (_PAGE if m.group(2) else ""), raw)
    raw = raw.translate(_QMARK)
    out, pages, page, last = [], [], 1, 1
    for c in raw:
        if c == _PAGE:          # the rest of the page after the moved word is on the next page
            page += 1
            last = page
            continue
        if c == "\f":
            page += 1
            c = " "
        if c.isspace():
            if out and out[-1] != " ":
                out.append(" ")
                pages.append(page)
            continue
        last = page
        for ch in (c.casefold() if fold else c):
            out.append(ch)
            pages.append(page)
    return "".join(out), pages, last


def _chunk_pattern(chunk: str):
    """A literal piece of a quotation, as a pattern that also crosses split hyphens of the source: a split word is
    read joined (`information`) and with its hyphen (`state-owned`)."""
    return (_SPLIT + "?").join("(?:-|%s)" % _SPLIT if c == "-" else re.escape(c) for c in chunk)


def _cut(norm: str):
    """The pieces of a quotation between its ellipses, and whether it has one. Brackets that hold only an
    ellipsis are an ellipsis; other square brackets are an insertion and stay in their piece."""
    pieces, at, ellipsis = [], 0, False
    for m in _CUT_RE.finditer(norm):
        if m.group(1):          # an insertion
            continue
        ellipsis = True
        pieces.append(norm[at:m.start()])
        at = m.end()
    pieces.append(norm[at:])
    return pieces, ellipsis


def _quote_parts(text: str, fold: bool = True):
    """The quotation as a list of literal chunks, each with the gap allowed before it: (pattern, kind, limit, text).
    kind is "ellipsis" (start within `limit` characters after the end of the chunk before) or "insertion" (up to
    `limit` characters of any kind between the two, besides a space at either end). An insertion at the start or
    end of a part is left out. Returns (chunks, sizes of the parts, leading insertion, ellipsis used, insertion
    used)."""
    norm = re.sub(r"\s+", " ", _fold(text, fold)).strip()
    pieces, ellipsis = _cut(norm)
    bracket = any(BRACKET_RE.search(p) for p in pieces)
    pieces = [p.strip(QUOTE_EDGE + " ") for p in pieces]
    pieces = [p for p in pieces if p]
    chunks, sizes, lead = [], [], False
    for n, p in enumerate(pieces):
        if n == 0:
            lead = BRACKET_RE.match(p) is not None
        texts = BRACKET_RE.split(p)
        while texts and not texts[0].strip(QUOTE_EDGE + " "):
            texts.pop(0)
        while texts and not texts[-1].strip(QUOTE_EDGE + " "):
            texts.pop()
        if texts:
            texts[0] = texts[0].lstrip(QUOTE_EDGE + " ")
            texts[-1] = texts[-1].rstrip(QUOTE_EDGE + " ")
        sizes.append(sum(len(re.sub(r"\s", "", t)) for t in texts))
        insertions, first_of_part = 0, True
        for k, t in enumerate(texts):
            if k > 0:
                insertions += 1
            t = t.strip(" ")
            if not t:
                continue
            if not chunks:
                gap = ("start", 0)
            elif first_of_part:
                gap = ("ellipsis", QUOTE_GAP)
            else:
                # each insertion: up to QUOTE_BRACKET characters; between two insertions, the space between them
                gap = ("insertion", insertions * QUOTE_BRACKET + (insertions - 1))
            chunks.append((_chunk_pattern(t), gap[0], gap[1], t))
            insertions, first_of_part = 0, False
    return chunks, sizes, lead, ellipsis, bracket


def _can_overlap(chunk: str) -> bool:
    """Whether two places of a chunk can overlap: only when a proper end of it is also its start ("aaa", "the the").
    A split mark only adds characters, so it does not change this."""
    border, k = [0] * len(chunk), 0
    for i in range(1, len(chunk)):
        while k and chunk[i] != chunk[k]:
            k = border[k - 1]
        if chunk[i] == chunk[k]:
            k += 1
        border[i] = k
    return bool(chunk) and border[-1] > 0


def _occurrences(chunk, source: str, memo: dict):
    """Every place where a chunk stands in the source, overlapping ones included, in order of start:
    (starts, ends) as two arrays. `chunk` is (pattern, kind, limit, text)."""
    import array
    pattern, text = chunk[0], chunk[3]
    key = (pattern, id(source))
    if key not in memo:
        starts, ends = array.array("q"), array.array("q")
        if _can_overlap(text):
            for m in re.finditer("(?=(%s))" % pattern, source):
                starts.append(m.start())
                ends.append(m.start() + len(m.group(1)))
        else:
            for m in re.finditer(pattern, source):
                starts.append(m.start())
                ends.append(m.end())
        memo[key] = (starts, ends)
    return memo[key]


def _marks(source: str, memo: dict):
    """Where the split marks are. Distances are counted in the joined reading, without them."""
    key = ("marks", id(source))
    if key not in memo:
        out, at = [], source.find(_SPLIT)
        while at >= 0:
            out.append(at)
            at = source.find(_SPLIT, at + 1)
        memo[key] = out
    return memo[key]


def _joined(marks, a: int, b: int) -> int:
    """Characters from a to b, a split mark not counted."""
    import bisect
    return (b - a) - (bisect.bisect_left(marks, b) - bisect.bisect_left(marks, a))


def _chain_starts(chunks, source: str, memo: dict):
    """Where the whole quotation can start: the starts of the first chunk from which every later chunk can be found
    within its gap. Every occurrence of every chunk is tried, from the last chunk back to the first."""
    import array
    import bisect
    marks = _marks(source, memo)
    good = None
    for k in range(len(chunks) - 1, -1, -1):
        starts, ends = _occurrences(chunks[k], source, memo)
        if good is None:
            good_k = starts
        else:
            kind, limit = chunks[k + 1][1], chunks[k + 1][2]
            good_k = array.array("q")
            n_good, find = len(good), bisect.bisect_left
            for s, e in zip(starts, ends):
                i = find(good, e)
                if i == n_good:
                    continue
                d = good[i] - e if not marks else _joined(marks, e, good[i])
                if d <= limit:
                    # the nearest next start is the best one: within the limit, any gap is allowed
                    good_k.append(s)
                    continue
                if kind == "ellipsis":
                    continue
                # an insertion: a space at either end of the gap does not count
                while i < n_good and _joined(marks, e, good[i]) <= limit + 2:
                    gap = source[e:good[i]]
                    if gap.startswith(" "):
                        gap = gap[1:]
                    if gap.endswith(" "):
                        gap = gap[:-1]
                    if len(gap) - gap.count(_SPLIT) <= limit:
                        good_k.append(s)
                        break
                    i += 1
        good = good_k
        if not good:
            return []
    return list(good)


class _Sources:
    """The sources of one check: each read once, and each form of it made once."""

    def __init__(self):
        self.raw, self.forms, self.memo = {}, {}, {}

    def read(self, path: str) -> str:
        if path not in self.raw:
            self.raw[path] = _read_text(path)
        return self.raw[path]

    def form(self, path: str, markdown: bool, fold: bool):
        key = (path, markdown, fold)
        if key not in self.forms:
            self.forms[key] = _qnorm_source(self.read(path), markdown, fold)
        return self.forms[key]


def _closest(text: str, source: str, shown: str):
    """A help for the reader: the passage of the source most like the quotation, found around the rarest of its
    first and last words. `shown` is the same source with its case, used for the passage when it lines up."""
    import difflib
    q = BRACKET_RE.sub(" ", ELLIPSIS_RE.sub(" ", re.sub(r"\s+", " ", _fold(text, True)))).strip(QUOTE_EDGE + " ")
    q = re.sub(r"\s+", " ", q)[:400]
    source, shown = source.replace(_SPLIT, ""), shown.replace(_SPLIT, "")
    if len(shown) != len(source):
        shown = source
    places, at = [], 0
    for w in q.split():
        at = q.find(w, at)
        places.append((w, at))
        at += len(w)
    if not places or not source:
        return None
    counted = []
    for w, off in dict.fromkeys(places[:6] + places[-6:]):
        rx = re.compile(r"(?<!\w)" + re.escape(w))
        n = sum(1 for _ in zip(range(10000), rx.finditer(source)))
        if n:
            counted.append((n, off, w, rx))
    anchors = []
    for _, off, w, rx in sorted(counted, key=lambda c: c[:3])[:3]:
        for m in rx.finditer(source):
            if len(anchors) >= 120:
                break
            anchors.append(max(0, m.start() - off))
    best = (0.0, 0)
    for a in dict.fromkeys(anchors):
        window = source[a:a + len(q) + 10]
        sm = difflib.SequenceMatcher(None, q, window, autojunk=False)
        if sm.real_quick_ratio() <= best[0] or sm.quick_ratio() <= best[0]:
            continue
        r = sm.ratio()
        if r > best[0]:
            best = (r, a)
    if best[0] < 0.5:
        return None
    return {"passage": shown[best[1]:best[1] + len(q) + 10].strip(), "similarity": round(best[0], 2)}


def judge_quotation(entry: dict, q: Quotation, base: str, sources: "_Sources" = None) -> dict:
    sources = sources or _Sources()
    out = {"verdict": "unverifiable", "reason": "", "source": "", "page": None, "note": ""}
    if entry.get("kind", "citation") == "no_source":
        out.update(reason="declared_no_source", note=str(entry.get("reason", "")))
        return out
    src = entry["source"]
    name = src["file"]
    page, first = src.get("page"), src.get("first_page", 1)
    out.update(source=name, page=page)
    in_cache = ".receipts" in re.split(r"[\\/]+", name)
    if not name.lower().endswith(QUOTE_SOURCES) or in_cache:
        out.update(reason="source_unsupported",
                   note="the script's own cache is not a source" if in_cache else
                   "a quotation source must be a .txt or .md file (convert a PDF to text first)")
        return out
    path = name if os.path.isabs(name) else os.path.join(base, name)
    raw = sources.read(path)            # a missing or unreadable file stops the run, whatever the quotation
    markdown = name.lower().endswith(".md")
    chunks, sizes, lead, ellipsis, bracket = _quote_parts(q.text)
    if not chunks or any(size < QUOTE_PART_MIN for size in sizes):
        out.update(reason="segment_too_short",
                   note=f"each part needs at least {QUOTE_PART_MIN} characters that are not spaces, outside square brackets")
        return out
    source, pages, n_pages = sources.form(path, markdown, True)
    index = None
    if page is not None:
        if "\f" not in raw:
            out.update(reason="no_pages", note=f"{name} has no page breaks")
            return out
        index = page - first + 1
        if not 1 <= index <= n_pages:
            out.update(reason="page_out_of_range", note=f"{name} has pages {first} to {first + n_pages - 1}")
            return out
    notes = (["ellipsis"] if ellipsis else []) + (["editor's brackets"] if bracket else [])
    starts = _chain_starts(chunks, source, sources.memo)
    marks = _marks(source, sources.memo)

    def on_page(pos):
        if lead:   # a leading insertion stands for up to QUOTE_BRACKET characters before the first word
            p = max(0, pos - QUOTE_BRACKET)
            while p > 0 and _joined(marks, p - 1, pos) <= QUOTE_BRACKET:
                p -= 1
            return index in pages[p:pos + 1]
        return pages[pos] == index

    if starts and (index is None or any(on_page(s) for s in starts)):
        plain, _, _ = sources.form(path, markdown, False)
        same, _, _, _, _ = _quote_parts(q.text, fold=False)
        if not _chain_starts(same, plain, sources.memo):
            notes.append("case differs")
        out.update(verdict="verified", reason="match", note="; ".join(notes))
        return out
    if starts:
        shown = ", ".join(str(p + first - 1) for p in sorted({pages[s] for s in starts}))
        out.update(verdict="wrong", reason="page_mismatch", note=f"the words are on page {shown}")
        return out
    out.update(verdict="wrong", reason="not_in_source", note="; ".join(notes))
    near = _closest(q.text, source, sources.form(path, markdown, False)[0])
    if near:
        out["closest"] = near
    return out


def _bind_quotation(entry: dict, lines, quotations, terms):
    line, text = entry.get("line"), entry.get("text")
    if (not isinstance(line, int) or isinstance(line, bool) or not isinstance(text, str) or not text.strip()
            or not isinstance(entry.get("id"), str)):
        raise LocatorError("invalid_quotation", "id, line and text are required")
    kind = entry.get("kind", "citation")
    if kind == "no_source":
        if not isinstance(entry.get("reason"), str) or not entry["reason"].strip():
            raise LocatorError("invalid_quotation", "a no_source entry needs a reason")
    elif kind == "citation":
        src = entry.get("source")
        if not isinstance(src, dict) or not isinstance(src.get("file"), str) or not src["file"]:
            raise LocatorError("invalid_quotation", "a citation needs source.file")
        for key in ("page", "first_page"):
            v = src.get(key)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool)):
                raise LocatorError("invalid_quotation", f"source.{key} must be a whole number")
    else:
        raise LocatorError("invalid_quotation", "kind must be citation or no_source")
    if not 1 <= line <= len(lines):
        raise LocatorError("quotation_not_on_line", f"the document has no line {line}")
    occ = entry.get("occurrence", 1)
    if not isinstance(occ, int) or isinstance(occ, bool) or occ < 1:
        raise LocatorError("invalid_quotation", "occurrence must be a positive integer")
    for pool, was_term in ((quotations, False), (terms, True)):
        hits = [q for q in pool if q.line == line and q.text == text.strip()]
        if len(hits) >= occ:
            return hits[occ - 1], was_term
    raise LocatorError("quotation_not_on_line", f"line {line} has no quotation with that text")


def _not_compared(text: str):
    """The places of a quotation as written that are not compared with the source: editor's insertions and
    ellipses, found as the comparison finds them (after NFKC, so `［ ］` and `…` count too)."""
    norm, at = [], []
    for i, c in enumerate(text):
        for ch in unicodedata.normalize("NFKC", c):
            norm.append(ch)
            at.append(i)
    norm = "".join(norm)
    spans = []
    for rx in (BRACKET_RE, ELLIPSIS_RE):
        for m in rx.finditer(norm):
            if m.end() > m.start():
                spans.append((at[m.start()], at[m.end() - 1] + 1))
    return spans


def _outside_insertions(q: Quotation, tok) -> bool:
    """Whether a number token stands in the compared words of a quotation: between its marks, and not inside an
    editor's insertion or an ellipsis."""
    if not (q.line == tok.line and q.start <= tok.start and tok.end <= q.end):
        return False
    a, b = tok.start - q.start, tok.end - q.start
    return not any(x < b and a < y for x, y in _not_compared(q.text))


# --------------------------------------------------------------------------- check

def _whole_number_places(quote: str, number: str):
    """Where `number` stands in `quote` as a whole number, not inside a longer one ("3" in "2023")."""
    out, at = [], quote.find(number)
    while at >= 0:
        end = at + len(number)
        before, before2 = quote[at - 1:at], quote[max(at - 2, 0):max(at - 1, 0)]
        after, after2 = quote[end:end + 1], quote[end + 1:end + 2]
        inside = (number[0].isdigit() and (before.isdigit() or (before in (".", ",") and before2.isdigit()))) or \
                 (number[-1].isdigit() and (after.isdigit() or (after in (".", ",") and after2.isdigit())))
        if not inside:
            out.append(at)
        at = quote.find(number, at + 1)
    return out


def _bind(claim: dict, lines, numbers, skipped):
    """Find the token a claim points at. Returns (token, from_skipped) or raises LocatorError."""
    line, quote, number = claim.get("line"), claim.get("quote"), claim.get("number")
    if (not isinstance(line, int) or isinstance(line, bool) or not isinstance(quote, str) or not quote
            or not isinstance(number, str) or not number or not isinstance(claim.get("id"), str)):
        raise LocatorError("invalid_claim", "id, line, quote and number are required")
    if not 1 <= line <= len(lines):
        raise LocatorError("quote_not_on_line", f"the document has no line {line}")
    pos = lines[line - 1].find(quote)
    if pos < 0:
        raise LocatorError("quote_not_on_line", f"line {line} does not contain the quote")
    occ = claim.get("occurrence", 1)
    if not isinstance(occ, int) or isinstance(occ, bool) or occ < 1:
        raise LocatorError("invalid_claim", "occurrence must be a positive integer")
    places = _whole_number_places(quote, number)
    if len(places) < occ:
        raise LocatorError("number_not_in_quote", "the quote does not contain the number")
    at = places[occ - 1]
    a, b = pos + at, pos + at + len(number)

    def best(pool):
        hits = [(min(b, t.end) - max(a, t.start), t) for t in pool if t.line == line and t.start < b and a < t.end]
        return max(hits, key=lambda h: h[0])[1] if hits else None

    tok = best(numbers)
    if tok:
        return tok, False
    tok = best(skipped)
    if tok:
        return tok, True
    raise LocatorError("no_number_at_position", "there is no number at that place")


def run_check(plan_path: str, mode: str = "default", doc_override: str = None, edgar_cache: str = None,
              refresh: bool = False, dart_cache: str = None) -> dict:
    edgar_setup(edgar_cache, refresh)
    dart_setup(dart_cache, refresh)
    try:
        plan = json.loads(_read_text(plan_path))
    except ValueError as e:
        raise StopError(f"{plan_path} is not valid JSON ({e})") from None
    if not isinstance(plan, dict) or not isinstance(plan.get("claims"), list):
        raise StopError("the plan needs a claims list")
    if not doc_override and not isinstance(plan.get("document"), str):
        raise StopError("the plan needs a document path")
    plan_quotes = plan.get("quotations", [])
    if not isinstance(plan_quotes, list):
        raise StopError("quotations must be a list")
    entries = plan["claims"] + plan_quotes
    ids = [c.get("id") for c in entries if isinstance(c, dict)]
    if len(ids) != len(entries) or len(set(map(str, ids))) != len(ids):
        raise StopError("every claim and quotation must be an object with a unique id")
    base = os.path.dirname(os.path.abspath(plan_path))
    doc_path = doc_override or os.path.join(base, plan["document"])
    lines = _read_text(doc_path).splitlines()
    numbers, skipped = scan_lines(lines)
    quotations, terms = scan_quotations(lines)
    claims_out, unbound, labels = [], [], []
    quotes_out, quote_rows = [], {}
    quote_sources = _Sources()
    for entry in plan_quotes:
        try:
            q, was_term = _bind_quotation(entry, lines, quotations, terms)
        except LocatorError as e:
            unbound.append({"id": str(entry.get("id")), "reason": e.reason, "note": e.detail})
            continue
        if was_term:
            terms.remove(q)
            quotations.append(q)
        row = {"id": entry["id"], "line": q.line, "start": q.start, "end": q.end, "text": q.text}
        if q.claim is not None:
            row.update(verdict="unverifiable", reason="duplicate_claim", source="", page=None,
                       note=f"quotation entry {q.claim} already covers this quotation", counted=False)
            quotes_out.append(row)
            # a number claim that names the second entry takes the verdict of the quotation, held by the first
            quote_rows[entry["id"]] = quote_rows[q.claim]
            continue
        q.claim = entry["id"]
        row.update(judge_quotation(entry, q, base, quote_sources))
        quotes_out.append(row)
        quote_rows[entry["id"]] = (row, q)
    for claim in plan["claims"]:
        try:
            tok, was_skipped = _bind(claim, lines, numbers, skipped)
        except LocatorError as e:
            unbound.append({"id": str(claim.get("id")), "reason": e.reason, "note": e.detail})
            continue
        if claim.get("kind") == "label":
            # The plan may say "this is a year, not a quantity", but only for a token that looks like one.
            m = TOKEN_RE.fullmatch(tok.text)
            if tok.claim is not None or not (m and _plain_year(m)):
                unbound.append({"id": claim["id"], "reason": "label_not_allowed",
                                "note": "only a bare 4-digit year can be marked as a label"})
                continue
            if not was_skipped:
                numbers.remove(tok)
                tok.rule = "label"
                skipped.append(tok)
            labels.append({"id": claim["id"], "line": tok.line, "start": tok.start, "end": tok.end, "text": tok.text})
            continue
        holder = None
        if claim.get("kind") == "in_quote":
            # a number that is part of the quoted words takes the verdict of its quotation (section 10)
            holder = quote_rows.get(claim.get("quotation"))
            if holder is None:
                unbound.append({"id": claim["id"], "reason": "quotation_unknown",
                                "note": "quotation must name a quotation entry of this plan that binds"})
                continue
            qrow, q = holder
            if not _outside_insertions(q, tok):
                unbound.append({"id": claim["id"], "reason": "not_inside_quotation",
                                "note": f"the number is not among the compared words of quotation {qrow['id']} "
                                        "(outside its marks, or inside an editor's insertion or an ellipsis)"})
                continue
        if was_skipped:
            skipped.remove(tok)
            tok.rule = None
            numbers.append(tok)
        row = {"id": claim["id"], "line": tok.line, "start": tok.start, "end": tok.end, "text": tok.text,
               "quote": claim["quote"]}
        if tok.claim is not None:
            row.update(verdict="unverifiable", reason="duplicate_claim", recomputed="", recomputed_raw="",
                       sources=[], note=f"claim {tok.claim} already covers this number", counted=False)
        elif holder is not None:
            tok.claim = claim["id"]
            qrow = holder[0]
            row.update(verdict=qrow["verdict"], reason="in_quote", recomputed="", recomputed_raw="",
                       sources=[f"quotation {qrow['id']}" + (f" ({qrow['source']})" if qrow.get("source") else "")],
                       note=f"the quotation is {qrow['verdict']} ({qrow['reason']})")
        else:
            tok.claim = claim["id"]
            row.update(judge(claim, tok, lines[tok.line - 1], base, mode))
        claims_out.append(row)
    numbers.sort(key=lambda t: (t.line, t.start))
    counts = {"numbers": len(numbers), "verified": 0, "wrong": 0, "unverifiable": 0, "uncovered": 0}
    for row in claims_out:
        if row.get("counted", True):
            counts[row["verdict"]] += 1
    uncovered = [t.as_dict() for t in numbers if t.claim is None]
    counts["uncovered"] = len(uncovered)
    skip_counts = {}
    for t in skipped:
        skip_counts[t.rule] = skip_counts.get(t.rule, 0) + 1
    # Multipliers are the plan's own statement about source units. The script cannot check them, so it lists them.
    mults = {}

    def walk(node, claim_id):
        if isinstance(node, dict):
            src = (f"DART {node['dart']}" if "dart" in node else node["file"] if isinstance(node.get("file"), str)
                   else f"EDGAR {node['edgar']}" if "edgar" in node else None)
            if "multiplier" in node and src:
                if "dart" in node:
                    where = " ".join(str(node[k]) for k in ("account", "name", "column") if node.get(k))
                else:
                    where = (node.get("column") or node.get("cell") or node.get("pointer") or node.get("contains")
                             or node.get("concept") or "")
                mults.setdefault((src, str(where), str(node["multiplier"])), set()).add(claim_id)
            for v in node.values():
                walk(v, claim_id)
        elif isinstance(node, list):
            for v in node:
                walk(v, claim_id)

    for claim in plan["claims"]:
        walk(claim.get("operands"), str(claim.get("id")))
    multipliers = [{"file": f, "column": c, "multiplier": m, "claims": len(ids)}
                   for (f, c, m), ids in sorted(mults.items())]
    truncated = sum(1 for r in claims_out if r["verdict"] == "verified" and r["reason"] == "truncated")
    res = {"document": plan.get("document") or doc_override, "mode": mode, "counts": counts,
           "truncated": truncated, "skipped": dict(sorted(skip_counts.items())), "claims": claims_out,
           "uncovered": uncovered, "unbound_claims": unbound, "labels": labels, "multipliers": multipliers}
    if quotations or plan_quotes:
        qcounts = {"quotations": len(quotations), "verified": 0, "wrong": 0, "unverifiable": 0, "uncovered": 0}
        for row in quotes_out:
            if row.get("counted", True):
                qcounts[row["verdict"]] += 1
        quotations.sort(key=lambda q: (q.line, q.start))
        q_uncovered = [q.as_dict() for q in quotations if q.claim is None]
        qcounts["uncovered"] = len(q_uncovered)
        res.update(quotation_counts=qcounts, quotations=quotes_out, quotations_uncovered=q_uncovered,
                   terms=len(terms))
    if _EDGAR["files"]:
        res["edgar"] = {"files": [{"file": f, "fetched": d} for f, d in sorted(_EDGAR["files"].items())]}
        hosts = _edgar_hosts()
        if hosts != ("https://data.sec.gov", "https://www.sec.gov"):
            res["edgar"]["addresses"] = list(hosts)
    if _DART["files"]:
        res["dart"] = {"files": [{"file": f, **info} for f, info in sorted(_DART["files"].items())]}
    return res


def _sig(raw: str, digits: int = 6) -> str:
    """A recomputed value to about six significant digits, for the wrong-number rows."""
    try:
        d = Decimal(raw)
    except InvalidOperation:
        return raw
    if d == 0:
        return "0"
    places = max(digits - 1 - d.adjusted(), 0)
    s = f"{d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP):,f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def render(res: dict) -> str:
    c = res["counts"]
    head = (f"{c['numbers']} numbers / {c['verified']} verified / {c['wrong']} wrong / "
            f"{c['unverifiable']} unverifiable / {c['uncovered']} uncovered")
    if res.get("skipped"):
        head += "   (skipped: " + ", ".join(f"{n} {r}" for r, n in res["skipped"].items()) + ")"
    out = [head]
    qc = res.get("quotation_counts")
    if qc:
        out.append(f"{qc['quotations']} quotations / {qc['verified']} verified / {qc['wrong']} wrong / "
                   f"{qc['unverifiable']} unverifiable / {qc['uncovered']} uncovered"
                   + (f"   (not counted: {res['terms']} short term{'' if res['terms'] == 1 else 's'})" if res.get("terms") else ""))
    if res.get("truncated"):
        out.append(f"{res['truncated']} of the verified numbers match only when the source value is cut off, not rounded "
                   "(note: truncated).")
    out.append("")

    def esc(s):
        return str(s).replace("|", "\\|").replace("\n", " ")

    for verdict in ("wrong", "unverifiable", "verified"):
        rows = [r for r in res["claims"] if r["verdict"] == verdict]
        if not rows:
            continue
        out += [f"### {verdict} ({len(rows)})", "",
                "| line | sentence | written | source | recomputed | note |", "|---|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: (r["line"], r["start"])):
            note = r["reason"] + (f": {r['note']}" if r.get("note") else "")
            recomputed = r["recomputed"]
            if verdict == "wrong" and r.get("recomputed_raw"):
                recomputed += f" (exact {_sig(r['recomputed_raw'])})"
            out.append(f"| {r['line']} | {esc(r['quote'])} | {esc(r['text'])} | {esc('; '.join(r['sources']))} "
                       f"| {esc(recomputed)} | {esc(note)} |")
        out.append("")
    for verdict in ("wrong", "unverifiable", "verified"):
        rows = [r for r in res.get("quotations") or [] if r["verdict"] == verdict]
        if not rows:
            continue
        out += [f"### quotations {verdict} ({len(rows)})", "",
                "| line | quotation | source | page | note |", "|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: (r["line"], r["start"])):
            note = r["reason"] + (f": {r['note']}" if r.get("note") else "")
            if r.get("closest"):
                note += f"; closest passage ({r['closest']['similarity']}): {r['closest']['passage'][:160]}"
            page = "" if r.get("page") is None else r["page"]
            out.append(f"| {r['line']} | {esc(r['text'])} | {esc(r.get('source', ''))} | {page} | {esc(note)} |")
        out.append("")
    if res.get("quotations_uncovered"):
        out += [f"### quotations uncovered ({len(res['quotations_uncovered'])})", "", "| line | quotation |", "|---|---|"]
        out += [f"| {u['line']} | {esc(u['text'])} |" for u in res["quotations_uncovered"]]
        out.append("")
    if res.get("multipliers"):
        out += [f"### multipliers declared by the plan ({len(res['multipliers'])})", "",
                "The script cannot check these. Each must come from what the source says about its own units.", "",
                "| file | column | multiplier | claims |", "|---|---|---|---|"]
        out += [f"| {esc(m['file'])} | {esc(m['column'])} | {esc(m['multiplier'])} | {m['claims']} |"
                for m in res["multipliers"]]
        out.append("")
    if res.get("edgar"):
        out += [f"### EDGAR data used ({len(res['edgar']['files'])})", "",
                "Read from the SEC's company facts. A filing made after the fetch date is not in it "
                "(run with --refresh to fetch again).", "", "| file | fetched (UTC) |", "|---|---|"]
        out += [f"| {esc(f['file'])} | {esc(f['fetched'])} |" for f in res["edgar"]["files"]]
        if res["edgar"].get("addresses"):
            out += ["", "Not read from the SEC's own address but from: " + esc(", ".join(res["edgar"]["addresses"]))]
        out.append("")
    if res.get("dart"):
        out += [f"### DART data used ({len(res['dart']['files'])})", "",
                "Read from OpenDART. Its API holds the latest version of each report. A report filed or amended after "
                "the fetch date is not in it (run with --refresh to fetch again).", "",
                "| file | fetched (UTC) | receipt number |", "|---|---|---|"]
        out += [f"| {esc(f['file'])} | {esc(f.get('fetched', ''))} | {esc(f.get('rcept_no', ''))} |"
                for f in res["dart"]["files"]]
        elsewhere = sorted({f["address"] for f in res["dart"]["files"] if f.get("address")})
        for address in elsewhere:
            files = [f["file"] for f in res["dart"]["files"] if f.get("address") == address]
            out += ["", f"Not fetched from DART's own address but from {esc(address)}: {esc(', '.join(files))}"]
        out.append("")
    if res["uncovered"]:
        out += [f"### uncovered ({len(res['uncovered'])})", "", "| line | number |", "|---|---|"]
        out += [f"| {u['line']} | {esc(u['text'])} |" for u in res["uncovered"]]
        out.append("")
    if res.get("labels"):
        out += [f"### marked as year labels by the plan ({len(res['labels'])})", "", "| line | token |", "|---|---|"]
        out += [f"| {u['line']} | {esc(u['text'])} |" for u in res["labels"]]
        out.append("")
    if res["unbound_claims"]:
        out += [f"### claims that point at nothing ({len(res['unbound_claims'])})", "", "| claim | reason |", "|---|---|"]
        out += [f"| {esc(u['id'])} | {esc(u['reason'])}: {esc(u.get('note', ''))} |" for u in res["unbound_claims"]]
        out.append("")
    return "\n".join(out)


def _note_stop(out_dir: str, message: str):
    """The results of an earlier run must not pass for this one: where they exist, they are replaced by a note."""
    note = _no_key(message)
    for name, text in (("receipts.json", json.dumps({"stopped": note}, ensure_ascii=False) + "\n"),
                       ("receipts.md", f"The run stopped. Nothing was checked.\n\n{note}\n")):
        path = os.path.join(out_dir, name)
        if os.path.isfile(path):
            try:
                with open(path, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
            except OSError:
                print(f"receipts: could not replace {path}: it still holds the result of an earlier run",
                      file=sys.stderr)


def exit_code(res: dict, strict: bool) -> int:
    c = res["counts"]
    qc = res.get("quotation_counts") or {}
    if c["wrong"] or qc.get("wrong"):
        return 1
    if strict and (c["unverifiable"] or c["uncovered"] or res["unbound_claims"]
                   or qc.get("unverifiable") or qc.get("uncovered")):
        return 1
    return 0


# --------------------------------------------------------------------------- command line

def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="receipts", description="Every number gets a receipt, or gets flagged.")
    ap.add_argument("--version", action="version", version=VERSION)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("scan", help="list every number in a document")
    p.add_argument("document")
    p = sub.add_parser("check", help="check a plan (claims.json) against its sources")
    p.add_argument("plan")
    p.add_argument("--doc", help="document path (default: the plan's document)")
    p.add_argument("--out", help="folder for receipts.json and receipts.md (default: the plan's folder)")
    p.add_argument("--mode", choices=["default", "strict"], default="default",
                   help="strict accepts rounding only, not truncation")
    p.add_argument("--strict", action="store_true", help="exit 1 also for unverifiable, uncovered or unbound")
    p.add_argument("--quiet", action="store_true", help="do not print the table")
    p.add_argument("--edgar-cache", help="folder for EDGAR responses (default: .receipts/edgar in the plan's folder)")
    p.add_argument("--dart-cache", help="folder for DART responses (default: .receipts/dart in the plan's folder)")
    p.add_argument("--refresh", action="store_true", help="fetch EDGAR and DART data again instead of using the cache")
    p = sub.add_parser("report", help="print receipts.json as a table")
    p.add_argument("receipts")
    p = sub.add_parser("edgar", help="look up a company's concept names and period dates on SEC EDGAR")
    p.add_argument("what", choices=["company", "concepts", "facts"])
    p.add_argument("company", help="a ticker or a CIK")
    p.add_argument("concept", nargs="?", help="for facts: taxonomy:Tag, for example us-gaap:Assets")
    p.add_argument("--match", help="for concepts: text in the concept name or label")
    p.add_argument("--limit", type=int, default=60, help="for concepts: how many to print (0 = all)")
    p.add_argument("--unit", help="for facts: USD, shares, USD/shares, ...")
    p.add_argument("--since", help="for facts: period end on or after YYYY-MM-DD")
    p.add_argument("--until", help="for facts: period end on or before YYYY-MM-DD")
    p.add_argument("--edgar-cache", help="folder for EDGAR responses (default: .receipts/edgar in the current folder)")
    p.add_argument("--refresh", action="store_true", help="fetch EDGAR data again instead of using the cache")
    p = sub.add_parser("dart", help="look up a company's code and the rows of a report on Korea's DART")
    p.add_argument("what", choices=["company", "accounts"])
    p.add_argument("company", help="a stock code or a DART company code; for company also a part of the name")
    p.add_argument("--year", help="for accounts: the business year")
    p.add_argument("--report", help="for accounts: q1, half, q3 or annual")
    p.add_argument("--fs", help="for accounts: CFS (consolidated) or OFS (separate)")
    p.add_argument("--statement", help="for accounts: BS, IS, CIS or CF")
    p.add_argument("--match", help="for accounts: text in the account id or the name")
    p.add_argument("--limit", type=int, default=60, help="how many to print (0 = all)")
    p.add_argument("--dart-cache", help="folder for DART responses (default: .receipts/dart in the current folder)")
    p.add_argument("--refresh", action="store_true", help="fetch DART data again instead of using the cache")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "scan":
            doc_lines = _read_text(args.document).splitlines()
            numbers, skipped = scan_lines(doc_lines)
            counts = {}
            for t in skipped:
                counts[t.rule] = counts.get(t.rule, 0) + 1
            out = {"document": args.document, "numbers": [t.as_dict() for t in numbers],
                   "skipped": dict(sorted(counts.items())), "skipped_items": [t.as_dict(True) for t in skipped]}
            quotations, terms = scan_quotations(doc_lines)
            if quotations or terms:
                out.update(quotations=[q.as_dict() for q in quotations], terms=[q.as_dict() for q in terms])
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 0
        if args.cmd == "report":
            try:
                print(render(json.loads(_read_text(args.receipts))))
            except (ValueError, KeyError, TypeError) as e:
                raise StopError(f"{args.receipts} is not a receipts file ({e})") from None
            return 0
        if args.cmd == "edgar":
            if args.what == "facts" and not args.concept:
                raise StopError("edgar facts needs a concept, for example us-gaap:Assets")
            edgar_setup(args.edgar_cache, args.refresh)
            print(json.dumps(edgar_lookup(args.what, args.company, os.getcwd(), concept=args.concept, match=args.match,
                                          unit=args.unit, since=args.since, until=args.until, limit=args.limit),
                             ensure_ascii=False, indent=1))
            return 0
        if args.cmd == "dart":
            if args.what == "accounts" and not (args.year and args.report and args.fs):
                raise StopError("dart accounts needs --year, --report and --fs")
            dart_setup(args.dart_cache, args.refresh)
            print(json.dumps(dart_lookup(args.what, args.company, os.getcwd(), year=args.year, report=args.report,
                                         fs=args.fs, statement=args.statement, match=args.match, limit=args.limit),
                             ensure_ascii=False, indent=1))
            return 0
        out_dir = args.out or os.path.dirname(os.path.abspath(args.plan))
        try:
            res = run_check(args.plan, args.mode, args.doc, args.edgar_cache, args.refresh, args.dart_cache)
        except Exception as e:
            _note_stop(out_dir, str(e) if isinstance(e, StopError) else f"internal error ({type(e).__name__})")
            raise
        text = render(res)
        try:
            os.makedirs(out_dir, exist_ok=True)
            with open(os.path.join(out_dir, "receipts.json"), "w", encoding="utf-8", newline="\n") as f:
                json.dump(res, f, ensure_ascii=False, indent=1)
            with open(os.path.join(out_dir, "receipts.md"), "w", encoding="utf-8", newline="\n") as f:
                f.write(text + "\n")
        except OSError as e:
            why = f"cannot write the receipts into {out_dir}: {e.strerror or e}"
            _note_stop(out_dir, why)
            raise StopError(why) from None
        if not args.quiet:
            print(text)
        return exit_code(res, args.strict)
    except StopError as e:
        print(_no_key(f"receipts: stopped: {e}"), file=sys.stderr)
        return 2
    except Exception as e:  # never let a crash look like a verdict
        print(_no_key(f"receipts: stopped: internal error ({type(e).__name__}: {e})"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
