#!/usr/bin/env python3
"""Make the plain-text source files of E6 from public-domain texts fetched once.

The texts are in the public domain: Korean statutes are not protected by copyright (저작권법 제7조), and works of
the United States federal government are not either (17 U.S.C. 105). This script is kept so that the files can be
made again from the same pages; the files it made are committed, with their SHA-256 in sources/SOURCES.md.

  python bench/quotes/make_sources.py <folder with the fetched pages>

The pages it expects (fetched 2026-11-23):
  ko_constitution.wiki  https://ko.wikisource.org/w/index.php?title=대한민국헌법_(제10호)&action=raw
  us_constitution.html  https://www.archives.gov/founding-docs/constitution-transcript
  ko_labor.wiki         https://ko.wikisource.org/w/index.php?title=근로기준법&action=raw
  declaration.html      https://www.archives.gov/founding-docs/declaration-transcript

Output: one paragraph per line, plain text, UTF-8, in sources/dev/ and sources/heldout/.
"""
import hashlib
import html
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = {  # page -> (set, output name, what)
    "ko_constitution.wiki": ("dev", "ko_constitution.txt", "대한민국헌법 (1987년 10월 29일 전부개정, 제10호), Wikisource"),
    "us_constitution.html": ("dev", "us_constitution.txt", "Constitution of the United States, transcript, National Archives"),
    "ko_labor.wiki": ("heldout", "ko_labor_standards.txt", "근로기준법 (법률 제12325호, 2014. 7. 1. 시행), Wikisource"),
    "declaration.html": ("heldout", "us_declaration.txt", "Declaration of Independence, transcript, National Archives"),
}


def from_wiki(text):
    text = re.sub(r"\{\{[^{}]*\}\}", "", text, flags=re.S)
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.S)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = text.replace("'''", "").replace("''", "")
    out = []
    for line in text.splitlines():
        line = line.strip()
        line = re.sub(r"^=+\s*(.*?)\s*=+$", r"\1", line)
        line = re.sub(r"^[*:#]+\s*", "", line)
        line = html.unescape(line).strip()
        if line == "부칙":            # the main text ends here; the supplementary provisions and the wiki's lists follow
            break
        if line and not line.startswith("분류:") and not line.startswith("Category:"):
            out.append(re.sub(r"\s+", " ", line))
    return out


def from_archives(text, start, end):
    i, j = text.index(start), text.index(end)
    body = text[i:j]
    body = re.sub(r"</(p|h[1-6]|div|li)>", "\n", body)
    body = re.sub(r"<br\s*/?>", "\n", body)
    body = re.sub(r"<[^>]+>", "", body)
    out = []
    for line in html.unescape(body).replace("\xa0", " ").splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if line:
            out.append(line)
    return out


def main(argv):
    folder = argv[1]
    report = ["# Source texts of E6", "", "Plain text made by `make_sources.py` from pages fetched on 2026-11-23. "
              "Public domain: Korean statutes (저작권법 제7조) and works of the US federal government (17 U.S.C. 105).", "",
              "| set | file | text | paragraphs | characters | SHA-256 |", "|---|---|---|---|---|---|"]
    for page, (group, name, what) in FILES.items():
        raw = open(os.path.join(folder, page), encoding="utf-8").read()
        if page.endswith(".wiki"):
            paras = from_wiki(raw)
        elif page == "us_constitution.html":
            paras = from_archives(raw, "We the People", "<p>Attest William Jackson")
        else:
            paras = from_archives(raw, "The unanimous Declaration", "<p><strong>Georgia")
        text = "\n".join(paras) + "\n"
        path = os.path.join(HERE, "sources", group, name)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
        report.append(f"| {group} | `{group}/{name}` | {what} | {len(paras)} | {len(text):,} | `{digest}` |")
        print(group, name, len(paras), "paragraphs", len(text), "characters", digest[:12])
    with open(os.path.join(HERE, "sources", "SOURCES.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(report) + "\n")


if __name__ == "__main__":
    main(sys.argv)
