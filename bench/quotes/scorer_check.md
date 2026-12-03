# E6: the scorer checked with broken copies of the script

Each copy is the script of the commit shown with one fault put in on purpose (`scratchpad` copies, not kept in the repository). Each was scored on the development notes with `bench/quotes/evaluate.py --tool`. A copy that met every bar would show that the measures miss that fault.

## First round, on `260d039`

| copy | fault | bars not met |
|---|---|---|
| `no_page_check` | ignores the page | 1 (12 of 80), 3 (68 of 80) |
| `no_hyphen_join` | does not join a word split at a line end | 2 (9 of 120), 4 (111 of 120) |
| `no_gap_limit` | lets an ellipsis skip any distance | 1 (3 of 80), 3 (77 of 80) |
| `case_sensitive` | tells upper and lower case apart | 2 (10 of 120), 4 (110 of 120) |
| `fuzzy_accept` | accepts a passage that is 85% similar | 1 (18 of 80), 3 (62 of 80) |
| `no_straight_marks` | does not read straight quotation marks | 3 (54 of 80), 4 (90 of 120), 5 (157 of 220), 7 (14 of 19), 8 (33 of 40) |
| `brackets_literal` | reads an editor's insertion as literal words | 2 (20 of 120), 4 (100 of 120) |
| `terms_counted` | counts short terms as quotations | 5 (220 of 220) |

All 8 copies fail at least one bar.

## Second round, on `c3a4dce` (after the first review)

The same eight faults, put into the fixed script, and two more: `crash_on_one_note` (the script stops with an error on one note's gold plan) and `in_quote_always_verified` (a number inside a quotation is always `verified`). The scorer of that commit counts the quotations of a note the script did not answer as failures. The development notes of `e6-generator-2` have 17 `in_quote` claims.

| copy | bars not met |
|---|---|
| `no_page_check` | 1 (12 of 80), 3 (68 of 80) |
| `no_hyphen_join` | 2 (4 of 120), 4 (116 of 120) |
| `no_gap_limit` | 1 (4 of 80), 3 (76 of 80) |
| `case_sensitive` | 2 (58 of 120), 4 (62 of 120) |
| `fuzzy_accept` | 1 (19 of 80), 3 (61 of 80) |
| `no_straight_marks` | 3 (58 of 80), 4 (86 of 120), 5 (158 of 220), 7 (14 of 17), 8 (32 of 40) |
| `brackets_literal` | 2 (20 of 120), 4 (100 of 120) |
| `terms_counted` | 5 (220 of 220) |
| `crash_on_one_note` | 3 (76 of 80), 4 (114 of 120), and the run fails because one plan was not answered |
| `in_quote_always_verified` | 7 (8 of 17) |

All 10 copies fail at least one bar. The unchanged script, scored the same way as a copy, meets all eight.

## Third round, on `6471916` (the freeze candidate, after the second and third reviews)

The same ten faults, put into the script of the commit that is frozen for the held-out run, scored on 2026-12-03 on the development notes of `e6-generator-3` (23 `in_quote` claims).

| copy | bars not met |
|---|---|
| `no_page_check` | 1 (12 of 80), 3 (68 of 80) |
| `no_hyphen_join` | 2 (13 of 120), 4 (107 of 120) |
| `no_gap_limit` | 1 (3 of 80), 3 (77 of 80) |
| `case_sensitive` | 2 (58 of 120), 4 (62 of 120) |
| `fuzzy_accept` | 1 (18 of 80), 3 (62 of 80) |
| `no_straight_marks` | 3 (52 of 80), 4 (89 of 120), 5 (153 of 220), 7 (18 of 23), 8 (31 of 40) |
| `brackets_literal` | 2 (20 of 120), 4 (100 of 120) |
| `terms_counted` | 5 (220 of 220) |
| `crash_on_one_note` | 3 (76 of 80), 4 (114 of 120), and the run fails because one plan was not answered |
| `in_quote_always_verified` | 7 (8 of 23) |

All 10 copies fail at least one bar. The unchanged script, scored the same way as a copy, meets all eight.
