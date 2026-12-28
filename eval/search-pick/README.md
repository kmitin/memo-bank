# Does search help an agent open the right document?

A model gets a question and the complete answer of `docs.search_live`, and names
the one document it would open first. Two versions of memo-bank are compared on
the same questions, three times per model.

The new version passes only if all three hold:

- the right document is opened more often, averaged over both models;
- neither model gets more than 2 points worse;
- "no document covers this" is recognised at least as often.

These rules were fixed before the new search was written. The questions come
from private projects, so only totals are published here. To use your own, see
the top of [pick.py](pick.py).

## Results

Not run yet.
