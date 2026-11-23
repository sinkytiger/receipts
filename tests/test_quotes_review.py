"""Quotations: the cases found by the independent review of 2026-11-24, before the held-out run of E6."""
import random
import time
import unittest

from test_quotes import Case, scan


class ReviewFindingsTest(Case):
    def test_leading_bracket_on_the_first_line_of_a_page(self):
        self.write("p.txt", "The Congress shall have\n\fPower to lay and collect Taxes, Duties, Imposts\n")
        r = self.one("[It] Power to lay and collect Taxes, Duties", {"file": "p.txt", "page": 2})
        self.assertEqual((r["verdict"], r["reason"]), ("verified", "match"))
        # the insertion stands for up to 40 characters before the first word, which may be on the page before
        r = self.one("[It] Power to lay and collect Taxes, Duties", {"file": "p.txt", "page": 1})
        self.assertEqual((r["verdict"], r["reason"]), ("verified", "match"))
        r = self.one("Power to lay and collect Taxes, Duties", {"file": "p.txt", "page": 1})
        self.assertEqual((r["verdict"], r["reason"]), ("wrong", "page_mismatch"))

    def test_number_inside_an_insertion_is_not_bound(self):
        self.write("f.txt", "The fine shall not exceed 30 million won in any case.\n")
        res = self.run_plan('B "The fine shall not exceed [50 million won] in any case" here.',
                            [{"id": "q1", "line": 1, "text": "The fine shall not exceed [50 million won] in any case",
                              "source": {"file": "f.txt"}}],
                            [{"id": "c1", "line": 1, "quote": "[50 million won]", "number": "50", "kind": "in_quote",
                              "quotation": "q1"}])
        self.assertEqual([u["reason"] for u in res["unbound_claims"]], ["not_inside_quotation"])
        self.assertEqual(res["counts"]["uncovered"], 1)

    def test_every_occurrence_is_tried(self):
        # through the first "omega psi chi" the last part is too far; through the second one it is near enough
        self.write("far.txt", "alpha beta gamma delta omega psi chi " + "x " * 980 + "omega psi chi " + "y " * 40
                   + "rho sigma tau upsilon\n")
        r = self.one("alpha beta gamma delta ... omega psi chi ... rho sigma tau upsilon", {"file": "far.txt"})
        self.assertEqual(r["verdict"], "verified")
        self.write("b.txt", "first part words here [note] then second part words here and more\n")
        r = self.one("first part words here [x] ... second part words here", {"file": "b.txt"})
        self.assertEqual(r["verdict"], "verified")

    def test_hyphens_at_line_and_page_ends(self):
        self.write("h.txt", "The state-\nowned enterprises shall report the infor-\n\fmation about the matter here.\n")
        self.assertEqual(self.one("state-owned enterprises shall report", {"file": "h.txt"})["verdict"], "verified")
        self.assertEqual(self.one("stateowned enterprises shall report", {"file": "h.txt"})["verdict"], "verified")
        r = self.one("the information about the matter here", {"file": "h.txt", "page": 1})
        self.assertEqual(r["verdict"], "verified")
        self.write("w.txt", "All the infor－\nmation about the matter here.\n")
        self.assertEqual(self.one("the information about the matter", {"file": "w.txt"})["verdict"], "verified")

    def test_invalid_entries_are_unbound(self):
        doc = 'A "to form a more perfect Union" here.'
        for entry in ({"kind": "no_source"}, {"source": {"page": 2}}, {"kind": "paraphrase", "source": {"file": "src.txt"}},
                      {"source": {"file": "src.txt", "page": "2"}}):
            res = self.run_plan(doc, [dict({"id": "q1", "line": 1, "text": "to form a more perfect Union"}, **entry)])
            self.assertEqual([u["reason"] for u in res["unbound_claims"]], ["invalid_quotation"], entry)
            self.assertEqual(res["quotation_counts"]["uncovered"], 1)

    def test_unclosed_mark_case_folding_and_pages(self):
        qs, _ = scan("He said “we will “grow again next year” too")
        self.assertEqual(qs, ["grow again next year"])
        self.write("de.txt", "Die Straße der Freiheit ist lang.\n")
        self.assertEqual(self.one("STRASSE der Freiheit ist", {"file": "de.txt"})["verdict"], "verified")
        self.write("ff.txt", "first page words here\n\fsecond page words here\n\f")
        r = self.one("second page words here", {"file": "ff.txt", "page": 3})
        self.assertEqual(r["reason"], "page_out_of_range")

    def test_brackets_only_and_korean_ellipsis(self):
        r = self.one("[the whole sentence is an insertion]", {"file": "src.txt"})
        self.assertEqual((r["verdict"], r["reason"]), ("unverifiable", "segment_too_short"))
        r = self.one("주권은 국민에게 있고 ⋯ 국민으로부터 나온다", {"file": "ko.txt"},
                     "「주권은 국민에게 있고 ⋯ 국민으로부터 나온다」")
        self.assertEqual((r["verdict"], r["note"]), ("verified", "ellipsis"))

    def test_number_naming_a_second_entry_follows_the_quotation(self):
        res = self.run_plan('A "shall not exceed one for every forty Thousand" here.',
                            [{"id": "q1", "line": 1, "text": "shall not exceed one for every forty Thousand",
                              "source": {"file": "src.txt"}},
                             {"id": "q2", "line": 1, "text": "shall not exceed one for every forty Thousand",
                              "source": {"file": "src.txt"}}])
        self.assertEqual([(r["verdict"], r["reason"]) for r in res["quotations"]],
                         [("wrong", "not_in_source"), ("unverifiable", "duplicate_claim")])
        self.write("x.txt", "nothing")
        res = self.run_plan('A "the 30 days of notice shall be given" here.',
                            [{"id": "q1", "line": 1, "text": "the 30 days of notice shall be given",
                              "source": {"file": "x.txt"}},
                             {"id": "q2", "line": 1, "text": "the 30 days of notice shall be given",
                              "source": {"file": "x.txt"}}],
                            [{"id": "c1", "line": 1, "quote": "30 days", "number": "30", "kind": "in_quote",
                              "quotation": "q2"}])
        self.assertEqual((res["claims"][0]["verdict"], res["claims"][0]["reason"]), ("wrong", "in_quote"))

    def test_closest_is_quick_for_a_long_quotation(self):
        rng = random.Random(1)
        words = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta", "theta"]
        self.write("long.txt", " ".join(rng.choice(words) for _ in range(40000)) + "\n")
        text = " ".join(rng.choice(words) for _ in range(300)) + " omega"
        t0 = time.time()
        r = self.one(text, {"file": "long.txt"})
        self.assertEqual(r["verdict"], "wrong")
        self.assertLess(time.time() - t0, 20)


if __name__ == "__main__":
    unittest.main()
