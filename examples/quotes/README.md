# Example: quotations checked against their source

`report.md` is a short note on Article I of the Constitution of the United States, with five quotations: one from the Preamble, three from Article I and a remark attributed to Washington. Two are wrong on purpose, and the remark has no written source. `claims.json` says which file each of the other four comes from and, for three of them, on which page.

```sh
python skills/receipts/scripts/receipts.py check examples/quotes/claims.json
```

The first two lines of the result:

```
0 numbers / 0 verified / 0 wrong / 0 unverifiable / 0 uncovered
5 quotations / 2 verified / 2 wrong / 1 unverifiable / 0 uncovered   (not counted: 1 short term)
```

- The note gives the age for the House as thirty years. The Constitution says twenty five (thirty is the age for the Senate). The receipt shows the closest passage it found.
- The cap on the size of the House is quoted correctly, but the plan cites page 3. The words are on page 2.
- The quotation on the Senate skips part of a sentence with an ellipsis and is `verified`.
- The remark attributed to Washington has no written source in this folder. The plan marks it `no_source` with that reason, and it is counted as `unverifiable`, never as `verified`.
- “chuse” is a short term (fewer than three words and fewer than 12 characters) and is not counted.

## The source

`constitution.txt` is the Preamble and Article I, Sections 1 to 3, of the Constitution of the United States, which is in the public domain. It was cut from `bench/quotes/sources/dev/us_constitution.txt` and laid out in lines of at most 72 characters, with a form feed every 20 lines, the page break that `pdftotext` writes. The file therefore has four pages.
