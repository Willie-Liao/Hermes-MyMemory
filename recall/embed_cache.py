"""Pre-computed embedding cache for Channel 4 recall.

Scans daily YAML cards plus monthly/weekly sidecar sentences, computes per-block
content hash, and caches GTE embeddings. Incremental update runs on the same
01:00 civil tick as daily cards (not 03:00).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("plugins.memory-embed-cache")

_CACHE_DIR_NAME = "embeddings"
_CACHE_FILE = "embed-cache.json"
_CACHE_META = "embed-cache-meta.json"
_BUILD_LOCK = "embed-cache.lock"
EMBED_TICK = (1, 0)
_DEFAULT_TZ_NAME = "Asia/Shanghai"

# Fields to include in content hash (semantic fields only)
_HASH_FIELDS = ("id", "type", "entity", "predicate", "confidence", "status", "related", "body")
_SCALE_HASH_FIELDS = (
    "scale",
    "kind",
    "weeks",
    "weekdays",
    "start",
    "mem_id",
    "week_key",
    "month_key",
)


def _hermes_home() -> Path:
    try:
        from hermes_constants import get_hermes_home
        return get_hermes_home()
    except Exception:
        val = (os.environ.get("HERMES_HOME") or "").strip()
        return Path(val).resolve() if val else Path.home() / ".hermes"


def _staging_root() -> Path:
    return _hermes_home() / "memories" / "staging"


def _cache_root() -> Path:
    return _hermes_home() / "memories" / _CACHE_DIR_NAME


def _embed_cache_tz() -> ZoneInfo:
    """Civil zone for the 01:00 retrieval-cache check: hermes_time, then config.yaml timezone.

    A bad IANA name must not take down the gateway. Digest is not imported.
    """
    try:
        from hermes_time import get_timezone

        resolved = get_timezone()
        if resolved is not None:
            return resolved
    except Exception:
        pass
    try:
        import yaml

        path = _hermes_home() / "config.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        name = str(data.get("timezone") or "").strip()
        if name:
            return ZoneInfo(name)
    except (ZoneInfoNotFoundError, OSError, TypeError, Exception):
        pass
    try:
        return ZoneInfo(_DEFAULT_TZ_NAME)
    except (ZoneInfoNotFoundError, Exception):
        return ZoneInfo("Etc/UTC")


def _as_local(now: datetime, tz: ZoneInfo) -> datetime:
    """Attach or convert ``now`` into ``tz`` so 01:00 math never mixes naive UTC."""
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def _next_embed_check_at(now: datetime, tz: ZoneInfo) -> datetime:
    """Next 01:00 in ``tz`` strictly after ``now`` so a 01:05 start waits until tomorrow."""
    local = _as_local(now, tz)
    today_tick = local.replace(
        hour=EMBED_TICK[0], minute=EMBED_TICK[1], second=0, microsecond=0
    )
    if local < today_tick:
        return today_tick
    return (local + timedelta(days=1)).replace(
        hour=EMBED_TICK[0], minute=EMBED_TICK[1], second=0, microsecond=0
    )


def _load_meta() -> dict[str, Any]:
    """Read embed-cache-meta.json so last_checked_on survives a no-op hash scan."""
    path = _cache_root() / _CACHE_META
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _text_for_frontmatter(content: str) -> str:
    """Give a missing opening fence so files the old split already hashed stay stable.

    Daily files that begin with ``id:`` have no leading ``---``. Prepending one
    lets the same fence matcher read them without changing their field text.
    """
    text = content.lstrip("\ufeff")
    if text.lstrip().startswith("---"):
        return text.lstrip()
    return "---\n" + text.lstrip()


def _parse_blocks_from_file(path: Path) -> list[dict[str, Any]]:
    """Parse every fenced card, including the first block of a file that opens with ---.

    A split on ``\\n---\\n`` left that opening fence glued to ``id:``, so the
    section failed the ``id:`` prefix check and the card never got a vector.
    """
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return []

    from recall.ids import iter_frontmatter_blocks

    blocks: list[dict[str, Any]] = []
    source_file = str(path.relative_to(_staging_root()))
    for parsed, body in iter_frontmatter_blocks(_text_for_frontmatter(content)):
        block_id = str(parsed.get("id", "")).strip()
        if not block_id:
            continue
        blocks.append({
            "id": block_id,
            "type": str(parsed.get("type", "")).strip(),
            "entity": str(parsed.get("entity", "")).strip(),
            "predicate": str(parsed.get("predicate", "")).strip(),
            "confidence": str(parsed.get("confidence", "")).strip(),
            "status": str(parsed.get("status", "")).strip(),
            "compatibility": parsed.get("compatibility"),
            "related": parsed.get("related", []),
            "body": body.strip()[:500],
            "source_file": source_file,
        })
    return blocks


def _compute_hash(block: dict[str, Any]) -> str:
    """Compute content hash from semantic fields."""
    parts = []
    fields = _HASH_FIELDS + (_SCALE_HASH_FIELDS if block.get("scale") else ())
    for field in fields:
        val = block.get(field, "")
        if field in {"related", "weeks", "weekdays", "evidence"} and isinstance(val, (list, tuple)):
            val = ",".join(str(v) for v in val)
        parts.append(f"{field}={val}")
    text = "\n".join(parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def scale_block_id(row: Mapping[str, Any] | dict[str, Any]) -> str:
    """Stable cache id so 01:00 re-embeds a sidecar sentence when its locator or text changes."""
    payload = {
        "scale": str(row.get("scale") or ("week" if row.get("week_key") else "month")),
        "kind": str(row.get("kind") or ""),
        "text": str(row.get("text") or row.get("body") or ""),
        "weeks": [str(w) for w in (row.get("weeks") or ())],
        "week_key": str(row.get("week_key") or ""),
        "month_key": str(row.get("month_key") or ""),
        "mem_id": str(row.get("mem_id") or ""),
        "start": str(row.get("start") or ""),
        "weekdays": [str(n) for n in (row.get("weekdays") or ())],
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "emb-scale:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _compose_embedding_text(block: dict[str, Any]) -> str:
    """Daily cards keep entity/type/predicate; sidecar scale rows embed the sentence only."""
    body = str(block.get("body") or "").strip()
    if block.get("scale"):
        return body
    parts = []
    entity = block.get("entity", "")
    if entity:
        parts.append(f"[{entity}]")
    btype = block.get("type", "")
    if btype:
        parts.append(f"({btype})")
    predicate = block.get("predicate", "")
    if predicate:
        parts.append(predicate)
    if body:
        parts.append(body)
    return " ".join(parts)


def _procedure_view_blocks(block: dict[str, Any]) -> list[dict[str, Any]]:
    """Give a slotted daily procedure its own obstacle and solution vectors.

    The full card stays under the raw id for normal recall. Guidance then
    scores the slots separately, and a body without Obstacle:/Solution: keeps
    that single vector instead of inventing empty views.
    """
    if str(block.get("type") or "") != "procedure":
        return []
    digest = Path(__file__).resolve().parent.parent / "digest"
    if str(digest) not in sys.path:
        sys.path.insert(0, str(digest))
    try:
        from digest_tools import parse_rendered_body_slots
    except Exception:
        return []
    try:
        slots = dict(parse_rendered_body_slots("procedure", str(block.get("body") or "")) or {})
    except Exception:
        return []
    views: list[dict[str, Any]] = []
    mem_id = str(block.get("id") or "").strip()
    for kind in ("obstacle", "solution"):
        text = str(slots.get(kind) or "").strip()
        if not text or not mem_id:
            continue
        bid = scale_block_id({"scale": "day", "kind": kind, "mem_id": mem_id})
        views.append(
            {
                "id": bid,
                "type": "",
                "entity": "",
                "predicate": "",
                "body": text,
                "scale": "day",
                "kind": kind,
                "mem_id": mem_id,
                "source_file": str(block.get("source_file") or ""),
            }
        )
    return views


def _sidecar_scale_blocks() -> dict[str, dict[str, Any]]:
    """Month/week sidecar sentences share the daily 01:00 incremental_update pass.

    Solution and context rows ride along so guidance can load them by id. Channel 4
    still asks for the locator bag without those views.
    """
    try:
        from .tools import collect_month_scale_rows, collect_week_scale_rows
    except Exception:
        return {}
    root = _staging_root()
    out: dict[str, dict[str, Any]] = {}
    for row in collect_month_scale_rows(root, views=True):
        item = dict(row)
        item.setdefault("scale", "month")
        bid = scale_block_id(item)
        out[bid] = {
            "id": bid,
            "type": "",
            "entity": "",
            "predicate": "",
            "body": str(item.get("text") or ""),
            "scale": "month",
            "kind": item.get("kind") or "",
            "compatibility": item.get("compatibility"),
            "weeks": list(item.get("weeks") or ()),
            "mem_id": str(item.get("mem_id") or ""),
            "month_key": str(item.get("month_key") or ""),
            "source_file": f"monthly/{item.get('month_key') or ''}.md",
        }
    for row in collect_week_scale_rows(root):
        item = dict(row)
        item.setdefault("scale", "week")
        bid = scale_block_id(item)
        out[bid] = {
            "id": bid,
            "type": "",
            "entity": "",
            "predicate": "",
            "body": str(item.get("text") or ""),
            "scale": "week",
            "kind": item.get("kind") or "",
            "week_key": str(item.get("week_key") or ""),
            "start": str(item.get("start") or ""),
            "weekdays": list(item.get("weekdays") or ()),
            "source_file": f"weekly/{item.get('week_key') or ''}.md",
        }
    return out


def scan_all_blocks() -> dict[str, dict[str, Any]]:
    """Scan daily YAML cards plus monthly/weekly sidecar sentences for the 01:00 cache."""
    root = _staging_root()
    all_blocks: dict[str, dict[str, Any]] = {}

    daily_dir = root / "daily"
    if daily_dir.is_dir():
        for f in sorted(daily_dir.glob("*.md")):
            for block in _parse_blocks_from_file(f):
                all_blocks[block["id"]] = block
                for view in _procedure_view_blocks(block):
                    all_blocks[view["id"]] = view

    weekly_dir = root / "weekly"
    if weekly_dir.is_dir():
        for f in sorted(weekly_dir.glob("*.md")):
            for block in _parse_blocks_from_file(f):
                all_blocks[block["id"]] = block

    all_blocks.update(_sidecar_scale_blocks())
    return all_blocks


_cache_lock = threading.Lock()
_embed_clock_stop = threading.Event()
_embed_clock_thread: threading.Thread | None = None
_CACHE_MEMO: dict[str, dict[str, Any]] | None = None
_CACHE_MEMO_KEY: tuple[str, float] | None = None
_CACHE_IDS: list[str] = []
_CACHE_MATRIX: Any = None


def _numeric_vector(value: Any) -> list[float] | None:
    """Accept only a non-empty list of numbers so a bad cache row cannot define the axis."""
    if not isinstance(value, list) or not value:
        return None
    out: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        out.append(float(item))
    return out


def _mean_of_embeddings(cache: Mapping[str, Any]) -> tuple[list[float] | None, float | None]:
    """Unit mean of cached vectors, plus the length of that mean before normalisation.

    The length is the cone strength. A zero-length mean is not an axis, so both
    values stay None and R2 falls back to plain cosine.
    """
    rows: list[list[float]] = []
    width: int | None = None
    for row in cache.values():
        if not isinstance(row, dict):
            continue
        vec = _numeric_vector(row.get("embedding"))
        if vec is None:
            continue
        if width is None:
            width = len(vec)
        if len(vec) != width:
            continue
        rows.append(vec)
    if not rows or width is None:
        return None, None
    acc = [0.0] * width
    scale = 1.0 / len(rows)
    for vec in rows:
        for index, value in enumerate(vec):
            acc[index] += value
    mean = [value * scale for value in acc]
    norm = math.sqrt(sum(value * value for value in mean))
    if norm <= 0.0:
        return None, None
    return [value / norm for value in mean], norm


def mean_direction(
    cache: dict[str, Any] | None = None, metadata: dict[str, Any] | None = None,
) -> list[float] | None:
    """Reuse the request's cache snapshot so R2 needn't decode metadata twice.

    Prefer the 01:00 ``mean_dir`` when its width matches this cache. Recompute
    when that vector is missing or stale, so a query before the next rebuild
    still projects. An empty cache returns None and scoring stays plain cosine.
    """
    if cache is None:
        cache = load_cache()
    width: int | None = None
    for row in cache.values():
        if not isinstance(row, dict):
            continue
        vec = _numeric_vector(row.get("embedding"))
        if vec is not None:
            width = len(vec)
            break
    stored = _numeric_vector((_load_meta() if metadata is None else metadata).get("mean_dir"))
    if width is not None and stored is not None and len(stored) == width and all(map(math.isfinite, stored)):
        return stored
    direction, _norm = _mean_of_embeddings(cache)
    return direction


def _invalidate_cache_memo() -> None:
    """Drop the in-process cache so the next search cannot score a replaced file."""
    global _CACHE_MEMO, _CACHE_MEMO_KEY, _CACHE_IDS, _CACHE_MATRIX
    _CACHE_MEMO = None
    _CACHE_MEMO_KEY = None
    _CACHE_IDS = []
    _CACHE_MATRIX = None


def load_cache() -> dict[str, dict[str, Any]]:
    """Reuse the parsed embed-cache.json so a hot search does not decode JSON again.

    The 11 callers still receive a dict of block rows. A path or mtime change,
    including save_cache, forces a reload.
    """
    global _CACHE_MEMO, _CACHE_MEMO_KEY, _CACHE_IDS, _CACHE_MATRIX
    cache_path = _cache_root() / _CACHE_FILE
    if not cache_path.is_file():
        _invalidate_cache_memo()
        return {}
    try:
        stamp = cache_path.stat().st_mtime
    except OSError:
        stamp = 0.0
    key = (str(cache_path), stamp)
    with _cache_lock:
        if _CACHE_MEMO is not None and _CACHE_MEMO_KEY == key:
            return _CACHE_MEMO
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        blocks = data.get("blocks", {})
        if not isinstance(blocks, dict):
            blocks = {}
    except Exception as exc:
        logger.warning("embed cache load failed: %s", exc)
        return {}
    ids: list[str] = []
    rows: list[list[float]] = []
    width: int | None = None
    for block_id, entry in blocks.items():
        if not isinstance(entry, dict):
            continue
        vec = _numeric_vector(entry.get("embedding"))
        if vec is None:
            continue
        if width is None:
            width = len(vec)
        if len(vec) != width:
            continue
        ids.append(str(block_id))
        rows.append(vec)
    matrix = None
    if rows:
        try:
            import numpy as np

            matrix = np.asarray(rows, dtype="float64")
        except Exception:
            matrix = None
    with _cache_lock:
        _CACHE_MEMO = blocks
        _CACHE_MEMO_KEY = key
        _CACHE_IDS = ids
        _CACHE_MATRIX = matrix
    return blocks


def parse_embedding_slot(value: object) -> Literal["true", "false"]:
    """Coerce YAML/JSON None and booleans to the weekly/monthly string slot.

    Unquoted YAML `true` becomes Python True; leaving that as None made the
    roster look un-embedded after a successful 01:00 cache fill.
    """
    if value is True or value == "true":
        return "true"
    return "false"


def blocks_embedded(
    block_ids: Sequence[str], cache: dict[str, dict[str, Any]] | None = None
) -> Literal["true", "false"]:
    """Mark an entity embedded only when every linked daily mem-id has a vector.

    An empty id list is not embedded yet — otherwise a roster row with no
    week_blocks would dump as true and hide a skipped Channel 4 pass.
    """
    ids = [str(i).strip() for i in block_ids if str(i).strip()]
    if not ids:
        return "false"
    rows = load_cache() if cache is None else cache
    for bid in ids:
        vec = (rows.get(bid) or {}).get("embedding") or []
        if not vec:
            return "false"
    return "true"


def monthly_entity_embedded(
    key: str,
    weeks: Sequence[str],
    cache: dict[str, dict[str, Any]] | None = None,
) -> Literal["true", "false"]:
    """Union week_blocks for the same entity key across listed week sidecars.

    A missing week file is false so monthly cannot claim true while weekly
    YAML was never written (or still has embedding: null).
    """
    ids: list[str] = []
    root = _staging_root()
    try:
        wdir = Path(__file__).resolve().parent.parent / "weekly"
        if str(wdir) not in sys.path:
            sys.path.insert(0, str(wdir))
        from weekly_json import load_sidecar
    except Exception:
        return "false"
    want = str(key or "").strip()
    for week in weeks:
        stem = str(week).strip()
        if not stem:
            continue
        path = root / "weekly" / f"{stem}.md"
        try:
            obj = load_sidecar(path)
        except Exception:
            return "false"
        for ent in obj.get("entities") or []:
            if not isinstance(ent, dict):
                continue
            if str(ent.get("key") or "") != want:
                continue
            ids.extend(
                str(b).strip()
                for b in (ent.get("week_blocks") or ())
                if str(b).strip()
            )
    return blocks_embedded(ids, cache)


def save_cache(blocks: dict[str, dict[str, Any]], meta: dict[str, Any] | None = None) -> None:
    """Write embed-cache.json and drop the memo so the next load sees the new vectors."""
    cache_dir = _cache_root()
    cache_dir.mkdir(parents=True, exist_ok=True)
    
    cache_path = cache_dir / _CACHE_FILE
    data = {"blocks": blocks}
    cache_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    
    if meta:
        meta_path = cache_dir / _CACHE_META
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _invalidate_cache_memo()


def incremental_update(
    encode_fn=None,
    force: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Refresh content-addressed vectors without adding compatibility to the search corpus.

    Clock callers pass civil ``now`` so Channel 4 stays off the query path:
    skip before 01:00 in the configured zone, and at most once per civil day.
    ``now is None`` is a full hash pass for tests and a manual rebuild.
    """
    from .embed import _encode_texts

    if encode_fn is None:
        encode_fn = _encode_texts

    stats: dict[str, Any] = {
        "total": 0,
        "embedded": 0,
        "skipped": 0,
        "removed": 0,
    }
    stamp_day: str | None = None
    if now is not None:
        tz = _embed_cache_tz()
        local = _as_local(now, tz)
        stamp_day = local.date().isoformat()
        if (local.hour, local.minute) < EMBED_TICK:
            stats["outcome"] = "idle"
            return stats
        if _load_meta().get("last_checked_on") == stamp_day:
            stats["outcome"] = "idle"
            return stats

    all_blocks = scan_all_blocks()
    cache = load_cache() if not force else {}

    to_embed: list[dict[str, Any]] = []
    for block_id, block in all_blocks.items():
        current_hash = _compute_hash(block)
        cached = cache.get(block_id)
        if cached and cached.get("hash") == current_hash and not force:
            continue
        to_embed.append(block)

    removed_ids = set(cache.keys()) - set(all_blocks.keys())

    stats = {
        "total": len(all_blocks),
        "embedded": len(to_embed),
        "skipped": len(all_blocks) - len(to_embed),
        "removed": len(removed_ids),
    }

    compatibility_fields = ("task", "audience", "situation", "intent")
    old_scopes = _load_meta().get("compatibility") if not force else None
    if not isinstance(old_scopes, dict):
        old_scopes = {}
    scoped: dict[str, dict[str, Any]] = {}
    pending_scope: list[tuple[str, str, str]] = []
    for block_id, block in all_blocks.items():
        scope = block.get("compatibility")
        if not isinstance(scope, dict):
            continue
        if block.get("scale") == "month" and block.get("kind") == "dp":
            card_id = f"month:{block['month_key']}:{block['mem_id']}"
        elif block.get("type") in {"decision", "decision_constraint", "procedure"} and str(block.get("source_file", "")).startswith("daily/"):
            card_id = block_id
        else:
            continue
        parent_hash = hashlib.sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        entry = scoped.setdefault(card_id, {"hash": parent_hash, "model": "gte-multilingual-base", "vectors": {}})
        prior = old_scopes.get(card_id) or {}
        for field in compatibility_fields:
            text = scope.get(field)
            if not isinstance(text, str) or not text.strip() or text.strip().casefold() == "any":
                continue
            field_hash = hashlib.sha256(text.strip().encode()).hexdigest()
            previous = (prior.get("vectors") or {}).get(field) or {}
            if prior.get("model") == entry["model"] and previous.get("hash") == field_hash and previous.get("vector"):
                entry["vectors"][field] = previous
            else:
                pending_scope.append((card_id, field, text.strip()))
    if pending_scope:
        try:
            vectors = encode_fn([text for _, _, text in pending_scope])
            if len(vectors) != len(pending_scope):
                raise ValueError("compatibility embedding batch size mismatch")
            for (card_id, field, text), vector in zip(pending_scope, vectors):
                scoped[card_id]["vectors"][field] = {"hash": hashlib.sha256(text.encode()).hexdigest(), "vector": vector}
        except Exception:
            logger.exception("compatibility vectors unavailable; retry on next refresh")
    if not to_embed and not removed_ids and scoped == old_scopes:
        logger.info("embed cache: no changes, skip update")
        if stamp_day is not None:
            _stamp_last_checked(load_cache(), stamp_day)
        return stats
    
    # Encode new/changed blocks
    new_embeddings: dict[str, dict[str, Any]] = {}
    if to_embed:
        texts = [_compose_embedding_text(b) for b in to_embed]
        try:
            vectors = encode_fn(texts)
        except Exception as exc:
            logger.error("embed cache encode failed: %s", exc)
            return stats
        
        if len(vectors) == len(to_embed):
            for block, vec in zip(to_embed, vectors):
                block_id = block["id"]
                new_embeddings[block_id] = {
                    "hash": _compute_hash(block),
                    "embedding": vec,
                    "source_file": block.get("source_file", ""),
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                }
            stats["embedded"] = len(new_embeddings)
    
    # Merge: keep unchanged from cache, add new, remove deleted
    with _cache_lock:
        merged: dict[str, dict[str, Any]] = {}
        for block_id, block in all_blocks.items():
            if block_id in new_embeddings:
                merged[block_id] = new_embeddings[block_id]
            elif block_id in cache:
                merged[block_id] = cache[block_id]
        
        meta = {
            "version": 1,
            "model": "gte-multilingual-base",
            "dim": 768,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "total_blocks": len(merged),
        }
        direction, norm = _mean_of_embeddings(merged)
        if direction is not None and norm is not None:
            meta["mean_dir"] = direction
            meta["mean_norm"] = norm
        if stamp_day is not None:
            meta["last_checked_on"] = stamp_day
        centroids: dict[str, list[float]] = {}
        try:
            import sys

            from .ids import BlockIndex
            from .tools import _is_rejected, linked_event_scores

            store = BlockIndex(_staging_root())
            targets: dict[str, list[str]] = {}
            for rec in store.records:
                if rec.item_type not in {"decision", "procedure"} or _is_rejected(rec):
                    continue
                targets[rec.block_id] = [rec.block_id]
            mdir = Path(__file__).resolve().parent.parent / "monthly"
            if str(mdir) not in sys.path:
                sys.path.insert(0, str(mdir))
            from monthly_actions import (  # noqa: E402
                _GUIDANCE_EVENT_CAP,
                _is_active_decision,
                _iter_payloads,
            )

            for payload in _iter_payloads(_staging_root()):
                superseded = {
                    sid for row in payload.key_decisions for sid in row.supersedes
                }
                rows = [
                    row
                    for row in payload.key_decisions
                    if _is_active_decision(row, superseded)
                ]
                rows.extend(list(payload.key_procedures))
                for row in rows:
                    targets[str(row.id)] = [
                        str(item)
                        for item in (getattr(row, "evidence", ()) or ())
                        if str(item).strip()
                    ]
            linked_event_scores(
                None,
                targets,
                store,
                cap=_GUIDANCE_EVENT_CAP,
                cache=merged,
                mean_dir=direction,
                centroids_out=centroids,
            )
        except Exception:
            logger.exception("guidance centroid rebuild failed")
            previous = _load_meta().get("centroids")
            if isinstance(previous, dict):
                centroids = previous
        meta["centroids"] = centroids
        if scoped:
            meta["compatibility"] = scoped
        save_cache(merged, meta)
    
    logger.info(
        "embed cache updated: total=%d embedded=%d skipped=%d removed=%d",
        stats["total"], stats["embedded"], stats["skipped"], stats["removed"],
    )
    return stats


def _stamp_last_checked(blocks: dict[str, dict[str, Any]], stamp_day: str) -> None:
    """Persist last_checked_on after a no-op scan so the 01:00 clock does not re-encode."""
    meta = dict(_load_meta())
    meta["last_checked_on"] = stamp_day
    meta.setdefault("version", 1)
    meta.setdefault("model", "gte-multilingual-base")
    meta.setdefault("dim", 768)
    meta["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    meta["total_blocks"] = len(blocks)
    save_cache(blocks, meta)


def start_embed_cache_clock_thread() -> None:
    """Arm the retrieval-cache 01:00 sleeper without sharing the digest clock.

    Pytest must not catch-up-encode live staging from unrelated initialize tests.
    """
    global _embed_clock_thread
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if _embed_clock_thread is not None and _embed_clock_thread.is_alive():
        return
    _embed_clock_stop.clear()
    _embed_clock_thread = threading.Thread(
        target=_embed_cache_clock_loop,
        name="memory-embed-cache-clock",
        daemon=True,
    )
    _embed_clock_thread.start()


def stop_embed_cache_clock_thread() -> None:
    """Pytest-only stop so production daemons keep ticking."""
    global _embed_clock_thread
    _embed_clock_stop.set()
    thread = _embed_clock_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)
    _embed_clock_thread = None


def _embed_cache_clock_loop() -> None:
    """Sleep until the next configured-zone 01:00; catch up if Hermes started later."""
    while not _embed_clock_stop.is_set():
        try:
            tz = _embed_cache_tz()
            local = datetime.now(tz)
            today = local.date().isoformat()
            if (local.hour, local.minute) >= EMBED_TICK and _load_meta().get(
                "last_checked_on"
            ) != today:
                incremental_update(now=local)
            local = datetime.now(tz)
            nxt = _next_embed_check_at(local, tz)
            delay = max(0.0, (nxt - local).total_seconds())
            if _embed_clock_stop.wait(delay):
                break
        except Exception as exc:
            logger.warning("embed cache clock: %s", exc)
            if _embed_clock_stop.wait(60.0):
                break


def search_cache(
    query_vector: list[float],
    k: int = 10,
    cosine_floor: float = 0.30,
) -> list[tuple[str, float, dict[str, Any]]]:
    """Search cached embeddings by cosine similarity.
    
    Returns: list of (block_id, cosine_score, cache_entry) sorted by score desc.
    """
    cache = load_cache()
    if not cache:
        return []

    qv = query_vector
    n = len(qv)
    if n == 0:
        return []

    results: list[tuple[str, float, dict[str, Any]]] = []
    matrix = _CACHE_MATRIX
    ids = list(_CACHE_IDS)
    if matrix is not None and ids:
        try:
            import numpy as np

            q = np.asarray([float(x) for x in qv], dtype="float64")
            width = min(int(matrix.shape[1]), int(q.shape[0]))
            if width <= 0:
                return []
            q = q[:width]
            mat = matrix[:, :width]
            qnorm = float(np.linalg.norm(q))
            if qnorm == 0.0:
                return []
            vnorm = np.linalg.norm(mat, axis=1)
            dots = mat @ q
            for block_id, score, norm in zip(ids, dots, vnorm):
                if float(norm) == 0.0:
                    continue
                cosine = float(score) / (qnorm * float(norm))
                if cosine >= cosine_floor:
                    entry = cache.get(block_id) or {}
                    results.append((block_id, cosine, entry))
            results.sort(key=lambda x: x[1], reverse=True)
            return results[:k]
        except Exception:
            results = []

    qnorm = sum(float(qv[i]) ** 2 for i in range(n)) ** 0.5
    if qnorm == 0.0:
        return []
    for block_id, entry in cache.items():
        vec = entry.get("embedding", [])
        if len(vec) < n:
            continue
        dot = sum(float(qv[i]) * float(vec[i]) for i in range(n))
        vnorm = sum(float(vec[i]) ** 2 for i in range(n)) ** 0.5
        if vnorm == 0.0:
            continue
        score = dot / (qnorm * vnorm)
        if score >= cosine_floor:
            results.append((block_id, score, entry))

    results.sort(key=lambda x: x[1], reverse=True)
    return results[:k]
