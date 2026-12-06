"""Ephemeral lexical ranking over an already authorized canonical snapshot.

No memory database or model connection is opened here. Reuse the existing safe
FTS grammar and SQLite FTS5; eligibility/scope filtering belongs upstream.
Search descriptors are not identities or evidence of current decisions.
"""

import re
import sqlite3
import unicodedata
from contextlib import closing

from jarvis.personal_learning_scope import POLICY_VERSION

from .learning_catalog_page import CATEGORY_HEAD_NOUNS
from .learning_values import SLOT_NAMES
from .retrieval import build_fts5_query


def _descriptive_text(text, scope_key):
    # Category membership belongs to list, not lexical evidence. Keep the
    # existing per-scope vocabulary and Unicode/whole-word matching; a
    # category word in another scope may still be a meaningful descriptor.
    ignored = CATEGORY_HEAD_NOUNS.get(scope_key, ())
    return re.sub(
        r"\w+",
        lambda match: "" if match.group() in ignored else match.group(),
        unicodedata.normalize("NFKC", text).casefold(),
    )


def search_descriptor(record, *, scope_key=None):
    value = record.value
    if not isinstance(value, dict):
        return _descriptive_text(str(value), scope_key)
    if value.get("schema") != POLICY_VERSION:
        return ""
    if scope_key is None:
        scope_key = value.get("category")
        if scope_key == "owned_item":
            scope_key += "." + str(value.get("kind"))
    data = {
        key: value[key]
        for key in ("label", "aliases", "state", "certainty")
        if key in value
    }
    if value.get("category") == "plan":
        slots = value.get("slots")
        if isinstance(slots, dict):
            data["slots"] = {
                name: {
                    key: slots[name][key]
                    for key in ("value", "options", "certainty")
                    if key in slots[name]
                }
                for name in SLOT_NAMES
                if isinstance(slots.get(name), dict)
            }
        # Generated plan prose may repeat rejected options. Current slots,
        # not that display prose, describe the plan's current details.
    else:
        data.update(
            {
                key: value[key]
                for key in ("value", "details", "location")
                if key in value
            }
        )

    def strings(item):
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            for child in item.values():
                yield from strings(child)
        elif isinstance(item, list):
            for child in item:
                yield from strings(child)

    return _descriptive_text("\n".join(strings(data)), scope_key)


def rank_current_records(records, question, *, scopes=None):
    """BM25 over only eligible current input, before ranking/page cutting.

    No persistent schema or aliases are written. Results never assert identity.
    ``scopes`` supplies canonical scope for registered text corrections too.
    """
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE VIRTUAL TABLE candidates USING fts5(text)")
        rows = list(records)
        connection.executemany(
            "INSERT INTO candidates(rowid,text) VALUES (?,?)",
            [
                (
                    i,
                    search_descriptor(
                        row, scope_key=(scopes or {}).get(row.assertion_id)
                    ),
                )
                for i, row in enumerate(rows, 1)
            ],
        )
        matched = connection.execute(
            "SELECT rowid FROM candidates WHERE candidates MATCH ? ORDER BY bm25(candidates),rowid",
            (build_fts5_query(question),),
        ).fetchall()
        return tuple(rows[i - 1].assertion_id for (i,) in matched)
