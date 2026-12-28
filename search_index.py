"""Full-text search over the loaded documents: SQLite FTS5, in memory.

One index per server process, built from the documents already loaded; nothing is
written to disk. FTS5 ranks with BM25 (rare words count more, long documents do
not win by length) and matches English word forms and text in any alphabet.

Kept free of memo_bank imports so it can be tested on plain objects.
"""
from __future__ import annotations

import math
import re
import threading
import unicodedata
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

try:
    import sqlite3
except ImportError:          # a Python built without SQLite: only search is lost
    sqlite3 = None

_TOKENIZER = "tokenize = 'porter unicode61 remove_diacritics 2'"
_WEIGHTS = "1.0, 3.0, 2.0, 1.0"      # id, title, tags, body
_EXCERPT_LINES = 3
_LINE_CHARS = 200
_SECTION_CHARS = 80                  # kept of a section name when its line must be cut
_BEFORE_MATCH = 60                   # characters shown before the match in a cut line


class SearchUnavailable(RuntimeError):
    """This Python's SQLite cannot do full-text search."""


@dataclass(frozen=True)
class Match:
    doc: Any            # the object passed in
    score: float        # higher is better; comparable only within one answer
    excerpt: str        # "" when only the id, title or tags match


def _nfc(text: str) -> str:
    """One spelling per letter: FTS5 folds Latin accents, but not й or 한."""
    return unicodedata.normalize("NFC", text)


def _words(query: str) -> list[str]:
    """The query's distinct words in order. FTS5 syntax does not survive this.
    An underscore separates words, as it does in the index."""
    return list(dict.fromkeys(re.findall(r"[^\W_]+", _nfc(query).lower())))


def _any_of(words: Iterable[str]) -> str:
    return " OR ".join(f'"{word}"' for word in words)


class SearchIndex:
    """Ranks documents that have .id, .title, .tags and .body."""

    def __init__(self, docs: Iterable[Any]) -> None:
        self._docs = list(docs)
        self._lines: list[range] = []        # rowids in `l` of each document's lines
        self._sections: list[str] = []       # section of each line, by rowid
        self._lock = threading.Lock()
        if sqlite3 is None:
            raise SearchUnavailable("search needs SQLite with FTS5, and this Python has no SQLite")
        self._db = sqlite3.connect(":memory:", check_same_thread=False)
        try:
            self._db.execute(f"CREATE VIRTUAL TABLE d USING fts5(id, title, tags, body, {_TOKENIZER})")
            self._db.execute(f"CREATE VIRTUAL TABLE l USING fts5(text, {_TOKENIZER})")
        except sqlite3.OperationalError as e:
            raise SearchUnavailable(
                "search needs SQLite with FTS5, which this Python's SQLite "
                f"({sqlite3.sqlite_version}) does not provide: {e}") from e
        for number, doc in enumerate(self._docs):
            self._add(number, doc)

    def _add(self, number: int, doc: Any) -> None:
        body = _nfc(doc.body)
        self._db.execute("INSERT INTO d(rowid, id, title, tags, body) VALUES (?, ?, ?, ?, ?)",
                         (number, _nfc(doc.id), _nfc(doc.title), _nfc(" ".join(doc.tags)), body))
        first, section, lines = len(self._sections), "", []
        for line in body.splitlines():
            if line.startswith("## "):
                section = line[3:].strip()
            if line.strip():
                lines.append((first + len(lines), line.strip()))
                self._sections.append(section)
        self._db.executemany("INSERT INTO l(rowid, text) VALUES (?, ?)", lines)
        self._lines.append(range(first, len(self._sections)))

    def search(self, query: str, keep: Callable[[Any], bool],
               limit: int | None = 10) -> list[Match]:
        """Matching documents that pass `keep`, best first; an exact id leads."""
        words = _words(query)
        if not words:
            return []
        wanted = query.strip().lower()
        with self._lock:
            found = self._scores(words, keep)
            found.sort(key=lambda row: (self._docs[row[0]].id.lower() != wanted, -row[1],
                                        self._docs[row[0]].id, row[0]))
            found = found[:limit]
            weights = self._word_weights(words) if found else {}
            return [Match(self._docs[number], score, self._excerpt(number, weights))
                    for number, score in found]

    def count(self, query: str, keep: Callable[[Any], bool], at_least: float = 0.0) -> int:
        """How many documents that pass `keep` match with at least this score."""
        words = _words(query)
        if not words:
            return 0
        with self._lock:
            return sum(score >= at_least for _, score in self._scores(words, keep))

    def _scores(self, words: list[str], keep: Callable[[Any], bool]) -> list[tuple[int, float]]:
        rows = self._db.execute(
            f"SELECT rowid, -bm25(d, {_WEIGHTS}) FROM d WHERE d MATCH ?", (_any_of(words),))
        return [(number, score) for number, score in rows if keep(self._docs[number])]

    def _word_weights(self, words: list[str]) -> dict[str, float]:
        """BM25's rarity weight for each word that occurs anywhere."""
        weights, total = {}, len(self._docs)
        for word in words:
            [count] = self._db.execute(
                "SELECT count(*) FROM d WHERE d MATCH ?", (_any_of([word]),)).fetchone()
            if count:
                weights[word] = math.log((total - count + 0.5) / (count + 0.5) + 1)
        return weights

    def _excerpt(self, number: int, weights: dict[str, float]) -> str:
        """Up to three lines that together cover as many of the query's words as they can."""
        lines = self._lines[number]
        matched: dict[int, set[str]] = {}    # line rowid -> query words on it
        for word in weights:
            for [row] in self._db.execute(
                    "SELECT rowid FROM l WHERE l MATCH ? AND rowid BETWEEN ? AND ?",
                    (_any_of([word]), lines.start, lines.stop - 1)):
                matched.setdefault(row, set()).add(word)
        left, picked = set(weights), []
        while matched and len(picked) < _EXCERPT_LINES:
            best = max(matched, key=lambda row: (sum(weights[w] for w in matched[row] & left), -row))
            fresh = matched[best] & left
            if not fresh:
                break
            picked.append(self._show(best, max(sorted(fresh), key=weights.__getitem__)))
            left -= fresh
        return " … ".join(picked)

    def _show(self, row: int, word: str) -> str:
        """One line with its section name, cut around `word` when too long."""
        [text, marked] = self._db.execute(
            "SELECT text, highlight(l, 0, char(1), char(2)) FROM l WHERE l MATCH ? AND rowid = ?",
            (_any_of([word]), row)).fetchone()
        section = self._sections[row]
        if text.startswith("## "):
            return section[:_LINE_CHARS]
        prefix = f"{section}: " if section else ""
        if len(prefix + text) <= _LINE_CHARS:
            return prefix + text
        if section:
            prefix = f"{section[:_SECTION_CHARS]}: "
        room = _LINE_CHARS - len(prefix)
        start = max(0, min(marked.index("\x01") - _BEFORE_MATCH, len(text) - room))
        return prefix + text[start:start + room]
