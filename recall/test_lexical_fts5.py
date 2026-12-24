from __future__ import annotations

from recall.conftest import SEED, _block
from recall.lexical import search_lexical


CUTLERY = "mem-2026-12-11-event-339e13ba5db0"
KITTY_BOTH = "mem-2026-12-15-event-aaaaaaaaaaaa"
KITTY_ONLY = "mem-2026-12-14-event-bbbbbbbbbbbb"
OLDER_TIE = "mem-2026-12-10-fact-cccccccccccc"
NEWER_TIE = "mem-2026-12-16-fact-dddddddddddd"
REJECTED = "mem-2026-08-21-fact-eeeeeeeeeeee"


def _write_scan_staging(root):
    daily = root / "daily"
    daily.mkdir(parents=True)
    (root / "weekly").mkdir()
    (root / "monthly").mkdir()
    (daily / "2026-12-11.md").write_text(
        _block(
            mem_id=CUTLERY,
            type_="event",
            entity="cutlery return reminder",
            body="Beginning: asked to return the dishes; Course: logged; Outcome: noted.",
            extra="entity_aliases: [还餐具提醒]\n",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-14.md").write_text(
        _block(
            mem_id=KITTY_ONLY,
            type_="event",
            entity="Kitty",
            body="Beginning: Kitty packed a bag; Course: left; Outcome: noted.",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-15.md").write_text(
        _block(
            mem_id=KITTY_BOTH,
            type_="event",
            entity="Kitty",
            body="Beginning: Kitty asked about christmas plans; Course: logged; Outcome: noted.",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-10.md").write_text(
        _block(
            mem_id=OLDER_TIE,
            type_="fact",
            entity="Picnic",
            body="Factual: picnic blanket packed.",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-16.md").write_text(
        _block(
            mem_id=NEWER_TIE,
            type_="fact",
            entity="Picnic",
            body="Factual: picnic basket packed.",
        ),
        encoding="utf-8",
    )
    (daily / "2026-08-21.md").write_text(
        _block(
            mem_id=REJECTED,
            type_="fact",
            entity="Canteen",
            body="Canteen zxqvrejectedcanteen is open.",
        ).replace("status: candidate\n", "status: rejected\n", 1),
        encoding="utf-8",
    )
    return root


def test_alias_substring_hits_cutlery_card(tmp_path):
    """还餐具 lives only on the alias, so a body-only index cannot open the cutlery card."""
    _write_scan_staging(tmp_path)
    hits = search_lexical("还餐具", staging=tmp_path)
    assert hits, hits
    assert hits[0]["id"] == CUTLERY
    assert hits[0]["channel"] == "fts5"
    assert set(hits[0]) >= {"id", "day", "entity", "bm25", "rank", "channel"}


def test_english_entity_token_hits_cutlery_card(tmp_path):
    _write_scan_staging(tmp_path)
    hits = search_lexical("cutlery", staging=tmp_path)
    assert CUTLERY in [h["id"] for h in hits]


def test_token_and_requires_both_kept_tokens(tmp_path):
    """Kitty christmas must prefer the card that contains both tokens over a Kitty-only card."""
    _write_scan_staging(tmp_path)
    hits = search_lexical("Kitty christmas", staging=tmp_path)
    ids = [h["id"] for h in hits]
    assert KITTY_BOTH in ids
    assert ids[0] == KITTY_BOTH


def test_sentence_query_ors_to_semicolon_seed(staging):
    q = "Did we already fix the semicolon digest bug, and what else broke in that stretch?"
    hits = search_lexical(q, staging=staging)
    assert hits, hits
    ids = [h["id"] for h in hits]
    assert SEED in ids


def test_rejected_cards_stay_out_of_scan(tmp_path):
    _write_scan_staging(tmp_path)
    hits = search_lexical("zxqvrejectedcanteen", staging=tmp_path)
    assert REJECTED not in [h["id"] for h in hits]


def test_equal_hit_count_prefers_newer_day(tmp_path):
    _write_scan_staging(tmp_path)
    hits = search_lexical("picnic", staging=tmp_path)
    ids = [h["id"] for h in hits]
    assert ids[:2] == [NEWER_TIE, OLDER_TIE]


def test_scan_respects_k_cap(tmp_path):
    daily = tmp_path / "daily"
    daily.mkdir()
    for i in range(6):
        (daily / f"2026-12-{10+i:02d}.md").write_text(
            _block(
                mem_id=f"mem-2026-12-{10+i:02d}-fact-{i:012d}",
                type_="fact",
                entity="Reminder",
                body=f"Factual: sharedcap token card {i}.",
            ),
            encoding="utf-8",
        )
    hits = search_lexical("sharedcap", k=3, staging=tmp_path)
    assert len(hits) == 3
