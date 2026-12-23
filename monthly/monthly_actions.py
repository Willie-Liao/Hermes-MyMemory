"""Public monthly ops for the weekly bridge and recall lookups."""

from __future__ import annotations

import json
import math
import re
import statistics
import sys
import time
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

_monthly = Path(__file__).resolve().parent
_mymemory = _monthly.parent
for path in (_monthly, _mymemory):
    text = str(path)
    if text not in sys.path:
        sys.path.insert(0, text)

from monthly_notes import map_batch  # noqa: E402
from monthly_slice import (  # noqa: E402
    calendar_range,
    carry_card,
    mechanical_facts,
    pack_batches,
    previous_month_key,
    week_slices,
)
from monthly_schema import MAP_BATCH_TOKENS, REDUCE_MAX_TOKENS  # noqa: E402
from monthly_state import (  # noqa: E402
    atomic_json_write,
    month_file_path,
    monthly_config,
    monthly_staging_dir,
)
from monthly_synth import synthesize_month  # noqa: E402
from monthly_writer import load_month, write_month, loads  # noqa: E402
from worker_llm import format_token_line, sum_usage_after, usage_ledger_offset  # noqa: E402

_MONTH_KEY_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_GUIDANCE_GATE = 0.92
_GUIDANCE_EVENT_BETA = 0.95
_GUIDANCE_EVENT_CAP = 5
# Independent field floor from the field-minimum probe. A weighted total let one
# strong field carry a failed one, so each populated field has to clear this alone.
_FIELD_FLOOR = 0.20
_ACK_RE = re.compile(
    r"^(?:(?:哈|嗯|好|行|谢)+|可以|收到|了解|明白|ok|okay|thanks|thank you|got it|lol)"
    r"[!！.。,，~～…\s]*$",
    re.IGNORECASE,
)
_PILE_SHORT_CHARS = 24
# History mode had no labelled short lines (sources are wecom keys), so the
# margin and tau stay. The body bar is the same per-kind deviation cutoff.
_PILE_MARGIN = 0.10
_PILE_EPS_BITS = 0.15
_PILE_GAP_S = 600
_PILE_MAX_TURNS = 6
_PILE_TAU = 0.03
_GUIDANCE_KIND_SHARE = 8
_GUIDANCE_KIND_FLOOR = 2
_GUIDANCE_TIE_EPS = 0.01
_BAND_DECISIONS = 4
_BAND_PROCEDURES = 3
_BAND_SUMMARY = 8
_HELP = (
    "/monthly update [YYYY-MM]  refresh that month (default: current)\n"
    "/monthly show [YYYY-MM]    print story bullets and D/P guidance\n"
    "/monthly suggest YYYY-MM [YYYY-MM ...]  up to four months, then talk: "
    "create a skill, add, replace, or remove"
)


def parse_month_key(value: str | None) -> str | None:
    text = str(value or "").strip()
    if not _MONTH_KEY_RE.match(text):
        return None
    return text


_JUDGMENT_SECTIONS = (
    "user_image",
    "core_progress",
    "key_decisions",
    "key_procedures",
    "problems_and_risks",
    "next_month_focus",
    "comparison_with_last_month",
)


def reduce_resume_path(month_key: str) -> Path:
    """Keep a failed reduce beside the month so the next day patches only its gaps.

    The map cache is content-hashed notes. Mixing the synthesis into it would
    drop the gap list the clock needs.
    """
    return monthly_staging_dir() / ".reduce" / f"{month_key}.json"


def _positive_int(bag: dict[str, Any], key: str, default: int) -> int:
    try:
        value = int(bag.get(key))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _load_resume(month_key: str) -> dict[str, Any]:
    path = reduce_resume_path(month_key)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_resume(month_key: str, payload: dict[str, Any]) -> None:
    path = reduce_resume_path(month_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json_write(path, payload)


def _delete_resume(month_key: str) -> None:
    reduce_resume_path(month_key).unlink(missing_ok=True)


def generate_month(
    month_key: str | None,
    *,
    reason: str = "bridge",
    call_oneshot=None,
    force_refresh: bool = False,
    gaps_only: bool = False,
) -> dict[str, Any]:
    """Run map-reduce for one calendar month and keep every section that passed.

    An incomplete reduce used to drop the whole month, including sections that
    had already passed. A later retry then paid for those sections again.
    gaps_only patches the stored gaps and does not rerun the map. A failed
    decision scope must not leak into a partially published decision section.
    """
    del reason
    key = parse_month_key(month_key)
    if key is None:
        return {"outcome": "bad_month", "month": month_key or ""}
    bag = monthly_config()
    map_tokens = _positive_int(bag, "map_batch_tokens", MAP_BATCH_TOKENS)
    reduce_tokens = _positive_int(bag, "reduce_max_tokens", REDUCE_MAX_TOKENS)
    stored = _load_resume(key) if gaps_only else {}
    if gaps_only and not stored:
        return {
            "outcome": "ok",
            "month": key,
            "path": "",
            "map_calls": 0,
            "pending_sections": [],
            "usage": {"valid": True, "attempts": [], "gap_sections": []},
        }
    if gaps_only and not stored.get("merged"):
        gaps_only = False
        stored = {}
    if gaps_only:
        notes = [{"items": stored.get("notes") or [], "cache_hit": True}]
    else:
        slices = week_slices(key, types=frozenset({"decision", "procedure"}))
        batches = pack_batches(slices, max_tokens=map_tokens)
        notes = [
            map_batch(key, batch, call_oneshot=call_oneshot, force_refresh=force_refresh)
            for batch in batches
        ]
    facts = mechanical_facts(key)
    start, _end = calendar_range(key)
    carry = carry_card(previous_month_key(start))
    payload, usage = synthesize_month(
        key,
        notes,
        call_oneshot=call_oneshot,
        carry=carry,
        facts=facts,
        reduce_max_tokens=reduce_tokens,
        resume=stored if gaps_only else None,
    )
    gap_sections = [
        section
        for section in (usage.get("gap_sections") or [])
        if section in _JUDGMENT_SECTIONS
    ]
    passed = [section for section in _JUDGMENT_SECTIONS if section not in gap_sections]
    if usage.get("comparison_exempt"):
        passed = [section for section in passed if section != "comparison_with_last_month"]
    map_calls = 0 if gaps_only else sum(0 if n.get("cache_hit") else 1 for n in notes)
    resume_body = {
        "merged": usage.get("merged") or {},
        "gaps": list(usage.get("gaps") or []),
        "notes": list(usage.get("notes") or []),
    }
    if not usage.get("valid") and not passed:
        _save_resume(key, resume_body)
        return {
            "outcome": "incomplete",
            "month": key,
            "path": "",
            "map_calls": map_calls,
            "pending_sections": gap_sections,
            "usage": usage,
            "payload": payload.to_dict(),
        }
    previous = None
    try:
        previous = load_month(key)
    except (FileNotFoundError, OSError, ValueError):
        previous = None
    carried = {}
    if not usage.get("valid") and previous is not None:
        for section in gap_sections:
            carried[section] = getattr(previous, section)
    if "key_decisions" in gap_sections and any(
        str(gap).startswith("key_decisions[") and "].compatibility" in str(gap).split()[0]
        for gap in usage.get("gaps", ())
    ):
        carried.setdefault("key_decisions", ())
    payload = replace(
        payload,
        generator=replace(payload.generator, batch_tokens=map_tokens),
        pending_sections=tuple(gap_sections) if not usage.get("valid") else (),
        **carried,
    )
    if usage.get("valid"):
        _delete_resume(key)
        outcome = "ok"
    else:
        _save_resume(key, resume_body)
        outcome = "partial"
    from recall.ids import BlockIndex
    from recall.strength import strength_value

    evidence_store = BlockIndex(monthly_staging_dir().parent)

    def _from_evidence(row):
        cards = []
        for evidence_id in getattr(row, "evidence", ()) or ():
            rec = evidence_store.get(str(evidence_id))
            if rec is not None:
                cards.append(dict(rec.parsed))
        if cards:
            importance = math.floor(
                sum(int(card.get("importance") or 3) for card in cards) / len(cards) + 0.5
            )
        else:
            importance = 3
        updates: dict[str, Any] = {
            "importance": importance,
            "strength": strength_value(
                recall_n=0.0,
                first_seen=None,
                importance=importance,
                evidence=cards,
            ),
        }
        if cards and hasattr(row, "procedure_keywords"):
            try:
                from digest.digest_tools import union_procedure_keywords
            except ImportError:
                from digest_tools import union_procedure_keywords
            fresh = union_procedure_keywords(
                *(card.get("procedure_keywords") for card in cards)
            )
            if fresh:
                updates["procedure_keywords"] = tuple(fresh)
        return replace(row, **updates)

    prev_d = {row.id: row for row in previous.key_decisions} if previous is not None else {}
    prev_p = {row.id: row for row in previous.key_procedures} if previous is not None else {}

    def _kept(row, prev_rows):
        filled = _from_evidence(row)
        old = prev_rows.get(row.id)
        if old is None:
            return filled
        return replace(
            filled,
            recall_n=old.recall_n,
            last_recall_at=old.last_recall_at,
            first_seen=old.first_seen or filled.first_seen,
        )

    payload = replace(
        payload,
        key_decisions=tuple(_kept(row, prev_d) for row in payload.key_decisions),
        key_procedures=tuple(_kept(row, prev_p) for row in payload.key_procedures),
    )
    path = write_month(payload)
    return {
        "outcome": outcome,
        "month": key,
        "path": str(path),
        "map_calls": map_calls,
        "pending_sections": list(payload.pending_sections),
        "usage": usage,
        "payload": payload.to_dict(),
    }


def load_monthly_yaml(month_key: str | None = None) -> dict[str, Any]:
    """Return parsed YAML-as-JSON; missing file stays 404-equivalent."""
    key = parse_month_key(month_key)
    if key is None:
        return {"outcome": "bad_month", "month": month_key or ""}
    try:
        payload = load_month(key)
    except FileNotFoundError:
        return {"outcome": "missing", "month": key}
    return {"outcome": "ok", "month": key, "payload": payload.to_dict()}


def _month_folder(staging: Path | None) -> Path:
    if staging is not None:
        return Path(staging) / "monthly"
    return month_file_path("x").parent


def _iter_payloads(staging: Path | None = None):
    folder = _month_folder(staging)
    if not folder.is_dir():
        return
    for path in sorted(folder.glob("????-??.md"), reverse=True):
        try:
            yield loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, FileNotFoundError):
            continue


def _is_active_decision(row, superseded: set[str]) -> bool:
    if row.id in superseded:
        return False
    valid = str(row.valid_to or "").strip().casefold()
    return valid in {"", "open"}


def _tokens(text: str) -> set[str]:
    return {tok for tok in re.findall(r"[a-z0-9]+", (text or "").casefold()) if tok}


def _lexical_sim(query: str, candidate: str) -> float:
    qt, ct = _tokens(query), _tokens(candidate)
    if not qt or not ct:
        return 0.0
    return len(qt & ct) / len(qt | ct)


def _guidance_sim(
    query: str,
    candidate: str,
    query_vec: Sequence[float] | None,
    cand_vec: Sequence[float] | None,
    *,
    mean_dir: Sequence[float] | None = None,
) -> float:
    """Prefer an exact lexical match, then R2 cosine, and never a partial word score.

    The cosine gate sits far below 0.92. Returning leftover Jaccard when a
    vector is missing would let word overlap clear that gate with no embedding.
    """
    lexical = _lexical_sim(query, candidate)
    if lexical >= _GUIDANCE_GATE:
        return lexical
    if not query_vec or not cand_vec:
        return 0.0
    try:
        from recall.embed import _cosine

        return float(_cosine(query_vec, cand_vec, mean_dir=mean_dir))
    except Exception:
        return 0.0


def _populated_fields_clear(scores: Any, *, require: bool = False) -> bool:
    """Reject one weak field on its own so a strong task cannot cover a failed intent.

    An empty score map is a legacy card when no structured contract was required.
    When the contract is required, that absence is not a match.
    """
    if not isinstance(scores, Mapping):
        return not require
    populated: list[float] = []
    for field in ("task", "audience", "situation", "intent"):
        if field not in scores:
            continue
        value = scores[field]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        populated.append(float(value))
    if not populated:
        return not require
    return all(value >= _FIELD_FLOOR for value in populated)


def rank_monthly_guidance(
    query: str,
    *,
    staging: Path | None = None,
    limit: int = 8,
    store=None,
    scores_out: list[dict[str, Any]] | None = None,
    allow_topup: bool = True,
    query_vec: Sequence[float] | None = None,
    cache: dict[str, Any] | None = None,
    history: Sequence[tuple[float, str]] = (),
    now: float | None = None,
    mean_dir: Sequence[float] | None = None,
    stored_centroids: Mapping[str, Sequence[float]] | None = None,
    compatibility_check=None,
    mean_resolved: bool = False,
    scope_candidates=None,
) -> list[dict[str, Any]]:
    """Keep weak or inapplicable monthly guidance out of prefetch without changing offline probes.

    A fixed body floor kept the bulk of a kind. Each kind now drops scores under
    its own mean plus three deviations before any field is allowed to rescue it.
    When scope preparation is supplied, every populated field has to clear its
    own floor. Body rank then orders only those cards, so an outcome that
    resembles the message cannot rescue a different situation.
    Prefetch can supply a resolved empty mean so a cold cache is not read again.

    Decisions that merely pass the gate must not fill the block and hide a procedure
    for this message. Each kind keeps at most eight rows and at most half the
    caller's limit, so a sixteen-card tool request is eight decisions and eight
    procedures. A kind with fewer than two passing rows is topped up from below
    the gate so it is not absent.
    A procedure also carries its solution vector and a decision its context vector.
    The card score is the best of the index, that view, and the usage centroid, so
    a fix can admit a card whose trigger does not resemble the line. Usage is the
    centroid of capped events, not the single closest one. A stored centroid from
    the 01:00 cache is that same vector. An exact lexical match is the score, so
    a verbatim line is not replaced by a weaker cosine.
    A missing vector scores 0 so leftover word overlap cannot clear the cosine gate.
    A short line that misses is re-scored with earlier lines piled on. The daily
    fallback still sees only the latest line.
    """
    q = str(query or "").strip()
    if not q:
        return []

    def _damerau(left: str, right: str) -> int:
        """Count one adjacent swap as one edit so a reversed Chinese pair still hits.

        Distance above 1 is irrelevant here; longer gaps return 2 and do not match.
        """
        if left == right:
            return 0
        left_n, right_n = len(left), len(right)
        if abs(left_n - right_n) > 1:
            return 2
        previous_previous: list[int] | None = None
        previous = list(range(right_n + 1))
        for i, left_ch in enumerate(left, 1):
            current = [i]
            for j, right_ch in enumerate(right, 1):
                cost = 0 if left_ch == right_ch else 1
                best = min(
                    current[j - 1] + 1,
                    previous[j] + 1,
                    previous[j - 1] + cost,
                )
                if (
                    previous_previous is not None
                    and i > 1
                    and j > 1
                    and left_ch == right[j - 2]
                    and left[i - 2] == right_ch
                ):
                    best = min(best, previous_previous[j - 2] + 1)
                current.append(best)
            previous_previous, previous = previous, current
        return previous[-1]

    def _surface_hit(query_key: str, surface_key: str) -> bool:
        """Ignore a one-character surface so 写 cannot count as a canonical hit.

        The substring test used to run first, and a single character inside the
        query became a full hit that outranked cosine.
        """
        if not surface_key or not query_key:
            return False
        if len(surface_key) < 2:
            return False
        if surface_key in query_key or query_key == surface_key:
            return True
        lengths = {len(surface_key) - 1, len(surface_key), len(surface_key) + 1}
        for length in lengths:
            if length < 2 or length > len(query_key):
                continue
            for start in range(0, len(query_key) - length + 1):
                if _damerau(surface_key, query_key[start : start + length]) <= 1:
                    return True
        return False

    def _procedure_keyword_hits(text: str, keywords: Sequence[Any]) -> int:
        """Count distinct procedure keywords the line hits, including a one-step transposition.

        Decisions are not counted. An empty list stays on the cosine path.
        """
        from recall.normalize import entity_key

        query_key = entity_key(text)
        hits = 0
        for item in keywords or ():
            if not isinstance(item, Mapping):
                continue
            surfaces = [str(item.get("canonical") or "")]
            originals = item.get("originals") or ()
            if isinstance(originals, str):
                originals = [originals]
            surfaces.extend(str(surface) for surface in originals)
            if any(_surface_hit(query_key, entity_key(surface)) for surface in surfaces):
                hits += 1
        return hits

    pending: list[tuple[str, Any, Any, str, str]] = []
    for payload in _iter_payloads(staging):
        superseded = {sid for row in payload.key_decisions for sid in row.supersedes}
        for row in payload.key_decisions:
            if not _is_active_decision(row, superseded):
                continue
            pending.append(
                ("decision", payload, row, row.lookup_text(), row.lookup_text("context"))
            )
        for row in payload.key_procedures:
            pending.append(
                ("procedure", payload, row, row.lookup_text(), row.lookup_text("solution"))
            )
    try:
        from recall.embed_cache import load_cache, scale_block_id
    except Exception:
        load_cache = None
        scale_block_id = None
    if cache is None:
        resolved_cache: dict[str, Any] = {}
        if load_cache is not None:
            try:
                resolved_cache = load_cache()
            except Exception:
                resolved_cache = {}
    else:
        resolved_cache = cache
    if mean_dir is None and not mean_resolved:
        try:
            from recall.embed_cache import mean_direction

            resolved_mean = mean_direction(resolved_cache)
        except Exception:
            resolved_mean = None
    else:
        resolved_mean = list(mean_dir) if mean_dir is not None else None
    vectors: list[list[float] | None] = []
    view_vectors: list[list[float] | None] = []
    need_query = False

    def _cached_vec(kind_name: str, text: str, row, payload) -> list[float] | None:
        nonlocal need_query
        if scale_block_id is None or not str(text or "").strip():
            return None
        if _lexical_sim(q, text) >= _GUIDANCE_GATE:
            return None
        bid = scale_block_id(
            {
                "scale": "month",
                "kind": kind_name,
                "text": text.strip(),
                "mem_id": str(getattr(row, "id", "") or "").strip(),
                "month_key": str(getattr(payload, "key", "") or "").strip(),
            }
        )
        raw = (resolved_cache.get(bid) or {}).get("embedding") or []
        if not raw:
            return None
        need_query = True
        return list(raw)

    for kind, payload, row, text, view_text in pending:
        vectors.append(_cached_vec("dp", text, row, payload))
        view_kind = "dp_context" if kind == "decision" else "dp_solution"
        view_vectors.append(_cached_vec(view_kind, view_text, row, payload))
    targets: dict[str, list[str]] = {}
    if store is not None:
        from recall.tools import _capped_linked_events

        for _kind, _payload, row, _text, _view in pending:
            targets[str(row.id)] = [
                str(item) for item in (getattr(row, "evidence", ()) or ()) if str(item).strip()
            ]
        capped = _capped_linked_events(targets, store, cap=_GUIDANCE_EVENT_CAP)
        for recs in capped.values():
            for rec in recs:
                raw = (resolved_cache.get(rec.block_id) or {}).get("embedding") or []
                if raw:
                    need_query = True
                    break
            if need_query:
                break
    supplied_query = query_vec is not None
    resolved_query: list[float] | None = list(query_vec) if supplied_query else None
    if not supplied_query and need_query:
        try:
            from recall.embed import _encode_texts

            encoded = _encode_texts([q])
            if encoded and encoded[0]:
                resolved_query = list(encoded[0])
        except Exception:
            resolved_query = None
    evt_scores: dict[str, float] = {}
    if store is not None and resolved_query:
        from recall.tools import linked_event_scores

        evt_scores = linked_event_scores(
            resolved_query,
            targets,
            store,
            cap=_GUIDANCE_EVENT_CAP,
            cache=resolved_cache,
            mean_dir=resolved_mean,
            stored=stored_centroids,
        )
    from recall.strength import strength_value

    try:
        from recall.ids import BlockIndex

        evidence_index = store if store is not None else BlockIndex(_month_folder(staging).parent)
    except Exception:
        evidence_index = None

    def _cards_for(row) -> tuple[list[dict[str, Any]], int]:
        cards: list[dict[str, Any]] = []
        if evidence_index is not None:
            for evidence_id in getattr(row, "evidence", ()) or ():
                rec = evidence_index.get(str(evidence_id))
                if rec is not None:
                    cards.append(dict(rec.parsed))
        if cards:
            importance = math.floor(
                sum(int(card.get("importance") or 3) for card in cards) / len(cards) + 0.5
            )
        else:
            importance = 3
        return cards, importance

    passed: list[dict[str, Any]] = []
    scored_all: list[dict[str, Any]] = []
    below: dict[str, list[dict[str, Any]]] = {"decision": [], "procedure": []}
    all_sims: list[float] = []
    def _channels(
        qtext: str,
        qvec: list[float] | None,
        cand_vec: list[float] | None,
        text: str,
        view_vec: list[float] | None,
        view_text: str,
        row_id: str,
        use_scores: dict[str, float],
    ) -> tuple[float, float, float, float, float]:
        """Return sim, trigger, view, usage, and the discounted usage term.

        An exact lexical match on the index or the view is the score, so a
        verbatim line is not replaced by a weaker cosine. The view is the
        solution for a procedure and the context for a decision.
        """
        lexical = _lexical_sim(qtext, text)
        lexical_view = _lexical_sim(qtext, view_text) if str(view_text or "").strip() else 0.0
        s_use = float(use_scores.get(row_id, 0.0) or 0.0)
        lifted = _GUIDANCE_EVENT_BETA * s_use
        if lexical >= _GUIDANCE_GATE or lexical_view >= _GUIDANCE_GATE:
            return max(lexical, lexical_view), lexical, lexical_view, s_use, lifted
        s_trig = _guidance_sim(qtext, text, qvec, cand_vec, mean_dir=resolved_mean)
        s_view = (
            _guidance_sim(qtext, view_text, qvec, view_vec, mean_dir=resolved_mean)
            if view_vec or str(view_text or "").strip()
            else 0.0
        )
        sim = max(s_trig, s_view, lifted)
        return sim, s_trig, s_view, s_use, lifted

    def _via(kind: str, s_trig: float, s_view: float, lifted: float, sim: float) -> str:
        """Name the channel that admitted the card so a rescue is visible in the hit."""
        if s_view > s_trig and s_view >= lifted and sim != s_trig:
            return "solution" if kind == "procedure" else "context"
        if lifted > s_trig and lifted > s_view and sim != max(s_trig, s_view):
            return "event"
        return "index"

    deferred_scope = bool(scope_candidates is not None and getattr(scope_candidates, "prepare", None))
    for (kind, payload, row, text, view_text), cand_vec, view_vec in zip(
        pending, vectors, view_vectors
    ):
        sim, s_trig, s_view, s_use, lifted = _channels(
            q,
            resolved_query,
            cand_vec,
            text,
            view_vec,
            view_text,
            str(row.id),
            evt_scores,
        )
        all_sims.append(sim)
        if scores_out is not None:
            scores_out.append(
                {
                    "id": str(row.id),
                    "kind": kind,
                    "s_trig": s_trig,
                    "s_view": s_view,
                    "s_use": s_use,
                    "sim": sim,
                }
            )
        cards, importance = _cards_for(row)
        live = strength_value(
            recall_n=0.0,
            first_seen=None,
            importance=importance,
            evidence=cards,
        )
        year_s, _, mon_s = str(payload.key).partition("-")
        try:
            year_n, mon_n = int(year_s), int(mon_s)
        except ValueError:
            year_n, mon_n = 0, 0
        hit = {
            "kind": kind,
            "month": payload.key,
            "sim": sim,
            "s_trig": s_trig,
            "s_view": s_view,
            "s_use": s_use,
            "via": _via(kind, s_trig, s_view, lifted, sim),
            "rank": 0.8 * sim + 0.2 * (live / 10.0),
            "overlap": _lexical_sim(q, text),
            "row": row,
            "live": live,
            "importance": importance,
            "topup": False,
            "spill": False,
            "_year": year_n,
            "_mon": mon_n,
        }
        keywords = getattr(row, "procedure_keywords", ()) or ()
        if kind == "procedure" and cards:
            try:
                from digest.digest_tools import union_procedure_keywords
            except ImportError:
                from digest_tools import union_procedure_keywords
            fresh = union_procedure_keywords(
                *(card.get("procedure_keywords") for card in cards)
            )
            if fresh:
                keywords = tuple(fresh)
        keyword_n = (
            _procedure_keyword_hits(q, keywords) if kind == "procedure" else 0
        )
        hit["keyword_n"] = keyword_n
        if kind == "procedure":
            # One hit stays under a 0.05 cosine gap. The second and third hits
            # are where the weight shows up. A fourth hit does not add more.
            capped = min(int(keyword_n), 3)
            hit["rank"] = sim + 0.12 * (capped / 3.0) ** 2
        scored_all.append(hit)

    kind_sims: dict[str, list[float]] = {"decision": [], "procedure": []}
    for hit in scored_all:
        kind_sims[hit["kind"]].append(float(hit["sim"]))
    kind_cut: dict[str, float | None] = {}
    for kind_name, sims in kind_sims.items():
        if len(sims) < 2:
            kind_cut[kind_name] = None
        else:
            kind_cut[kind_name] = statistics.fmean(sims) + 3 * statistics.pstdev(sims)
    for hit in scored_all:
        cut = kind_cut[hit["kind"]]
        hit["threshold"] = cut
        if cut is not None and float(hit["sim"]) < cut:
            below[hit["kind"]].append(hit)
        else:
            passed.append(hit)

    def _rescore(qtext: str, qvec: list[float] | None) -> list[tuple]:
        evt: dict[str, float] = {}
        if store is not None and qvec:
            from recall.tools import linked_event_scores

            evt = linked_event_scores(
                qvec,
                targets,
                store,
                cap=_GUIDANCE_EVENT_CAP,
                cache=resolved_cache,
                mean_dir=resolved_mean,
                stored=stored_centroids,
            )
        scored: list[tuple] = []
        for (kind, payload, row, text, view_text), cand_vec, view_vec in zip(
            pending, vectors, view_vectors
        ):
            sim, s_trig, s_view, s_use, lifted = _channels(
                qtext, qvec, cand_vec, text, view_vec, view_text, str(row.id), evt
            )
            scored.append(
                (sim, s_trig, s_view, s_use, lifted, kind, payload, row, text)
            )
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored

    def _as_hit(parts: tuple, *, turns: int, piled: str) -> dict[str, Any]:
        sim, s_trig, s_view, s_use, lifted, kind, payload, row, text = parts
        cards, importance = _cards_for(row)
        live = strength_value(
            recall_n=0.0,
            first_seen=None,
            importance=importance,
            evidence=cards,
        )
        return {
            "kind": kind,
            "month": payload.key,
            "sim": sim,
            "s_trig": s_trig,
            "s_view": s_view,
            "s_use": s_use,
            "via": _via(kind, s_trig, s_view, lifted, sim),
            "rank": 0.8 * sim + 0.2 * (live / 10.0),
            "overlap": _lexical_sim(piled, text),
            "row": row,
            "live": live,
            "importance": importance,
            "topup": False,
            "turns": turns,
        }

    def _entropy(sims: list[float]) -> float:
        if not sims:
            return 0.0
        peak = max(sims)
        weights = [math.exp((score - peak) / _PILE_TAU) for score in sims]
        total = sum(weights) or 1.0
        entropy = 0.0
        for weight in weights:
            prob = weight / total
            if prob > 0.0:
                entropy -= prob * math.log(prob, 2)
        return entropy

    if deferred_scope and compatibility_check is not None:
        # Scope admission sees every active card. The body gate and the top-eight
        # shortlist both drop a situation match whose outcome text looks different.
        eligible_hits: list[dict[str, Any]] = []
        for hit in scored_all:
            row = hit["row"]
            eligible, scores = compatibility_check(
                f"month:{hit['month']}:{row.id}", getattr(row, "compatibility", None), q, resolved_query
            )
            if not eligible or not _populated_fields_clear(scores, require=True):
                continue
            hit["compatibility"] = scores
            eligible_hits.append(hit)
        scope_candidates.prepare(eligible_hits)
        passed = eligible_hits
        below["decision"] = []
        below["procedure"] = []
    elif not passed and history and len(q) <= _PILE_SHORT_CHARS:
        pile = [q]
        last_ts = float(now if now is not None else time.time())
        h_prev = _entropy(all_sims)
        try:
            from recall.embed import _encode_texts
        except Exception:
            _encode_texts = None
        for ts, line in history:
            if len(pile) >= _PILE_MAX_TURNS or last_ts - float(ts) > _PILE_GAP_S:
                break
            pile.append(str(line))
            last_ts = float(ts)
            if _encode_texts is None:
                break
            try:
                encoded = _encode_texts(["\n".join(pile)])
            except Exception:
                break
            if not encoded or not encoded[0]:
                break
            scored = _rescore("\n".join(pile), list(encoded[0]))
            if not scored:
                break
            best = scored[0][0]
            second = scored[1][0] if len(scored) > 1 else 0.0
            pile_kind = scored[0][5]
            pile_sims = [float(item[0]) for item in scored if item[5] == pile_kind]
            if len(pile_sims) < 2:
                pile_cut = None
            else:
                pile_cut = statistics.fmean(pile_sims) + 3 * statistics.pstdev(pile_sims)
            if (pile_cut is None or best >= pile_cut) and best - second >= _PILE_MARGIN:
                piled = "\n".join(pile)
                hit = _as_hit(scored[0], turns=len(pile), piled=piled)
                if compatibility_check is not None:
                    row = hit["row"]
                    eligible, scores = compatibility_check(
                        f"month:{hit['month']}:{row.id}", getattr(row, "compatibility", None), piled, encoded[0]
                    )
                    if not eligible:
                        return []
                    hit["compatibility"] = scores
                return [hit]
            h_now = _entropy([item[0] for item in scored])
            if h_prev - h_now <= _PILE_EPS_BITS:
                break
            h_prev = h_now
    if not passed:
        return []

    def _tie(hit: dict[str, Any]) -> tuple:
        """Order admitted cards by body rank so a field total cannot reorder them.

        A weighted scope score used to break the tie and let a weaker outcome
        pass the card whose body was the closer fix.
        """
        bucket = -math.floor((hit["rank"] / _GUIDANCE_TIE_EPS) + 1e-9)
        return (
            bucket,
            -hit["s_trig"],
            -hit["overlap"],
            -len(getattr(hit["row"], "evidence", ()) or ()),
            -hit["_year"],
            -hit["_mon"],
            hit["row"].id,
        )

    def _procedure_order(hit: dict[str, Any]) -> tuple:
        """Let a 0.053 keyword add pass a 0.05 cosine lead.

        The shared 0.01 rank bucket ties 0.853 with 0.850, then raw cosine
        undoes the second hit. Decisions stay on that bucket. Scope admission
        does not add another key in front of the body rank.
        """
        bucket, *rest = _tie(hit)
        return (bucket, -float(hit["rank"]), *rest)

    prefs = sorted((h for h in passed if h["kind"] == "decision"), key=_tie)
    procs = sorted((h for h in passed if h["kind"] == "procedure"), key=_procedure_order)
    below["decision"].sort(key=_tie)
    below["procedure"].sort(key=_procedure_order)
    if compatibility_check is not None and not deferred_scope:
        for candidates, order in ((prefs, _tie), (procs, _procedure_order)):
            admitted = []
            for hit in candidates[:8]:
                row = hit["row"]
                eligible, scores = compatibility_check(
                    f"month:{hit['month']}:{row.id}", getattr(row, "compatibility", None), q, resolved_query
                )
                if eligible and _populated_fields_clear(scores, require=False):
                    hit["compatibility"] = scores
                    admitted.append(hit)
            candidates[:] = sorted(admitted, key=order)
        # An automatic check cannot be bypassed by below-threshold quota fillers.
        allow_topup = False
    limit_n = max(1, int(limit))
    share = max(_GUIDANCE_KIND_FLOOR, min(_GUIDANCE_KIND_SHARE, limit_n // 2))
    chosen = {
        "decision": prefs[: min(share, len(prefs))],
        "procedure": procs[: min(share, len(procs))],
    }
    rest = prefs[len(chosen["decision"]) :] + procs[len(chosen["procedure"]) :]
    rest.sort(key=_tie)
    room = limit_n - (len(chosen["decision"]) + len(chosen["procedure"]))
    for hit in rest[: max(room, 0)]:
        hit["spill"] = True
        chosen[hit["kind"]].append(hit)

    def _top_up(kind: str, other: str) -> None:
        need = _GUIDANCE_KIND_FLOOR - len(chosen[kind])
        if need <= 0:
            return
        extras = below[kind][:need]
        spills = [h for h in chosen[other] if h.get("spill")]
        for hit in extras:
            hit["topup"] = True
            if spills:
                dropped = spills.pop()
                chosen[other].remove(dropped)
            elif (
                len(chosen["decision"]) + len(chosen["procedure"]) >= limit_n
                and len(chosen[other]) > _GUIDANCE_KIND_FLOOR
            ):
                chosen[other].pop()
            chosen[kind].append(hit)

    if allow_topup:
        _top_up("procedure", "decision")
        _top_up("decision", "procedure")
    chosen["decision"].sort(key=_tie)
    chosen["procedure"].sort(key=_procedure_order)
    ordered = chosen["decision"] + chosen["procedure"]
    for hit in ordered:
        hit.pop("spill", None)
        hit.pop("_year", None)
        hit.pop("_mon", None)
        hit.pop("keyword_n", None)
    return ordered[:limit_n]


def format_guidance_hits(hits: list[dict[str, Any]]) -> str:
    """Name the view that admitted the card so a solution or context hit is not read as the trigger.

    turns=N is on the header only when a short follow-up needed earlier lines.
    A single-line hit must keep the header the prefetch tests already match.
    Live strength is printed so the agent sees decay, not the value saved on the last stamp.
    The header tail comes from BAND_RECALL_RULES so the agent reads these rows as card
    text and does not re-recall them unless it needs evidence.
    """
    from recall.tools import BAND_RECALL_RULES

    if not hits:
        return ""
    turns = max((int(hit.get("turns") or 1) for hit in hits), default=1)
    prefix, hint = BAND_RECALL_RULES["guidance"].split(" — ", 1)
    header = prefix
    if turns >= 2:
        header += f"  turns={turns}"
    header += f" — {hint}"
    lines = [header]
    for hit in hits:
        row = hit["row"]
        live = float(hit.get("live") or 0.0)
        importance = int(hit.get("importance") or 3)
        via = str(hit.get("via") or "index")
        if hit["kind"] == "decision":
            extra = f" except {row.exceptions}" if row.exceptions else ""
            lines.append(
                f"- preference {row.id}  via={via}  context={row.context or '-'}  "
                f"{row.text}{extra}  strength={live:.2f} importance={importance}"
            )
        else:
            obs = "; ".join(row.obstacles) if row.obstacles else ""
            lines.append(
                f"- procedure {row.id}  via={via}  trigger={row.trigger or '-'}  "
                f"obstacles={obs or '-'}  solution={row.solution}  strength={live:.2f} importance={importance}"
            )
    return "\n".join(lines)


def _extra_evidence(row) -> str:
    """Append same-rule mates on the row line so Band D does not open a second indented block."""
    mates = [item for item in row.evidence if item and item != row.id]
    if not mates:
        return ""
    return " evidence: " + ", ".join(mates)


def _paint_payload(payload) -> list[str]:
    """One short line per key row so prefetch cannot glue a month of obstacles onto one mem-id."""
    start = str(payload.range.start or "").strip()[:10]
    end = str(payload.range.end or "").strip()[:10]
    lines = [f"### {payload.key}  {start}..{end}".rstrip()]
    for row in payload.summary[:_BAND_SUMMARY]:
        weeks = ", ".join(row.weeks) if row.weeks else ""
        suffix = f" ({weeks})" if weeks else ""
        lines.append(f"- {row.text}{suffix}")
    superseded = {sid for row in payload.key_decisions for sid in row.supersedes}
    decisions = [row for row in payload.key_decisions if _is_active_decision(row, superseded)]
    for row in decisions[:_BAND_DECISIONS]:
        lines.append(f"- preference {row.id} — {row.text}{_extra_evidence(row)}")
    for row in payload.key_procedures[:_BAND_PROCEDURES]:
        lines.append(f"- procedure {row.id} — {row.problem} — {row.solution}{_extra_evidence(row)}")
    return lines


def month_band(limit: int = 8, staging: Path | None = None) -> str:
    """Paint month stories like weekly Band C, then bounded active D/P for first-turn guidance.

    The header comes from BAND_RECALL_RULES so the agent sees which recall_memory
    arguments a month row maps to; /monthly show keeps the bare human header.
    """
    from recall.tools import BAND_RECALL_RULES

    lines: list[str] = []
    for payload in list(_iter_payloads(staging))[:limit]:
        painted = _paint_payload(payload)
        if len(painted) == 1 and not payload.summary and not payload.key_decisions and not payload.key_procedures:
            continue
        lines.extend(painted)
    if not lines:
        return ""
    return BAND_RECALL_RULES["months"] + "\n" + "\n".join(lines)


def _slash_usage_line(result: dict, offset: int, started: float) -> str:
    """Attach the same token line digest and weekly print after a model run."""
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else None
    if usage is None:
        usage = sum_usage_after(offset)
    seconds = result.get("seconds")
    if seconds is None:
        seconds = time.monotonic() - started
    return format_token_line(usage, float(seconds))


def handle_monthly(raw_args: str) -> str:
    """Slash/CLI dispatcher for update, show, and suggest — monthly has no UI lifecycle.

    Suggest prints a list and a conversation guide. Later edits happen in chat, so this
    dispatcher does not grow apply, drop, or confirm commands. Update always reruns the
    whole month and names any section that is still pending, so a second run does not
    look like it discarded the sections that passed.
    """
    tokens = str(raw_args or "").strip().split()
    if not tokens or tokens[0] in {"help", "-h", "--help"}:
        return _HELP
    cmd = tokens[0]
    rest = tokens[1] if len(tokens) > 1 else ""
    if cmd == "suggest":
        from monthly_suggest import suggest_from_tokens

        offset = usage_ledger_offset()
        started = time.monotonic()
        text = suggest_from_tokens(tokens[1:])
        return text + "\n" + _slash_usage_line({}, offset, started)
    if cmd == "update":
        key = parse_month_key(rest) if rest else date.today().strftime("%Y-%m")
        if rest and key is None:
            return f"bad month {rest!r}; expected YYYY-MM"
        offset = usage_ledger_offset()
        started = time.monotonic()
        result = generate_month(key, reason="slash", force_refresh=True)
        if result.get("outcome") == "bad_month":
            return f"bad month {rest!r}; expected YYYY-MM"
        pending = [str(item) for item in (result.get("pending_sections") or [])]
        extra = f"; pending: {', '.join(pending)}" if pending else ""
        return (
            f"updated {result.get('month')} ({result.get('outcome')}{extra})\n"
            + _slash_usage_line(result, offset, started)
        )
    if cmd == "show":
        key = parse_month_key(rest) if rest else date.today().strftime("%Y-%m")
        if rest and key is None:
            return f"bad month {rest!r}; expected YYYY-MM"
        try:
            payload = load_month(key)
        except FileNotFoundError:
            return f"missing {key}"
        pending = ""
        if payload.pending_sections:
            pending = "pending: " + ", ".join(payload.pending_sections) + "\n"
        return pending + "## Month summaries\n" + "\n".join(_paint_payload(payload))
    return _HELP


def lookup_by_id(mem_id: str) -> dict[str, Any] | None:
    """Find a stored decision, procedure, or progress item by id for the internal expand walk."""
    folder = month_file_path("x").parent
    if not folder.is_dir():
        return None
    needle = str(mem_id or "")
    for path in sorted(folder.glob("????-??.md")):
        try:
            payload = load_month(path.stem)
        except (OSError, ValueError, FileNotFoundError):
            continue
        for row in payload.key_decisions:
            if row.id == needle:
                return {"month": payload.key, "kind": "decision", "item": row}
        for row in payload.key_procedures:
            if row.id == needle:
                return {"month": payload.key, "kind": "procedure", "item": row}
        for row in payload.core_progress:
            if row.id == needle or needle in row.evidence:
                return {"month": payload.key, "kind": "progress", "item": row}
    return None


def lookup_by_entity(entity_key: str) -> list[dict[str, Any]]:
    """Return month rows for a canonical key so Channel 2 can hop across months."""
    folder = month_file_path("x").parent
    if not folder.is_dir():
        return []
    key = str(entity_key or "")
    hits: list[dict[str, Any]] = []
    for path in sorted(folder.glob("????-??.md")):
        try:
            payload = load_month(path.stem)
        except (OSError, ValueError, FileNotFoundError):
            continue
        for ent in payload.entities:
            if ent.key == key:
                hits.append({"month": payload.key, "entity": ent, "payload": payload})
                break
    return hits


def expand_from_block(mem_id: str) -> dict[str, Any]:
    """Depth-2 walk: daily id → core_progress → sibling week procedure ids."""
    hit = lookup_by_id(mem_id)
    if hit is None:
        folder = month_file_path("x").parent
        if folder.is_dir():
            for path in sorted(folder.glob("????-??.md")):
                try:
                    payload = load_month(path.stem)
                except (OSError, ValueError, FileNotFoundError):
                    continue
                for row in payload.core_progress:
                    if mem_id in row.evidence:
                        hit = {"month": payload.key, "kind": "progress", "item": row, "payload": payload}
                        break
                if hit:
                    break
    if hit is None:
        return {"ok": False, "error": "not_found"}
    item = hit["item"]
    sibling_ids: list[str] = []
    if getattr(item, "evidence", None):
        sibling_ids.extend(list(item.evidence))
    return {"ok": True, "progress": hit, "sibling_ids": sibling_ids}
