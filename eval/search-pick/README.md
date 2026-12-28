# Does search help an agent open the right document?

A model gets a question and the answer of `docs.search_live`, cut to the fields
needed to choose, and names the one document it would open first. Two versions of memo-bank are compared on
the same questions, three times per model.

The new version passes only if all three hold:

- the right document is opened more often, averaged over both models;
- neither model gets more than 2 points worse;
- "no document covers this" is recognised at least as often.

These rules were fixed before the new search was written. The questions come
from private projects, so only totals are published here. To use your own, see
the top of [pick.py](pick.py).

## Results

28 December 2026: 90 new questions over 54 documents in seven private projects,
written by an agent from the documents. Old is 0.5.0; new is SQLite FTS5
with three matching lines, drafts and an archive count.

The question writer was not fully blind: it never saw a search result, but its
instructions mentioned that the new search would use SQLite FTS5 and BM25. That
may favour the new search slightly.

The numbers are for commit `4390714`. The review after it changed how identifiers
with underscores match, how long lines are cut and how decomposed Unicode is read;
the test was not repeated.

| | old | new | change (95% interval) |
|---|---|---|---|
| Haiku, right document | 77.9% | 99.6% | +21.7 points (+13.2 to +30.8) |
| Sonnet, right document | 80.0% | 97.1% | +17.1 points (+9.2 to +25.3) |
| "No document" recognised, both models | 51 of 60 | 48 of 60 | -3 answers |

**Verdict by the rules above: FAIL**, because of the last row.

Looking closer, after the verdict was known:

- Seven of the ten "no document" questions have no document at all. Old and new
  both got 41 of 42 answers right.
- For the other three, only a draft or an archive document covers the topic. Old
  got 10 of 18 right, new 7 of 18. All 11 wrong answers of the new search opened
  the matching draft, which it lists as "not approved, not a rule". The old
  search's wrong answers opened an approved document that does not cover the topic.
- On questions that do have an answer, one of 480 answers opened a draft instead.

What the model read is longer: 4,654 characters on average instead of 2,850. The
server's full answers are longer still, because they carry more fields.

Other checks: an exact id came first for all 54 documents. With 1,000 generated
documents of 8 KB, building the index took 0.3 s and a search 26 ms (median).

The questions were written from the documents by an agent, so they are probably
easier to match than what people and agents really type.
