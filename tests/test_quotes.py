"""Quotations (plan-format.md, section 10): scan, the comparison of words, pages, verdicts and output."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "skills", "receipts", "scripts", "receipts.py")
_spec = importlib.util.spec_from_file_location("receipts", SCRIPT)
R = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(R)

SOURCE = ("We the People of the United States, in Order to form a more perfect Union, establish Justice,\n"
          "insure domestic Tranquility, provide for the common defence, promote the general Wel-\n"
          "fare, and secure the Blessings of Liberty to ourselves and our Posterity.\n"
          "\fArticle. I. Section. 1.\n"
          "All legislative Powers herein granted shall be vested in a Congress of the United States,\n"
          "which shall consist of a Senate and House of Representatives.\n"
          "\fThe Number of Representatives shall not exceed one for every thirty Thousand.\n")
KO = "제1조 ① 대한민국은 민주공화국이다.\n② 대한민국의 주권은 국민에게 있고, 모든 권력은 국민으로부터 나온다.\n"


def scan(text):
    q, t = R.scan_quotations(text.splitlines())
    return [x.text for x in q], [x.text for x in t]


class ScanTest(unittest.TestCase):
    def test_forms_and_terms(self):
        qs, ts = scan('He said “to form a more perfect Union” and 「대한민국은 민주공화국이다」 and "a short" one.\n'
                      '> The Number of Representatives shall not exceed one\n'
                      'Also 『모든 권력은 국민으로부터 나온다』 and the "확인됨" label.')
        self.assertEqual(qs, ["to form a more perfect Union", "대한민국은 민주공화국이다",
                              "The Number of Representatives shall not exceed one", "모든 권력은 국민으로부터 나온다"])
        self.assertEqual(ts, ["a short", "확인됨"])

    def test_code_and_nesting_and_straight_pairs(self):
        qs, ts = scan('`"not a quote at all here"` and "first one is here" then "second one is here"\n'
                      '```\n"inside a fence is not read"\n```\n'
                      '“outer words with “an inner quote” inside them”')
        self.assertEqual(qs, ["first one is here", "second one is here", "outer words with “an inner quote” inside them"])
        q, _ = R.scan_quotations(['he wrote 「a long outer passage with “inner words” in it」 today'])
        self.assertEqual([x.text for x in q], ["a long outer passage with “inner words” in it"])

    def test_block_quote_line_is_one_quotation(self):
        qs, _ = scan('> He said "a thing that was said" here')
        self.assertEqual(qs, ['He said "a thing that was said" here'])

    def test_offsets(self):
        q, _ = R.scan_quotations(['ab “to form a more perfect Union” cd'])
        self.assertEqual((q[0].start, q[0].end), (4, 32))


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.write("src.txt", SOURCE)
        self.write("ko.txt", KO)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, name, text, binary=False):
        with open(os.path.join(self.dir, name), "wb" if binary else "w", **({} if binary else {"encoding": "utf-8"})) as f:
            f.write(text)

    def run_plan(self, doc, quotations, claims=()):
        self.write("doc.md", doc)
        self.write("claims.json", json.dumps({"document": "doc.md", "claims": list(claims), "quotations": quotations},
                                             ensure_ascii=False))
        return R.run_check(os.path.join(self.dir, "claims.json"))

    def one(self, text, source, line_text=None):
        doc = line_text or f'The text says "{text}" here.'
        res = self.run_plan(doc, [{"id": "q1", "line": 1, "text": text, "source": source}])
        self.assertEqual(len(res["quotations"]), 1, res)
        return res["quotations"][0]


class CompareTest(Case):
    def test_exact_line_break_hyphen(self):
        self.assertEqual(self.one("to form a more perfect Union", {"file": "src.txt"})["verdict"], "verified")
        self.assertEqual(self.one("establish Justice, insure domestic Tranquility", {"file": "src.txt"})["verdict"],
                         "verified")
        self.assertEqual(self.one("promote the general Welfare, and secure the Blessings", {"file": "src.txt"})["verdict"],
                         "verified")

    def test_case_marks_and_edges(self):
        r = self.one("The people of the United States", {"file": "src.txt"})
        self.assertEqual((r["verdict"], "case differs" in r["note"]), ("verified", True))
        r = self.one("to form a more perfect Union.", {"file": "src.txt"})
        self.assertEqual((r["verdict"], r["note"]), ("verified", ""))

    def test_changed_added_dropped_words(self):
        for text in ("to form a more complete Union", "to form a much more perfect Union", "to form more perfect Union"):
            r = self.one(text, {"file": "src.txt"})
            self.assertEqual((r["verdict"], r["reason"]), ("wrong", "not_in_source"), text)
        self.assertIn("closest", self.one("to form a more complete Union", {"file": "src.txt"}))

    def test_ellipsis_order_gap_and_short_parts(self):
        r = self.one("All legislative Powers ... shall be vested in a Congress", {"file": "src.txt"})
        self.assertEqual((r["verdict"], r["note"]), ("verified", "ellipsis"))
        r = self.one("All legislative Powers […] vested in a Congress", {"file": "src.txt"})
        self.assertEqual(r["verdict"], "verified")
        r = self.one("shall be vested in a Congress … All legislative Powers", {"file": "src.txt"})
        self.assertEqual(r["verdict"], "wrong")
        far = "We the People of the United States " + "x " * 1200 + "the Blessings of Liberty"
        self.write("far.txt", far)
        r = self.one("We the People of the United States ... the Blessings of Liberty", {"file": "far.txt"})
        self.assertEqual(r["verdict"], "wrong")
        r = self.one("All legislative Powers ... in a", {"file": "src.txt"})
        self.assertEqual((r["verdict"], r["reason"]), ("unverifiable", "segment_too_short"))

    def test_editor_brackets(self):
        r = self.one("[the] Powers herein granted shall be vested in a Congress", {"file": "src.txt"})
        self.assertEqual((r["verdict"], r["note"]), ("verified", "editor's brackets"))
        r = self.one("[the Congress] shall consist of a Senate and House of Representatives", {"file": "src.txt"})
        self.assertEqual(r["verdict"], "verified")

    def test_pages(self):
        self.assertEqual(self.one("shall consist of a Senate", {"file": "src.txt", "page": 2})["verdict"], "verified")
        r = self.one("shall consist of a Senate", {"file": "src.txt", "page": 1})
        self.assertEqual((r["verdict"], r["reason"], r["note"]), ("wrong", "page_mismatch", "the words are on page 2"))
        r = self.one("shall consist of a Senate", {"file": "src.txt", "page": 102, "first_page": 101})
        self.assertEqual(r["verdict"], "verified")
        r = self.one("shall consist of a Senate", {"file": "src.txt", "page": 1, "first_page": 101})
        self.assertEqual(r["reason"], "page_out_of_range")
        r = self.one("shall consist of a Senate", {"file": "src.txt", "page": 9})
        self.assertEqual((r["verdict"], r["reason"]), ("unverifiable", "page_out_of_range"))
        r = self.one("대한민국은 민주공화국이다", {"file": "ko.txt", "page": 1}, "「대한민국은 민주공화국이다」")
        self.assertEqual((r["verdict"], r["reason"]), ("unverifiable", "no_pages"))

    def test_korean_and_markdown_source(self):
        r = self.one("모든 권력은 국민으로부터 나온다", {"file": "ko.txt"}, "「모든 권력은 국민으로부터 나온다」")
        self.assertEqual(r["verdict"], "verified")
        r = self.one("모든 권력은 국민에게서 나온다", {"file": "ko.txt"}, "「모든 권력은 국민에게서 나온다」")
        self.assertEqual(r["verdict"], "wrong")
        self.write("notes.md", "# Title\n\n- **All legislative Powers** herein granted\n")
        self.assertEqual(self.one("All legislative Powers herein granted", {"file": "notes.md"})["verdict"], "verified")

    def test_unsupported_and_no_source(self):
        r = self.one("to form a more perfect Union", {"file": "src.pdf"})
        self.assertEqual((r["verdict"], r["reason"]), ("unverifiable", "source_unsupported"))
        res = self.run_plan('He said "we will grow again next year".',
                            [{"id": "q1", "line": 1, "text": "we will grow again next year", "kind": "no_source",
                              "reason": "oral"}])
        self.assertEqual(res["quotations"][0]["reason"], "declared_no_source")

    def test_stops(self):
        with self.assertRaises(R.StopError):
            self.one("to form a more perfect Union", {"file": "missing.txt"})
        self.write("bad.txt", b"\xff\xfe\xfa not utf-8", binary=True)
        with self.assertRaises(R.StopError):
            self.one("to form a more perfect Union", {"file": "bad.txt"})


class PlanTest(Case):
    def test_uncovered_duplicate_unbound_terms(self):
        doc = 'One "to form a more perfect Union" two "establish Justice, insure domestic" and "Justice".'
        res = self.run_plan(doc, [{"id": "q1", "line": 1, "text": "to form a more perfect Union", "source": {"file": "src.txt"}},
                                  {"id": "q2", "line": 1, "text": "to form a more perfect Union", "source": {"file": "src.txt"}},
                                  {"id": "q3", "line": 1, "text": "not on the line at all", "source": {"file": "src.txt"}},
                                  {"id": "q4", "line": 1, "text": "Justice", "source": {"file": "src.txt"}}])
        qc = res["quotation_counts"]
        self.assertEqual(qc, {"quotations": 3, "verified": 2, "wrong": 0, "unverifiable": 0, "uncovered": 1})
        self.assertEqual(res["quotations"][1]["reason"], "duplicate_claim")
        self.assertEqual([u["reason"] for u in res["unbound_claims"]], ["quotation_not_on_line"])
        self.assertEqual([u["text"] for u in res["quotations_uncovered"]], ["establish Justice, insure domestic"])

    def test_in_quote_numbers(self):
        doc = 'It says "one for every thirty Thousand" and "one for every 40 Thousand" and 40 more.'
        quotes = [{"id": "q1", "line": 1, "text": "one for every thirty Thousand", "source": {"file": "src.txt"}},
                  {"id": "q2", "line": 1, "text": "one for every 40 Thousand", "source": {"file": "src.txt"}}]
        claims = [{"id": "c1", "line": 1, "quote": "every 40 Thousand", "number": "40", "kind": "in_quote", "quotation": "q2"},
                  {"id": "c2", "line": 1, "quote": "and 40 more", "number": "40", "kind": "in_quote", "quotation": "q2"},
                  {"id": "c3", "line": 1, "quote": "every 40 Thousand", "number": "40", "kind": "in_quote", "quotation": "q9"}]
        res = self.run_plan(doc, quotes, claims)
        self.assertEqual(res["claims"][0]["verdict"], "wrong")
        self.assertEqual(res["claims"][0]["reason"], "in_quote")
        self.assertEqual(sorted(u["reason"] for u in res["unbound_claims"]), ["not_inside_quotation", "quotation_unknown"])
        self.assertEqual(R.exit_code(res, False), 1)

    def test_old_receipt_unchanged_without_quotations(self):
        self.write("doc.md", "Sales were 12 units.\n")
        self.write("data.csv", "x,units\na,12\n")
        self.write("claims.json", json.dumps({"document": "doc.md", "claims": [
            {"id": "c1", "line": 1, "quote": "Sales were 12 units", "number": "12", "kind": "lookup",
             "operands": {"of": {"file": "data.csv", "row": {"x": "a"}, "column": "units"}}}]}))
        res = R.run_check(os.path.join(self.dir, "claims.json"))
        self.assertNotIn("quotation_counts", res)
        self.assertEqual(R.render(res).splitlines()[0], "1 numbers / 1 verified / 0 wrong / 0 unverifiable / 0 uncovered")
        self.assertNotIn("quotations", R.render(res))

    def test_strict_and_cli_scan(self):
        res = self.run_plan('A "to form a more perfect Union" and "establish Justice, insure domestic".',
                            [{"id": "q1", "line": 1, "text": "to form a more perfect Union", "source": {"file": "src.txt"}}])
        self.assertEqual((R.exit_code(res, False), R.exit_code(res, True)), (0, 1))
        out = subprocess.run([sys.executable, SCRIPT, "scan", os.path.join(self.dir, "doc.md")], capture_output=True,
                             env=dict(os.environ, PYTHONUTF8="1"))
        scan_out = json.loads(out.stdout.decode("utf-8"))
        self.assertEqual(len(scan_out["quotations"]), 2)


if __name__ == "__main__":
    unittest.main()
