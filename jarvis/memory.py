"""Durable memory: a fact store and a conversation log, both plain SQLite.

Two stores with different lifetimes. Facts are small, durable, and injected
into every prompt. Conversation history is large, append-only, and searched
rather than injected.

Every fact carries its source, a timestamp, and a confidence, so an inference
that turns out to be wrong can be found and removed instead of quietly
shaping every future answer.
"""

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS facts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject     TEXT    NOT NULL DEFAULT 'user',
    key         TEXT    NOT NULL,
    value       TEXT    NOT NULL,
    attrs       TEXT    NOT NULL DEFAULT '{}',
    source      TEXT    NOT NULL CHECK (source IN ('explicit', 'inferred')),
    confidence  REAL    NOT NULL DEFAULT 1.0,
    created_at  TEXT    NOT NULL,
    updated_at  TEXT    NOT NULL,
    active      INTEGER NOT NULL DEFAULT 1
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_facts_unique
    ON facts (subject, key, value) WHERE active = 1;

CREATE INDEX IF NOT EXISTS idx_facts_key ON facts (key) WHERE active = 1;

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages (session_id, id);
"""


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _squash(text):
    """Lowercase and strip punctuation, for comparing values that differ only
    in formatting."""
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


@dataclass
class Fact:
    id: int
    subject: str
    key: str
    value: str
    attrs: Dict[str, Any] = field(default_factory=dict)
    source: str = "explicit"
    confidence: float = 1.0
    created_at: str = ""
    updated_at: str = ""

    def render(self):
        """One line, as it appears in the system prompt.

        Second person for the user's own facts. Writing "user's sister is
        Aisha" invites the model to answer "My sister is Aisha" — it reads
        the possessive as its own.
        """
        if self.subject == "user":
            line = "Your {} is {}".format(self.key, self.value)
        else:
            line = "{}'s {} is {}".format(self.subject, self.key, self.value)
        if self.attrs:
            extras = ", ".join("{}: {}".format(k, v) for k, v in sorted(self.attrs.items()))
            line += " ({})".format(extras)
        if self.source == "inferred":
            line += "  [inferred, confidence {:.2f}]".format(self.confidence)
        return line


def _row_to_fact(row):
    try:
        attrs = json.loads(row["attrs"]) if row["attrs"] else {}
    except (ValueError, TypeError):
        attrs = {}
    if not isinstance(attrs, dict):
        attrs = {}
    return Fact(
        id=row["id"],
        subject=row["subject"],
        key=row["key"],
        value=row["value"],
        attrs=attrs,
        source=row["source"],
        confidence=row["confidence"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class Memory:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # timeout is the busy-wait for ordinary lock contention — several
        # connections will share this file (background extraction now, the
        # coordinator and its workers later).
        self.db = sqlite3.connect(str(self.path), timeout=15)
        self.db.row_factory = sqlite3.Row
        # WAL is a persistent property of the file, so it only has to be set
        # once. SQLite refuses to switch journal mode while another connection
        # holds the database, and no timeout helps — it is a conflict, not
        # contention. Whoever gets there first sets it; the rest inherit it.
        try:
            self.db.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError:
            pass
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- facts -------------------------------------------------------

    def remember(self, key, value, subject="user", attrs=None,
                 source="explicit", confidence=1.0):
        """Write a fact, or update it if the same triple already exists.

        An explicit fact is never downgraded to inferred: if the user stated
        it directly, a later inference of the same thing does not weaken it.
        """
        key = key.strip().lower()
        value = value.strip()
        subject = (subject or "user").strip().lower()
        if not key or not value:
            raise ValueError("key and value are both required")
        if source not in ("explicit", "inferred"):
            raise ValueError("source must be 'explicit' or 'inferred'")

        attrs_json = json.dumps(attrs or {}, sort_keys=True)
        now = _now()

        existing = self.db.execute(
            "SELECT * FROM facts WHERE subject = ? AND key = ? AND value = ? AND active = 1",
            (subject, key, value),
        ).fetchone()

        if existing is not None:
            merged = dict(json.loads(existing["attrs"] or "{}"))
            merged.update(attrs or {})
            keep_explicit = existing["source"] == "explicit"
            self.db.execute(
                "UPDATE facts SET attrs = ?, source = ?, confidence = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    json.dumps(merged, sort_keys=True),
                    "explicit" if keep_explicit else source,
                    max(existing["confidence"], confidence) if keep_explicit else confidence,
                    now,
                    existing["id"],
                ),
            )
            self.db.commit()
            return self.get(existing["id"])

        cur = self.db.execute(
            "INSERT INTO facts (subject, key, value, attrs, source, confidence, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (subject, key, value, attrs_json, source, confidence, now, now),
        )
        self.db.commit()
        return self.get(cur.lastrowid)

    def get(self, fact_id):
        row = self.db.execute(
            "SELECT * FROM facts WHERE id = ? AND active = 1", (fact_id,)
        ).fetchone()
        return _row_to_fact(row) if row else None

    def facts(self, subject=None):
        sql = "SELECT * FROM facts WHERE active = 1"
        params = []
        if subject:
            sql += " AND subject = ?"
            params.append(subject.strip().lower())
        sql += " ORDER BY key, value"
        return [_row_to_fact(r) for r in self.db.execute(sql, params)]

    def vocabulary(self, limit=90):
        """Names worth telling the speech recogniser to expect.

        A recogniser mishears what it has never heard of: "Fable 5" came back
        as "table 5" and "Aisha" is one bad frame away from "Isha". Feeding
        these back as contextual strings fixes the problem where it starts,
        instead of asking the model downstream to guess what was really said.

        So memory improves hearing: every person or place the user mentions
        makes the next mention of it easier to catch.

        Apple weights a short list far more effectively than a long one, hence
        the cap — and proper nouns only, since biasing towards ordinary words
        would distort everything else.

        **Explicit facts only.** Inferred facts are extracted from the
        conversation, and the conversation came through the same recogniser, so
        they contain its mistakes: a real database here held "Sotera" and
        "Op.5", which are mishearings of Sonnet and Opus 5 that the extractor
        wrote down as though they were things. Biasing recognition towards them
        would close a loop — mishear a word, store it, teach the recogniser to
        prefer the mistake, mishear it more confidently next time. Only what
        the user deliberately stated is trusted to shape hearing.
        """
        seen = []

        def add(phrase):
            phrase = (phrase or "").strip(" .,:;!?'\"")
            if not phrase or len(phrase) < 2:
                return
            if phrase.lower() not in {s.lower() for s in seen}:
                seen.append(phrase)

        def looks_like_a_name(word):
            cleaned = word.strip(" .,:;!?'\"()")
            # Capitalised, but not an acronym and not a number: "McMaster" and
            # "Aisha" yes, "2012" and "USA" no.
            return (len(cleaned) > 2 and cleaned[0].isupper()
                    and not cleaned.isupper() and not cleaned[0].isdigit())

        for fact in self.facts():
            if fact.source != "explicit":
                continue
            value = fact.value.strip()
            if not value:
                continue
            words = value.split()

            if len(words) <= 4:
                # Short enough to bias towards whole — "Junior's Sports Bar" is
                # one phrase, not three words. Only if it actually contains a
                # name, though: biasing towards "green" helps nothing and
                # crowds out the entries that would.
                if any(looks_like_a_name(w) for w in words):
                    add(value)
            else:
                # Too long to be a useful phrase, so pull the names out of it.
                # "second year of automotive engineering at McMaster" is worth
                # exactly one entry: McMaster.
                for word in words:
                    if looks_like_a_name(word):
                        add(word.strip(" .,:;!?'\"()"))

        return seen[:limit]

    def recall(self, query, limit=20):
        """Substring search across key, value, and attrs."""
        needle = "%{}%".format((query or "").strip().lower())
        rows = self.db.execute(
            "SELECT * FROM facts WHERE active = 1 AND ("
            "  LOWER(key) LIKE ? OR LOWER(value) LIKE ? OR LOWER(attrs) LIKE ?"
            ") ORDER BY source = 'explicit' DESC, confidence DESC, key LIMIT ?",
            (needle, needle, needle, limit),
        )
        return [_row_to_fact(r) for r in rows]

    def covers(self, value):
        """True if some active fact already contains this value.

        Guards the automatic extraction path. Left alone, an extractor will
        happily turn one sentence into four overlapping rows — sister,
        sister_name, sister_number, contact_number — and since every fact is
        injected into every prompt, that bloat is paid on every single turn.

        Comparison strips case and punctuation so "+1 416 555 0142" and
        "+14165550142" are recognised as the same number.
        """
        needle = _squash(value)
        if not needle:
            return True

        for fact in self.facts():
            known = _squash(fact.value)
            if known:
                if needle == known:
                    return True
                # Containment counts in both directions. An extractor restates
                # a known fact as a fragment of it ("McMaster") just as often
                # as it restates it more fully ("second year of automotive
                # engineering at McMaster") — both are the same fact again.
                # Length floor because short strings collide by accident.
                if len(needle) >= 4 and needle in known:
                    return True
                if len(known) >= 4 and known in needle:
                    return True

            attrs = _squash(json.dumps(fact.attrs))
            if attrs and len(needle) >= 4 and needle in attrs:
                return True
        return False

    def forget(self, fact_id):
        """Soft-delete. The row stays so a bad inference is auditable."""
        cur = self.db.execute(
            "UPDATE facts SET active = 0, updated_at = ? WHERE id = ? AND active = 1",
            (_now(), fact_id),
        )
        self.db.commit()
        return cur.rowcount > 0

    def prompt_block(self, subject=None):
        """The facts, rendered for injection into the system prompt.

        Each line carries its id. `forget` takes an id, so without them the
        model can see a fact but has no way to delete it — and rather than
        calling list_facts to find out, it would claim to have deleted it and
        move on. Four characters per line buys a correct refusal.
        """
        rows = self.facts(subject=subject)
        if not rows:
            return "(nothing recorded yet)"
        return "\n".join("- [{}] {}".format(f.id, f.render()) for f in rows)

    # ---- conversation log --------------------------------------------

    def log(self, session_id, role, content):
        self.db.execute(
            "INSERT INTO messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (session_id, role, content, _now()),
        )
        self.db.commit()

    def history(self, session_id, limit=50):
        rows = self.db.execute(
            "SELECT role, content, created_at FROM messages WHERE session_id = ? "
            "ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def search_history(self, query, limit=10):
        needle = "%{}%".format((query or "").strip().lower())
        rows = self.db.execute(
            "SELECT session_id, role, content, created_at FROM messages "
            "WHERE LOWER(content) LIKE ? ORDER BY id DESC LIMIT ?",
            (needle, limit),
        ).fetchall()
        return [dict(r) for r in rows]
