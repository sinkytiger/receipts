# E6: the scorer checked with broken copies of the script

Each copy is the script of the commit shown with one fault put in on purpose (`scratchpad` copies, not kept in the repository). Each was scored on the development notes with `bench/quotes/evaluate.py --tool`. A copy that met every bar would show that the measures miss that fault.

| copy | fault | commit | bars not met |
|---|---|---|---|
| `no_page_check` | ignores the page | `260d039` | 1 (12 of 80), 3 (68 of 80) |
| `no_hyphen_join` | does not join a word split at a line end | `260d039` | 2 (9 of 120), 4 (111 of 120) |
| `no_gap_limit` | lets an ellipsis skip any distance | `260d039` | 1 (3 of 80), 3 (77 of 80) |
| `case_sensitive` | tells upper and lower case apart | `260d039` | 2 (10 of 120), 4 (110 of 120) |
| `fuzzy_accept` | accepts a passage that is 85% similar | `260d039` | 1 (18 of 80), 3 (62 of 80) |
| `no_straight_marks` | does not read straight quotation marks | `260d039` | 3 (54 of 80), 4 (90 of 120), 5 (157 of 220), 7 (14 of 19), 8 (33 of 40) |
| `brackets_literal` | reads an editor's insertion as literal words | `260d039` | 2 (20 of 120), 4 (100 of 120) |
| `terms_counted` | counts short terms as quotations | `260d039` | 5 (220 of 220) |

All 8 copies fail at least one bar.
