"""Card substring scan so alias fragments hit without a SQLite FTS table.

FTS5 porter unicode61 stored 还餐具提醒 as one token and never indexed aliases,
so 还餐具 missed the cutlery card. Scanning entity, aliases, body, involves, and
participants keeps Channel 3 inside recall_memory instead of an agent grep
script, so event cards whose names live only in those lists are not grep-only.
"""

from __future__ import annotations

import re
from pathlib import Path

from .ids import BlockIndex, BlockRecord, staging_root

_STOP = {
    "the", "and", "what", "else", "did", "we", "already", "about", "how",
    "this", "that", "with", "from", "were", "was", "for", "you", "our",
}


def _match_variants(query: str) -> list[str]:
    """Keep content tokens so a sentence query can still hit after whole-query miss.

    Stopwords and tokens of length <= 2 would otherwise flood the any-token stage.
    """
    q = str(query or "").strip()
    if not q:
        return []
    variants = [q]
    tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", q)
    keep = [t for t in tokens if t.casefold() not in _STOP and len(t) > 2]
    if keep:
        or_q = " OR ".join(keep)
        if or_q not in variants:
            variants.append(or_q)
    return variants


def search_lexical(
    query: str,
    *,
    k: int = 8,
    staging: Path | None = None,
    tokenizer: str | None = None,
    db_path: Path | None = None,
    records: list[BlockRecord] | None = None,
    any_token: bool = True,
) -> list[dict[str, object]]:
    """Scan live cards so an alias, involves, or participant fragment can hit.

    Rank by kept-token hits, then newer day. bm25 stays lower-is-better for
    guidance scoring that still divides by min(bm25). Callers that already hold
    a BlockIndex pass records so handle_tool does not parse every daily twice.
    Matching includes involves and participants so event cards are not grep-only.
    Chat recall sets any_token=False so a one-token overlap cannot flood 140+
    cards; guidance keeps the default Stage 3 path for decision/procedure hits.
    """
    del tokenizer, db_path
    q = str(query or "").strip()
    if not q:
        return []
    root = staging_root(staging)
    rows = records if records is not None else BlockIndex(root).records
    tokens = re.findall(r"[A-Za-z0-9\u4e00-\u9fff]+", q)
    kept = [t for t in tokens if t.casefold() not in _STOP and len(t) > 2]
    q_fold = q.casefold()
    kept_fold = [t.casefold() for t in kept]
    scored: list[tuple[int, str, BlockRecord, str]] = []
    for rec in rows:
        if str(rec.parsed.get("status") or "").strip() == "rejected":
            continue
        parts = [rec.entity or "", rec.body or ""]
        raw_aliases = rec.parsed.get("entity_aliases")
        if isinstance(raw_aliases, list):
            parts.extend(str(alias or "") for alias in raw_aliases)
        parts.extend(rec.involves)
        parts.extend(rec.participants)
        haystack = "\n".join(parts).casefold()
        hit_count = sum(1 for token in kept_fold if token in haystack)
        scored.append((hit_count, rec.day or "", rec, haystack))
    id_query = q.casefold().startswith("mem-")
    stages = [
        [row for row in scored if q_fold in row[3]],
        [] if id_query else [row for row in scored if kept_fold and all(token in row[3] for token in kept_fold)],
    ]
    if any_token:
        stages.append(
            [] if id_query else [row for row in scored if kept_fold and row[0] > 0]
        )
    chosen: list[tuple[int, str, BlockRecord, str]] = []
    for stage in stages:
        if stage:
            chosen = stage
            break
    chosen.sort(key=lambda row: (row[0], row[1]), reverse=True)
    out: list[dict[str, object]] = []
    for i, (hit_count, day, rec, _haystack) in enumerate(chosen[: int(k)], start=1):
        out.append(
            {
                "id": rec.block_id,
                "day": day,
                "entity": rec.entity,
                "bm25": float(-hit_count),
                "rank": i,
                "channel": "fts5",
            }
        )
    return out
