"""Quotations: the cases found by the third independent review of 2026-11-24, before the held-out run of E6."""
import time
import unittest

from test_quotes import Case


class ThirdReviewTest(Case):
    def test_split_over_a_page_break_then_punctuation(self):
        self.write("pb.txt", "The office of infor-\n\fmation, and the people shall keep the records.\n")
        for tail in ("information, and the people shall keep",):
            r = self.one("the office of " + tail, {"file": "pb.txt", "page": 1})
            self.assertEqual(r["verdict"], "verified")
        r = self.one("the people shall keep the records", {"file": "pb.txt", "page": 2})
        self.assertEqual(r["verdict"], "verified")
        r = self.one("the office of information", {"file": "pb.txt", "page": 2})
        self.assertEqual((r["verdict"], r["reason"]), ("wrong", "page_mismatch"))
        self.write("pb2.txt", "said the Representa-\n\ftives' Chamber and the Represen-\n\ftatives) here\n")
        self.assertEqual(self.one("said the Representatives' Chamber and the", {"file": "pb2.txt"})["verdict"],
                         "verified")
        self.write("pb3.txt", "words on the first page about infor-\n\fmation\n")
        r = self.one("words on the first page about information", {"file": "pb3.txt", "page": 2})
        self.assertEqual((r["verdict"], r["reason"]), ("wrong", "page_mismatch"))

    def test_private_use_marks_in_a_text_are_not_split_hyphens(self):
        self.write("pu.txt", "the power of the people and 30 million won\n")
        self.assertEqual(self.one("the power of the people", {"file": "pu.txt"})["verdict"], "wrong")
        self.assertEqual(self.one("the po-wer of the people", {"file": "pu.txt"})["verdict"], "wrong")
        self.assertEqual(self.one("people and 30 million won", {"file": "pu.txt"})["verdict"], "wrong")
        self.write("pu2.txt", "the infor-\nmation of the people\n")
        self.assertEqual(self.one("the information of the people", {"file": "pu2.txt"})["verdict"], "wrong")

    def test_an_insertion_stands_for_forty_characters_besides_one_space_each_side(self):
        self.write("i40.txt", "alpha " + "x" * 40 + " omega and the rest\n")
        self.write("i41.txt", "alpha " + "x" * 41 + " omega and the rest\n")
        self.write("i42.txt", "alpha" + "x" * 42 + "omega and the rest\n")
        self.assertEqual(self.one("alpha [x] omega and the rest", {"file": "i40.txt"})["verdict"], "verified")
        self.assertEqual(self.one("alpha [x] omega and the rest", {"file": "i41.txt"})["verdict"], "wrong")
        self.assertEqual(self.one("alpha[x]omega and the rest", {"file": "i42.txt"})["verdict"], "wrong")
        self.write("i81.txt", "alpha " + "x" * 40 + " " + "y" * 40 + " omega and the rest\n")
        self.assertEqual(self.one("alpha [x] [y] omega and the rest", {"file": "i81.txt"})["verdict"], "verified")

    def test_distances_count_a_split_word_joined(self):
        # 2,000 characters between the parts when the split word is read joined, 2,001 with the mark
        filler = "y" * 1983
        self.write("gap.txt", "first part words " + filler + " infor-\nmation zz last part words\n")
        between = len(" " + filler + " information zz ")
        self.assertEqual(between, 2000)
        r = self.one("first part words ... last part words", {"file": "gap.txt"})
        self.assertEqual(r["verdict"], "verified")
        self.write("gap2.txt", "first part words " + filler + "y infor-\nmation zz last part words\n")
        r = self.one("first part words ... last part words", {"file": "gap2.txt"})
        self.assertEqual(r["verdict"], "wrong")

    def test_soft_hyphen_at_a_line_end_is_read_joined_only(self):
        self.write("sh.txt", "All the infor­\nmation about the matter here.\n")
        self.assertEqual(self.one("the information about the matter", {"file": "sh.txt"})["verdict"], "verified")
        self.assertEqual(self.one("the infor-mation about the matter", {"file": "sh.txt"})["verdict"], "wrong")

    def test_dots_inside_an_insertion(self):
        self.write("etc.txt", "apples, pears, plums and other fruit were sold at the market today\n")
        r = self.one("apples, pears [...etc.] were sold at the market", {"file": "etc.txt"})
        self.assertEqual((r["verdict"], r["note"]), ("verified", "editor's brackets"))

    def test_many_overlapping_occurrences_are_quick(self):
        self.write("aa.txt", ("a" * 70 + "\n") * 4000)
        t0 = time.time()
        r = self.one("aaaaaa ... aaaaaa ... aaaaab", {"file": "aa.txt"})
        self.assertEqual(r["verdict"], "wrong")
        self.assertLess(time.time() - t0, 30)


if __name__ == "__main__":
    unittest.main()
