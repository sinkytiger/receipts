"""Quotations: the cases found by the second independent review of 2026-11-24, before the held-out run of E6."""
import time
import unittest

from test_quotes import Case, R, scan


class SecondReviewTest(Case):
    def test_number_inside_full_width_brackets_is_not_bound(self):
        self.write("f.txt", "The fine shall not exceed 30 million won in any case.\n")
        res = self.run_plan('B “The fine shall not exceed ［50 million won］ in any case” here.',
                            [{"id": "q1", "line": 1, "text": "The fine shall not exceed ［50 million won］ in any case",
                              "source": {"file": "f.txt"}}],
                            [{"id": "c1", "line": 1, "quote": "50 million", "number": "50", "kind": "in_quote",
                              "quotation": "q1"}])
        self.assertEqual(res["quotations"][0]["verdict"], "verified")
        self.assertEqual([u["reason"] for u in res["unbound_claims"]], ["not_inside_quotation"])

    def test_every_end_of_a_part_with_an_insertion_is_tried(self):
        self.write("g.txt", "alpha one beta gamma delta beta epsilon zeta eta\n")
        r = self.one("alpha [x] beta ... gamma delta beta", {"file": "g.txt"})
        self.assertEqual(r["verdict"], "verified")

    def test_each_split_word_is_read_both_ways_on_its_own(self):
        self.write("s.txt", "We said the state-\nowned firms and the infor-\nmation office both report.\n")
        r = self.one("the state-owned firms and the information office", {"file": "s.txt"})
        self.assertEqual(r["verdict"], "verified")
        self.write("soft.txt", "All the infor­\nmation about the matter here.\n")
        self.assertEqual(self.one("the information about the matter", {"file": "soft.txt"})["verdict"], "verified")

    def test_an_insertion_may_stand_for_nothing(self):
        self.write("sic.txt", "Yesterday the goverment said it would act now.\nThe law shall apply to all of them.\n")
        self.assertEqual(self.one("the goverment [sic] said it would act", {"file": "sic.txt"})["verdict"], "verified")
        self.assertEqual(self.one("the [proposed] law shall apply to all", {"file": "sic.txt"})["verdict"], "verified")
        self.assertEqual(self.one("the goverment [sic] said it would not act", {"file": "sic.txt"})["verdict"], "wrong")

    def test_a_dash_at_a_line_end_is_not_a_split_hyphen(self):
        self.write("d.txt", "It was the war—\nand peace was far away.\n")
        self.assertEqual(self.one("It was the war— and peace was far", {"file": "d.txt"})["verdict"], "verified")
        self.assertEqual(self.one("It was the warand peace was far", {"file": "d.txt"})["verdict"], "wrong")

    def test_markdown_marks_go_before_the_join(self):
        self.write("m.md", "all the infor-\n- mation shall be kept\n")
        self.assertEqual(self.one("all the information shall be kept", {"file": "m.md"})["verdict"], "verified")

    def test_page_count_ignores_white_space_after_the_last_form_feed(self):
        self.write("ff.txt", "first page words here\n\f\n")
        r = self.one("first page words here", {"file": "ff.txt", "page": 2})
        self.assertEqual(r["reason"], "page_out_of_range")

    def test_a_missing_file_stops_whatever_the_quotation(self):
        with self.assertRaises(R.StopError):
            self.one("abc ... de", {"file": "missing.txt"})

    def test_edges_and_notes(self):
        res = self.run_plan("> “We the People of the United States”",
                            [{"id": "q1", "line": 1, "text": "“We the People of the United States”",
                              "source": {"file": "src.txt"}}])
        self.assertEqual(res["quotations"][0]["verdict"], "verified")
        for text in ("... in Order to form a more perfect Union", "⋯ in Order to form a more perfect Union"):
            r = self.one(text, {"file": "src.txt"})
            self.assertEqual((r["verdict"], r["note"]), ("verified", "ellipsis"), text)

    def test_closest_keeps_the_case_and_looks_past_common_words(self):
        self.write("c.txt", "the cat sat on the mat and the dog sat on the log\n" * 60
                   + "The quick Brown Fox jumps over the lazy dog near the river bank\n")
        r = self.one("the quick brown fox leaps over the lazy dog near the river bank", {"file": "c.txt"})
        self.assertEqual(r["verdict"], "wrong")
        self.assertTrue(r["closest"]["passage"].startswith("The quick Brown Fox"), r.get("closest"))

    def test_search_is_quick_on_a_long_repetitive_source(self):
        self.write("big.txt", ("the people shall be free and the states shall be free " * 8 + "\n") * 2500)
        t0 = time.time()
        r = self.one("the people shall be free ... the states shall be ... absent words here", {"file": "big.txt"})
        self.assertEqual(r["verdict"], "wrong")
        self.assertLess(time.time() - t0, 20)

    def test_scan_is_quick_on_a_line_with_many_pairs(self):
        t0 = time.time()
        qs, ts = scan(" ".join(f'"key{k}"' for k in range(10000)))
        self.assertEqual(len(ts), 10000)
        self.assertLess(time.time() - t0, 10)


if __name__ == "__main__":
    unittest.main()
