"""Time explicit monthly guidance on labelled queries.

Prints counts and stage times only. Card text stays out of this log.
Not an install test: install.sh excludes scripts/eval_*.py.
"""

from __future__ import annotations

import importlib.util
import json
import os
import statistics
import sys
import time
from pathlib import Path

from recall.tools import monthly_guidance

_spec = importlib.util.spec_from_file_location(
    "eval_recall_sufficiency",
    Path(__file__).resolve().parent / "eval_recall_sufficiency.py",
)
_mod = importlib.util.module_from_spec(_spec)
assert _spec is not None and _spec.loader is not None
_spec.loader.exec_module(_mod)
_GUIDANCE_PAIRS = _mod._GUIDANCE_PAIRS


def _cases() -> list[tuple[str, str, bool]]:
    """Flatten labelled pairs into (card id, query, should-hit) without copying card text."""
    rows: list[tuple[str, str, bool]] = []
    for _split, families in _GUIDANCE_PAIRS.items():
        for _family, _domain, card_id, pairs in families:
            for positive, negative in pairs:
                rows.append((card_id, positive, True))
                rows.append((card_id, negative, False))
    return rows


def main() -> None:
    staging = Path(os.environ.get("MYMEMORY_STAGING") or Path.home() / ".hermes" / "memories" / "staging")
    limit = int(os.environ.get("MYMEMORY_GUIDANCE_EVAL_LIMIT") or "0")
    cases = _cases()
    if limit > 0:
        cases = cases[:limit]
    selected = 0
    empty = 0
    positives = 0
    target_in_shortlist = 0
    target_selected = 0
    target_first = 0
    negatives = 0
    negative_kept_out = 0
    stage_totals: dict[str, list[float]] = {}
    totals: list[float] = []
    for index, (card_id, query, positive) in enumerate(cases, start=1):
        started = time.perf_counter()
        raw = monthly_guidance(query, staging=staging)
        elapsed = (time.perf_counter() - started) * 1000
        totals.append(elapsed)
        payload = json.loads(raw)
        cards = payload.get("cards") or []
        ids = [str(card.get("id") or "") for card in cards]
        shortlist_ids = [str(item) for item in payload.get("shortlist_ids") or []]
        if positive:
            positives += 1
            if card_id in shortlist_ids:
                target_in_shortlist += 1
            if card_id in ids:
                target_selected += 1
            if ids and ids[0] == card_id:
                target_first += 1
        else:
            negatives += 1
            if card_id not in ids:
                negative_kept_out += 1
        selected += len(ids)
        if not ids:
            empty += 1
        for key, value in (payload.get("timings_ms") or {}).items():
            try:
                stage_totals.setdefault(str(key), []).append(float(value))
            except (TypeError, ValueError):
                continue
        if payload.get("reranker_status") not in {"ok", "skipped", "unavailable", "malformed"}:
            raise SystemExit("unexpected reranker status")
        print(
            f"case {index} status={payload.get('reranker_status')} "
            f"profile={payload.get('profile_status')} selected={len(ids)} ms={elapsed:.0f}",
            file=sys.stderr,
        )
    summary = {
        "cases": len(cases),
        "positives": positives,
        "target_in_shortlist": target_in_shortlist,
        "target_selected": target_selected,
        "target_first": target_first,
        "negatives": negatives,
        "negative_kept_out": negative_kept_out,
        "mean_selected": round(selected / len(cases), 3) if cases else 0,
        "empty": empty,
        "mean_total_ms": round(statistics.fmean(totals), 1) if totals else 0,
        "stages_mean_ms": {
            key: round(statistics.fmean(values), 1) for key, values in sorted(stage_totals.items())
        },
        "prior_embedding_first": "2/39",
        "prior_rerank_first": "11/39",
    }
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
