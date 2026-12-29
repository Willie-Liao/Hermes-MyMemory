from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from recall.conftest import HOP1, HOP2, OVERLAP, SEED, _block, write_fake_staging
from recall.embed import DEFAULT_MODEL, rerank_embed
from recall.ids import BlockIndex
from recall.tools import TOOL_SCHEMAS, expand_memory, handle_tool, recall_memory

DIGEST_LEGACY = "mem-2026-06-01-fact-aaaaaaaaaaaa"
CANTEEN_EVENT = "mem-2026-08-10-event-bbbbbbbbbbbb"
PICNIC_EVENT = "mem-2026-08-16-event-cccccccccccc"
WEATHER_FACT = "mem-2026-08-16-fact-dddddddddddd"
TOO_FAR_EVENT = "mem-2026-08-18-event-eeeeeeeeeeee"
REJECTED_TIME = "mem-2026-08-10-fact-ffffffffffff"


def _clocked_time_staging(root: Path) -> Path:
    """Sparse notebook so exact/±3 ranges stay under three time hits."""
    daily = root / "daily"
    daily.mkdir(parents=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    (daily / "2026-06-01.md").write_text(
        _block(
            mem_id=DIGEST_LEGACY,
            type_="fact",
            entity="Memory Digest",
            body="Memory Digest plugin shipped in June.",
            extra=(
                "user_message_at: '2026-06-01T12:00:00+00:00'\n"
                "assistant_response_at: '2026-06-01T12:05:00+00:00'\n"
                "generated_at: '2026-06-01T12:06:00+00:00'\n"
            ),
        ),
        encoding="utf-8",
    )
    (daily / "2026-08-10.md").write_text(
        _block(
            mem_id=CANTEEN_EVENT,
            type_="event",
            entity="Canteen",
            body="Beginning: canteen lunch; Course: ate; Outcome: noted.",
            extra=(
                "predicate: lunch\n"
                "user_message_at: '2026-08-10T09:00:00+08:00'\n"
                "assistant_response_at: '2026-08-10T09:05:00+08:00'\n"
                "generated_at: '2026-08-10T09:06:00+08:00'\n"
            ),
        )
        + "\n"
        + _block(
            mem_id=REJECTED_TIME,
            type_="fact",
            entity="Canteen",
            body="Rejected canteen rumor.",
        ).replace("status: candidate\n", "status: rejected\n", 1),
        encoding="utf-8",
    )
    (daily / "2026-08-16.md").write_text(
        _block(
            mem_id=PICNIC_EVENT,
            type_="event",
            entity="Picnic",
            body="Beginning: picnic; Course: park; Outcome: done.",
            extra=(
                "predicate: picnic\n"
                "user_message_at: '2026-08-16T15:00:00+00:00'\n"
                "assistant_response_at: '2026-08-16T15:20:00+00:00'\n"
            ),
        )
        + "\n"
        + _block(
            mem_id=WEATHER_FACT,
            type_="fact",
            entity="Weather",
            body="It rained during the picnic.",
            extra="generated_at: '2026-08-16T18:00:00+00:00'\n",
        ),
        encoding="utf-8",
    )
    (daily / "2026-08-18.md").write_text(
        _block(
            mem_id=TOO_FAR_EVENT,
            type_="event",
            entity="Far",
            body="Beginning: eight days later; Course: outside; Outcome: excluded.",
            extra="predicate: too_far\n",
        ),
        encoding="utf-8",
    )
    return root


def test_recall_sentence_hits_seed_cluster(staging, monkeypatch):
    """A sentence that only shares one kept token must not dump Stage 3 keyword cards.

    Chat recall skips any-token matching. The seed may still appear through embed,
    but the channel must not be key_word_match and procedure hops stay out.
    """
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    fts = recall_memory(
        "Did we already fix the semicolon digest bug, and what else broke in that stretch?",
        staging=staging,
    )
    assert "channel=key_word_match" not in fts
    printed = _printed_card_ids(fts)
    assert HOP1 not in printed
    assert HOP2 not in printed
    ent = recall_memory("what did we do about memory digest?", staging=staging)
    assert SEED in ent
    ent_ids = _printed_card_ids(ent)
    assert HOP1 not in ent_ids
    assert HOP2 not in ent_ids


def test_recall_typo_id_one_hex_off(staging):
    typo = "mem-2026-08-12-event-9625547B667C"
    text = recall_memory(typo, staging=staging)
    assert SEED in text
    assert "channel=id" in text


def test_id_channel_points_session_search_at_message_window(tmp_path):
    """The opened card must offer stopping, and name both ends of the source range.

    Without the end pin the agent has to re-read the daily file, or treats
    session_search as required even when the card is enough.
    """
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    mem_id = "mem-2026-12-16-event-aaaaaaaaaaaa"
    (daily / "2026-12-16.md").write_text(
        "---\n"
        f"id: {mem_id}\n"
        "type: event\n"
        "entity: Show\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session 20261128_085040_50405fc0#120635-120734]\n"
        "---\n"
        "Beginning: asked; Course: drafted; Outcome: saved.\n",
        encoding="utf-8",
    )
    text = recall_memory(mem_id, staging=tmp_path)
    assert "channel=id" in text
    assert (
        "Do not call session_search unless you want the transcript. "
        "A session_search call must use "
        "session_id=20261128_085040_50405fc0 around_message_id=120635 "
        "until_message_id=120734"
    ) in text


def _write_span_card(tmp_path: Path) -> str:
    """Daily card whose sources range is the handoff fixture.

    The pin numbers are the ones the hook tests assert, so a formatter change
    fails here instead of sliding a different window.
    """
    daily = tmp_path / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (tmp_path / "weekly").mkdir(exist_ok=True)
    (tmp_path / "monthly").mkdir(exist_ok=True)
    mem_id = "mem-2026-12-16-event-aaaaaaaaaaaa"
    (daily / "2026-12-16.md").write_text(
        "---\n"
        f"id: {mem_id}\n"
        "type: event\n"
        "entity: Show\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session 20261128_085040_50405fc0#120635-120734]\n"
        "---\n"
        "Beginning: asked; Course: drafted; Outcome: saved.\n",
        encoding="utf-8",
    )
    return mem_id


def test_handle_tool_remembers_source_span(tmp_path):
    """An id open must store the printed pins without changing the card text.

    A second chat, a recall with no chat id, and a miss must not gain a span.
    """
    from recall import tools as recall_tools

    recall_tools._SESSION_SPANS.clear()
    mem_id = _write_span_card(tmp_path)
    text = handle_tool(
        "recall_memory", {"query": mem_id}, session_id="chat-a", staging=tmp_path
    )
    assert "## Memory / block  channel=id" in text
    assert "checkpoint_id:" in text
    spans = recall_tools._SESSION_SPANS["chat-a"]
    assert spans == [
        {
            "source_session_id": "20261128_085040_50405fc0",
            "start": 120635,
            "end": 120734,
            "next": 120635,
        }
    ]
    assert "chat-b" not in recall_tools._SESSION_SPANS
    recall_memory(mem_id, staging=tmp_path)
    assert set(recall_tools._SESSION_SPANS) == {"chat-a"}
    miss = handle_tool(
        "recall_memory",
        {"query": "mem-2026-12-16-event-bbbbbbbbbbbb"},
        session_id="chat-miss",
        staging=tmp_path,
    )
    assert "channel=miss" in miss
    assert "chat-miss" not in recall_tools._SESSION_SPANS


def test_pre_tool_call_copies_printed_ids(tmp_path):
    """Choosing session_search uses the card's ids; a miss leaves the call alone.

    The hook must not invoke session_search. It only rewrites args the agent
    already chose to send.
    """
    from recall import tools as recall_tools
    from worker_llm import worker_llm_scope

    recall_tools._SESSION_SPANS.clear()
    mem_id = _write_span_card(tmp_path)
    handle_tool(
        "recall_memory", {"query": mem_id}, session_id="chat-a", staging=tmp_path
    )
    for args in ({"query": "wording"}, {}, {"session_id": "some-other-session"}):
        modified = recall_tools.pre_tool_call("session_search", args, "chat-a")
        assert modified is not None
        assert modified["action"] == "modify"
        assert modified["args"]["session_id"] == "20261128_085040_50405fc0"
        assert modified["args"]["around_message_id"] == 120635
        assert modified["args"]["window"] == 20
    kept = recall_tools.pre_tool_call(
        "session_search", {"around_message_id": 120700}, "chat-a"
    )
    assert kept is not None
    assert "around_message_id" not in kept["args"]
    assert kept["args"]["session_id"] == "20261128_085040_50405fc0"
    assert "chat-b" not in recall_tools._SESSION_SPANS
    assert recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-b") is None
    miss = handle_tool(
        "recall_memory",
        {"query": "mem-2026-12-16-event-bbbbbbbbbbbb"},
        session_id="chat-miss",
        staging=tmp_path,
    )
    assert "channel=miss" in miss
    assert recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-miss") is None
    with worker_llm_scope():
        assert recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-a") is None


def _daily_search_next_call(calls):
    def next_call(payload=None):
        calls.append(payload)
        return "GREP_RAN"

    return next_call


def _patch_recall_handle(monkeypatch, fake_handle):
    """Patch the provider class the middleware will call, including package import.

    recall tests put the plugin root on sys.path, so ``provider`` is not a
    package and a string target would import the relative-import module.
    """
    import sys
    from pathlib import Path

    plugins = Path(__file__).resolve().parent.parent.parent
    if str(plugins) not in sys.path:
        sys.path.insert(0, str(plugins))
    from MyMemory.provider import MyMemoryProvider

    monkeypatch.setattr(MyMemoryProvider, "handle_tool_call", fake_handle)


def test_daily_search_files_substitutes_recall_memory(monkeypatch):
    """A content search of daily cards must return recall, not grep hits.

    The model asked search_files; Hermes 1.1 cannot rename that call, so the
    same tool result has to carry the recall cards.
    """
    from recall import tools as recall_tools

    calls = []
    recalled = []

    def fake_handle(self, tool_name, args, **kwargs):
        recalled.append((tool_name, dict(args), kwargs.get("session_id")))
        return "## Memory / locate  channel=lexical\nmem-2026-12-16-event-aaaaaaaaaaaa"

    _patch_recall_handle(monkeypatch, fake_handle)
    result = recall_tools.substitute_daily_search_with_recall(
        tool_name="search_files",
        args={
            "pattern": "还餐具",
            "path": "/root/.hermes/memories/staging/daily",
            "target": "content",
        },
        session_id="chat-a",
        next_call=_daily_search_next_call(calls),
    )
    assert calls == []
    assert recalled == [("recall_memory", {"query": "还餐具"}, "chat-a")]
    assert "recall_memory" in result
    assert "还餐具" in result
    assert "channel=lexical" in result
    assert "GREP_RAN" not in result


def test_daily_terminal_grep_substitutes_recall_memory(monkeypatch):
    """Terminal rg/grep of daily cards is the same keyword lookup as search_files."""
    from recall import tools as recall_tools

    calls = []
    recalled = []

    def fake_handle(self, tool_name, args, **kwargs):
        recalled.append(args.get("query"))
        return "## Memory / locate  channel=lexical\nok"

    _patch_recall_handle(monkeypatch, fake_handle)
    result = recall_tools.substitute_daily_search_with_recall(
        tool_name="terminal",
        args={
            "command": 'rg "第二次无故缺席" /root/.hermes/memories/staging/daily'
        },
        session_id="chat-a",
        next_call=_daily_search_next_call(calls),
    )
    assert calls == []
    assert recalled == ["第二次无故缺席"]
    assert "recall_memory" in result
    assert "GREP_RAN" not in result


def test_daily_keyword_search_query_reads_pattern_and_grep():
    """The recall query is the search pattern, not the daily path."""
    from recall.tools import daily_keyword_search_query

    assert (
        daily_keyword_search_query(
            "search_files",
            {
                "pattern": "还餐具",
                "path": "memories/staging/daily/2026-12-15.md",
            },
        )
        == "还餐具"
    )
    assert (
        daily_keyword_search_query(
            "terminal",
            {"command": "grep -n 剪彩 memories/staging/daily/*.md"},
        )
        == "剪彩"
    )


def test_non_daily_search_and_read_file_run_original_tool():
    """Ordinary file work and opening a known daily path stay on the original tool."""
    from recall import tools as recall_tools

    calls = []
    next_call = _daily_search_next_call(calls)
    assert (
        recall_tools.substitute_daily_search_with_recall(
            tool_name="search_files",
            args={"pattern": "TODO", "path": "/root/Me"},
            next_call=next_call,
        )
        == "GREP_RAN"
    )
    assert (
        recall_tools.substitute_daily_search_with_recall(
            tool_name="terminal",
            args={"command": "ls /root/.hermes/memories/staging/daily"},
            next_call=next_call,
        )
        == "GREP_RAN"
    )
    assert (
        recall_tools.substitute_daily_search_with_recall(
            tool_name="read_file",
            args={"path": "/root/.hermes/memories/staging/daily/2026-12-15.md"},
            next_call=next_call,
        )
        == "GREP_RAN"
    )
    assert (
        recall_tools.substitute_daily_search_with_recall(
            tool_name="search_files",
            args={
                "pattern": "*.md",
                "path": "memories/staging/daily",
                "target": "files",
            },
            next_call=next_call,
        )
        == "GREP_RAN"
    )
    assert len(calls) == 4


def test_worker_llm_daily_search_runs_original_tool():
    """Digest and weekly workers still read daily files directly."""
    from recall import tools as recall_tools
    from worker_llm import worker_llm_scope

    calls = []
    with worker_llm_scope():
        result = recall_tools.substitute_daily_search_with_recall(
            tool_name="search_files",
            args={
                "pattern": "还餐具",
                "path": "memories/staging/daily",
            },
            next_call=_daily_search_next_call(calls),
        )
    assert result == "GREP_RAN"
    assert len(calls) == 1


def test_daily_grep_without_pattern_teaches_recall_memory():
    """A daily grep with no extractable pattern must not fall through to grep."""
    from recall import tools as recall_tools

    calls = []
    result = recall_tools.substitute_daily_search_with_recall(
        tool_name="terminal",
        args={"command": "grep -r memories/staging/daily"},
        next_call=_daily_search_next_call(calls),
    )
    assert calls == []
    assert "recall_memory" in result
    assert "GREP_RAN" not in result


def test_post_tool_call_records_session_search_after_recall_source(tmp_path, monkeypatch):
    """Log the agent's source-followup choice only when it actually searches."""
    from recall import tools as recall_tools
    import worker_llm

    recall_tools._SESSION_SPANS.clear()
    mem_id = _write_span_card(tmp_path)
    handle_tool(
        "recall_memory", {"query": mem_id}, session_id="chat-a", staging=tmp_path
    )
    records = []
    monkeypatch.setattr(worker_llm, "record_worker_usage", records.append)

    recall_tools.post_tool_call(
        "session_search",
        {
            "query": "wording",
            "session_id": "20261128_085040_50405fc0",
            "around_message_id": 120635,
            "window": 20,
        },
        {"messages": [{"id": 120635}]},
        "chat-a",
    )

    assert len(records) == 1
    assert records[0]["plugin"] == "memory-recall"
    assert records[0]["purpose"] == "source_followup"
    assert records[0]["retrieval"] == {
        "decision": "session_search_called",
        "session_id": "chat-a",
        "source_session_id": "20261128_085040_50405fc0",
        "source_start": 120635,
        "source_end": 120734,
        "session_search_session_id": "20261128_085040_50405fc0",
        "query": "wording",
        "around_message_id": 120635,
        "window": 20,
    }
    recall_tools.post_tool_call("session_search", {}, {"messages": []}, "chat-b")
    assert len(records) == 1


def test_post_tool_call_slides_until_end_pin(tmp_path):
    """Repeated session_search results append ids and stop on the card's end pin.

    A result whose max is lower must not walk the stored pin backward.
    """
    from recall import tools as recall_tools

    recall_tools._SESSION_SPANS.clear()
    mem_id = _write_span_card(tmp_path)
    handle_tool(
        "recall_memory", {"query": mem_id}, session_id="chat-a", staging=tmp_path
    )
    recall_tools.post_tool_call(
        "session_search",
        {"query": "wording"},
        {"messages": [{"id": 120635}, {"id": 120640}, {"id": 120648}]},
        "chat-a",
    )
    slid = recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-a")
    assert slid is not None
    assert slid["args"]["around_message_id"] == 120648
    assert slid["args"]["session_id"] == "20261128_085040_50405fc0"
    recall_tools.post_tool_call(
        "session_search",
        {},
        json.dumps({"messages": [{"id": 120740}]}),
        "chat-a",
    )
    pinned = recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-a")
    assert pinned is not None
    assert pinned["args"]["around_message_id"] == 120734
    recall_tools.post_tool_call(
        "session_search",
        {},
        {"messages": [{"id": 120600}]},
        "chat-a",
    )
    assert recall_tools._SESSION_SPANS["chat-a"][0]["next"] == 120734


def _printed_card_ids(text: str) -> list[str]:
    """Read result-row ids so a related: line inside a full body cannot fake a hit."""
    return re.findall(r"(?m)^id: (\S+)", text or "")


def test_recall_channels(staging):
    fts = recall_memory("semicolon", staging=staging)
    assert "channel=key_word_match" in fts
    assert SEED in fts
    assert "Beginning:" in fts
    assert "one-line:" not in fts
    ent = recall_memory("memory digest", staging=staging)
    assert "channel=key_word_match" in ent
    assert SEED in ent
    ident = recall_memory(SEED, staging=staging)
    assert "channel=id" in ident
    assert "Beginning:" in ident or "event body" in ident.lower()


def test_recall_bilingual_entity_queries(tmp_path):
    from recall.normalize import write_entity_index

    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    old_id = "mem-2026-08-01-fact-aaaaaaaaaaaa"
    new_id = "mem-2026-08-24-event-bbbbbbbbbbbb"
    (daily / "2026-08-01.md").write_text(
        _block(
            mem_id=old_id,
            type_="fact",
            entity="记忆摘要",
            body="Factual: legacy Chinese-only Memory Digest card.",
        ),
        encoding="utf-8",
    )
    (daily / "2026-08-24.md").write_text(
        _block(
            mem_id=new_id,
            type_="event",
            entity="Memory Digest",
            body="Beginning: asked; Course: traced; Outcome: recalled.",
            extra="entity_aliases: [记忆摘要]\npredicate: user_requested_memory_recall\n",
        ),
        encoding="utf-8",
    )
    write_entity_index(tmp_path)
    english = recall_memory("what did we do about memory digest?", staging=tmp_path)
    chinese = recall_memory("记忆摘要相关的记忆有哪些？", staging=tmp_path)
    assert "channel=key_word_match" in english
    assert "channel=key_word_match" in chinese
    assert old_id in english and new_id in english
    assert old_id in chinese and new_id in chinese
    assert "legacy Chinese-only Memory Digest card." in english
    assert "Beginning: asked; Course: traced; Outcome: recalled." in chinese


def test_recall_unique_alias_fragment_hits_entity_key(tmp_path):
    """还餐具 must open the cutlery card through Channel 2, not miss after a card lookup."""
    from recall.normalize import write_entity_index

    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    cutlery_id = "mem-2026-12-11-event-339e13ba5db0"
    (daily / "2026-12-11.md").write_text(
        _block(
            mem_id=cutlery_id,
            type_="event",
            entity="cutlery return reminder",
            body="Beginning: asked to return cutlery; Course: logged; Outcome: noted.",
            extra="entity_aliases: [还餐具提醒]\npredicate: cutlery_return\n",
        ),
        encoding="utf-8",
    )
    write_entity_index(tmp_path)
    text = recall_memory("还餐具", staging=tmp_path)
    assert "channel=key_word_match" in text
    assert cutlery_id in text
    assert "Beginning: asked to return cutlery; Course: logged; Outcome: noted." in text


def test_recall_alias_fragment_scan_when_lookup_misses(tmp_path, monkeypatch):
    """If Channel 2 misses, the card scan must still find 还餐具 on alias 还餐具提醒."""
    from recall.normalize import write_entity_index

    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    cutlery_id = "mem-2026-12-11-event-339e13ba5db0"
    (daily / "2026-12-11.md").write_text(
        _block(
            mem_id=cutlery_id,
            type_="event",
            entity="cutlery return reminder",
            body="Beginning: asked to return the dishes; Course: logged; Outcome: noted.",
            extra="entity_aliases: [还餐具提醒]\npredicate: cutlery_return\n",
        ),
        encoding="utf-8",
    )
    write_entity_index(tmp_path)
    monkeypatch.setattr("recall.tools.lookup_key", lambda *_a, **_k: None)
    text = recall_memory("还餐具", staging=tmp_path)
    assert "channel=key_word_match" in text
    assert cutlery_id in text
    assert "Beginning: asked to return the dishes; Course: logged; Outcome: noted." in text


def test_expand_ppr_order_and_depth_clamp(staging):
    text = expand_memory(SEED, depth=5, staging=staging)
    assert "depth=2" in text
    assert "Beginning:" not in text
    assert "overlap check" not in text
    assert HOP1 in text and HOP2 in text
    assert "Obstacle: merge slots drifted" in text
    assert "Obstacle: extra commas in digest output" in text
    assert "type: procedure" in text
    pos1 = text.find(HOP1)
    pos2 = text.find(HOP2)
    pos_o = text.find(OVERLAP)
    assert pos1 != -1 and pos2 != -1
    if pos_o != -1:
        assert min(pos1, pos2) < pos_o


def _drain_stamps() -> None:
    """Wait for FIFO stamp jobs so tests can read recall_n after chat recall returns."""
    from recall.strength import drain_stamp_queue

    drain_stamp_queue()


def test_handle_tool_id_expands_opened_card_once(staging, tmp_path, monkeypatch):
    """Avoid duplicate usage rows for nested expansion and incidental related IDs."""
    import json
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    text = handle_tool("recall_memory", {"query": SEED}, staging=staging)
    rows = (tmp_path / "metrics" / "llm-usage.jsonl").read_text().splitlines()
    recall_rows = [json.loads(line) for line in rows if json.loads(line).get("purpose") == "recall_memory"]
    assert len(recall_rows) == 1
    trace = recall_rows[0]["retrieval"]
    assert [s["id"] for s in trace["selected"]] == [SEED]
    assert trace["selected"][0]["channel"] == "id"
    assert "Obstacle" not in json.dumps(recall_rows[0])
    assert min(trace["stages_ms"].values()) >= 0
    assert "## Memory / expand" not in text
    assert "depth=2" not in text
    assert "Obstacle: merge slots drifted" not in text
    assert "Obstacle: extra commas in digest output" not in text
    assert "Beginning: semicolon digest bug returned" in text
    topic = handle_tool("recall_memory", {"query": "semicolon"}, staging=staging)
    topic_rows = [
        json.loads(line)
        for line in (tmp_path / "metrics" / "llm-usage.jsonl").read_text().splitlines()
        if json.loads(line).get("purpose") == "recall_memory"
    ]
    topic_trace = topic_rows[-1]["retrieval"]
    assert topic_trace["stages_ms"]["lookup"] >= 0
    assert topic_trace["stages_ms"]["lexical"] >= 0
    assert "duration_ms" not in topic
    assert "stages_ms" not in topic
    assert "## Memory / expand" not in topic


def test_handle_tool_recall_then_expand(staging):
    text = handle_tool(
        "recall_memory",
        {"query": "semicolon digest bug"},
        staging=staging,
    )
    assert "channel=key_word_match" in text or "channel=id" in text
    assert SEED in text
    assert "Beginning: semicolon digest bug returned" in text
    assert "## Memory / expand" not in text
    assert "depth=2" not in text
    ladder_only = recall_memory("semicolon digest bug", staging=staging)
    assert "depth=2" not in ladder_only
    assert "## Memory / expand" not in ladder_only


def test_handle_tool_expand_memory_is_retired(staging):
    """A leftover chat call must fail instead of silently walking the graph."""
    import pytest

    with pytest.raises(NotImplementedError, match="expand_memory"):
        handle_tool("expand_memory", {"id_or_key": SEED}, staging=staging)


def test_handle_tool_ghost_skips_expand(staging):
    text = handle_tool(
        "recall_memory",
        {"query": "mem-2099-01-01-event-DEADBEEFDEAD"},
        staging=staging,
    )
    assert "channel=miss" in text or "miss" in text
    assert "depth=2" not in text
    assert "## Memory / expand" not in text


def test_handle_tool_multi_ghost_skips_expand(staging):
    """Several unresolved mem-ids must skip the silent expand walk like one ghost id."""
    text = handle_tool(
        "recall_memory",
        {
            "query": (
                "mem-2099-01-01-event-DEADBEEFDEAD "
                "mem-2099-01-02-event-DEADBEEFDEAE"
            )
        },
        staging=staging,
    )
    assert "channel=miss" in text or "miss" in text
    assert "depth=2" not in text
    assert "## Memory / expand" not in text


def test_handle_tool_entity_query_expands_listed_seeds(staging):
    text = handle_tool(
        "recall_memory",
        {"query": "what did we do about memory digest?"},
        staging=staging,
    )
    assert SEED in text
    assert "channel=key_word_match" in text
    assert "## Memory / expand" not in text
    assert "Beginning: semicolon digest bug returned" in text


def test_handle_tool_mixed_cjk_english(staging):
    text = handle_tool(
        "recall_memory",
        {"query": "记忆摘要相关的记忆有哪些？ also memory digest"},
        staging=staging,
    )
    assert SEED in text or "mem-" in text


def test_handle_tool_writes_strength_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    daily = tmp_path / "daily"
    handle_tool("recall_memory", {"query": SEED}, staging=tmp_path)
    _drain_stamps()
    text = (daily / "2026-08-12.md").read_text(encoding="utf-8")
    assert "recall_n:" in text
    assert "strength:" in text
    assert "last_recall_at:" in text
    assert "first_seen:" in text


_MIXED_QUERY = "记忆摘要相关的记忆有哪些？ also memory digest"


def test_handle_tool_parses_daily_cards_once(tmp_path, monkeypatch):
    """Every query piece, expand, stamp, and edge rewrite must share one BlockIndex."""
    from recall import ids

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    real = ids.load_blocks
    calls = {"n": 0}

    def _counting(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(ids, "load_blocks", _counting)
    text = handle_tool("recall_memory", {"query": _MIXED_QUERY}, staging=tmp_path)
    assert "## Memory / expand" not in text
    assert "depth=2" not in text
    _drain_stamps()
    assert calls["n"] == 1


def test_handle_tool_stamps_hits_then_expands_neighbors(tmp_path, monkeypatch):
    """Full-hit stamps run first so neighbor credit cannot race the printed cards."""
    from recall import tools

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    order: list[str] = []
    real_expand = tools.expand_memory
    real_stamp = tools.stamp_recall_on_card

    def _expand(*a, **k):
        order.append("expand")
        return real_expand(*a, **k)

    def _stamp(*a, **k):
        order.append("stamp")
        return real_stamp(*a, **k)

    monkeypatch.setattr(tools, "expand_memory", _expand)
    monkeypatch.setattr(tools, "stamp_recall_on_card", _stamp)
    text = handle_tool("recall_memory", {"query": "semicolon digest bug"}, staging=tmp_path)
    assert "## Memory / expand" not in text
    _drain_stamps()
    assert "expand" in order and "stamp" in order
    assert order.index("stamp") < order.index("expand")


def test_handle_tool_leaves_edges_fresh(tmp_path, monkeypatch):
    """The closing edge write lets the next call skip a stale rebuild."""
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    handle_tool("recall_memory", {"query": SEED}, staging=tmp_path)
    _drain_stamps()
    edges = tmp_path / "edges.jsonl"
    assert edges.is_file()
    newest = max(p.stat().st_mtime for p in (tmp_path / "daily").glob("*.md"))
    assert edges.stat().st_mtime >= newest


def test_handle_tool_returns_before_stamp_writes(tmp_path, monkeypatch):
    """Chat recall must return full bodies without waiting for stamp writes."""
    from recall.strength import enqueue_stamp_job

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    held: list = []

    def _hold(job, *args, **kwargs):
        del args, kwargs
        held.append(job)

    monkeypatch.setattr("recall.strength.enqueue_stamp_job", _hold)
    monkeypatch.setattr("recall.tools.enqueue_stamp_job", _hold, raising=False)
    text = handle_tool("recall_memory", {"query": SEED}, staging=tmp_path)
    assert "Beginning: semicolon digest bug returned" in text
    assert "## Memory / expand" not in text
    daily = (tmp_path / "daily" / "2026-08-12.md").read_text(encoding="utf-8")
    assert "recall_n:" not in daily
    assert held
    for job in held:
        job()
    stamped = (tmp_path / "daily" / "2026-08-12.md").read_text(encoding="utf-8")
    assert "recall_n:" in stamped
    del enqueue_stamp_job


_REJECTED_ID = "mem-2026-08-21-fact-dddddddddddd"


def test_recall_omits_rejected_except_exact_id(tmp_path, monkeypatch):
    write_fake_staging(tmp_path)
    daily = tmp_path / "daily"
    daily.joinpath("2026-08-21.md").write_text(
        "---\n"
        f"id: {_REJECTED_ID}\n"
        "type: fact\n"
        "entity: Canteen\n"
        "confidence: high\n"
        "status: rejected\n"
        "valid_from: 2026-08-01\n"
        "valid_to: 2026-08-20\n"
        "rejected_reason: rejected by mem-2026-08-20-fact-bbbbbbbbbbbb\n"
        "sources: [session s-fake]\n"
        "---\n"
        "Canteen zxqvrejectedcanteen is open.\n",
        encoding="utf-8",
    )
    fts = recall_memory("zxqvrejectedcanteen", staging=tmp_path)
    assert _REJECTED_ID not in fts
    ident = recall_memory(_REJECTED_ID, staging=tmp_path)
    assert "channel=id" in ident
    assert "status: rejected" in ident
    assert "valid_to: 2026-08-20" in ident
    assert "rejected_reason: rejected by mem-2026-08-20-fact-bbbbbbbbbbbb" in ident
    assert "Canteen zxqvrejectedcanteen is open." in ident


def test_default_model_is_gte_multilingual_base():
    assert DEFAULT_MODEL == "Alibaba-NLP/gte-multilingual-base"


def test_rerank_embed_uses_cached_pool_without_reencoding(monkeypatch):
    """Cards already in embed-cache must not be encoded again when global top-k misses them."""
    from recall.ids import BlockRecord

    recs = []
    cache = {}
    for i in range(12):
        bid = f"mem-2026-08-01-decision-{i:012d}"
        recs.append(
            BlockRecord(
                block_id=bid,
                path=Path("x.md"),
                parsed={},
                body="body",
                day="2026-08-01",
                item_type="decision",
                entity="e",
            )
        )
        cache[bid] = {"embedding": [1.0, 0.0]}
    calls: list[list[str]] = []

    def _encode(texts):
        calls.append(list(texts))
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    text = rerank_embed("prefetch正常吗", recs, k=8)
    assert calls == [["prefetch正常吗"]]
    assert "channel=embed" in text
    assert recs[0].block_id in text


def test_rerank_embed_missing_onnx_failopen(tmp_path, monkeypatch):
    monkeypatch.setenv("MYMEMORY_GTE_ONNX", str(tmp_path / "no-such.onnx"))
    write_fake_staging(tmp_path)
    live = BlockIndex(tmp_path).records
    assert rerank_embed("quantum pineapple recipe", live, k=8) == []


def test_block_index_derives_occurrence_interval(tmp_path):
    root = _clocked_time_staging(tmp_path)
    store = BlockIndex(root)
    clocked = store.get(CANTEEN_EVENT)
    assert clocked is not None
    assert clocked.occurred_start.isoformat() == "2026-08-10T09:00:00+08:00"
    assert clocked.occurred_end.isoformat() == "2026-08-10T09:05:00+08:00"
    legacy = store.get(TOO_FAR_EVENT)
    assert legacy is not None
    assert legacy.occurred_start == datetime(2026, 8, 18, tzinfo=timezone.utc)
    assert legacy.occurred_end == datetime(2026, 8, 19, tzinfo=timezone.utc)
    generated = store.get(WEATHER_FACT)
    assert generated is not None
    assert generated.occurred_start.isoformat() == "2026-08-16T18:00:00+00:00"
    assert generated.occurred_end.isoformat() == "2026-08-16T18:00:00+00:00"


def test_recall_time_or_entity_progressively_widens_to_seven_days(tmp_path):
    root = _clocked_time_staging(tmp_path)
    text = recall_memory(
        "Memory Digest",
        time_from="2026-08-10",
        time_to="2026-08-10",
        staging=root,
    )
    assert DIGEST_LEGACY in text
    assert CANTEEN_EVENT in text
    assert PICNIC_EVENT in text
    assert TOO_FAR_EVENT not in text
    assert REJECTED_TIME not in text
    assert "widen_days=7" in text
    assert DIGEST_LEGACY in text.split(CANTEEN_EVENT)[0]
    unbounded = recall_memory("Memory Digest", staging=root)
    assert "channel=key_word_match" in unbounded
    assert "widen_days=" not in unbounded
    malformed = recall_memory(
        "Memory Digest",
        time_from="not-a-date",
        time_to="2026-08-10",
        staging=root,
    )
    assert malformed == unbounded


def test_recall_time_only_ranks_events_first(tmp_path):
    root = _clocked_time_staging(tmp_path)
    text = recall_memory(
        "Memory Digest",
        time_from="2026-08-10",
        time_to="2026-08-10",
        staging=root,
    )
    picnic = text.find(PICNIC_EVENT)
    weather = text.find(WEATHER_FACT)
    assert picnic != -1 and weather != -1
    assert picnic < weather


def test_recall_exact_id_ignores_time_bounds(tmp_path):
    root = _clocked_time_staging(tmp_path)
    text = recall_memory(
        DIGEST_LEGACY,
        time_from="2026-08-10",
        time_to="2026-08-10",
        staging=root,
    )
    assert "channel=id" in text
    assert DIGEST_LEGACY in text


def test_handle_tool_forwards_time_bounds(tmp_path):
    root = _clocked_time_staging(tmp_path)
    text = handle_tool(
        "recall_memory",
        {
            "query": "Memory Digest",
            "time_from": "2026-08-10",
            "time_to": "2026-08-10",
        },
        staging=root,
    )
    assert PICNIC_EVENT in text
    assert TOO_FAR_EVENT not in text
    assert "time_from=" in text and "time_to=" in text


def test_recall_tool_schema_exposes_optional_time_bounds():
    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "recall_memory")
    props = schema["parameters"]["properties"]
    assert schema["parameters"]["required"] == ["query"]
    assert "time_from" in props and "time_to" in props
    assert "time_from" not in schema["parameters"]["required"]
    assert "time_to" not in schema["parameters"]["required"]
    assert "not the week span" not in schema["description"]
    assert "not the week span" in props["time_from"]["description"]
    assert "not the week span" in props["time_to"]["description"]
    assert "that block's ISO start and end" not in schema["description"]
    time_copy = " ".join(
        [
            props["time_from"]["description"],
            props["time_to"]["description"],
        ]
    )
    assert "mentioned a time" in time_copy or "user mentioned" in time_copy


def test_recall_tool_description_says_when_and_matches_headers():
    """A name match described as the answer makes the agent skip the card.

    Model-facing instructions should explain when to retrieve, not storage layout.
    """
    import re

    from recall.tools import RECALL_TRIGGER

    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "recall_memory")
    desc = schema["description"]
    assert RECALL_TRIGGER not in desc
    assert "session_search" in desc
    assert "fact and event cards" in desc
    assert "pointer" in RECALL_TRIGGER
    assert "mem-" in RECALL_TRIGGER
    assert "distinctive" in RECALL_TRIGGER
    assert "confirm" in RECALL_TRIGGER
    assert "还餐具" in RECALL_TRIGGER
    assert "提醒" in RECALL_TRIGGER
    assert "same meaning as 还餐具 or 无故缺席" in RECALL_TRIGGER
    assert "same meaning as 提醒 or 家长" in RECALL_TRIGGER
    assert "summarise" not in RECALL_TRIGGER and "summarize" not in RECALL_TRIGGER
    query_desc = schema["parameters"]["properties"]["query"]["description"]
    assert "distinctive" in query_desc
    assert "confirm" in query_desc
    assert "还餐具" in query_desc
    assert "提醒" in query_desc
    assert "same meaning as 还餐具 or 无故缺席" in query_desc
    assert "same meaning as 提醒 or 家长" in query_desc
    assert "summarise" not in query_desc and "summarize" not in query_desc
    assert "Band " not in desc
    assert "Use file search on memory files only if retrieval is insufficient" not in desc
    assert "Channel 4" not in desc
    assert "expand_memory" not in {row["name"] for row in TOOL_SCHEMAS}
    assert "expand_memory" not in RECALL_TRIGGER
    assert "expand_memory" not in desc
    assert "related cards expand up to depth 2" not in desc
    assert "full bodies" in desc
    assert "read_file" not in desc
    assert "checkpoint" in desc.lower()
    assert "decisions, procedures, preferences" not in desc
    assert "not the week span" not in desc
    for field in ("time_from", "time_to"):
        assert not re.search(
            r"(?<!\()Band [A-D]\b", schema["parameters"]["properties"][field]["description"]
        )
    assert schema["parameters"]["properties"]["query"]["description"]


def test_recall_channel_embed_when_fts_misses(staging, monkeypatch):
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)

    def _stub_encode(texts):
        out = []
        for i, text in enumerate(texts):
            if i == 0:
                out.append([1.0, 0.0])
                continue
            hit = "Casey prefers visual outlines" in text
            out.append([1.0, 0.0] if hit else [0.0, 1.0])
        return out

    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr(
        "recall.tools.score_guidance_pairs",
        lambda pairs: [float(len(pairs) - i) for i in range(len(pairs))],
    )
    text = recall_memory("qzxnmprefersdeckstructure", staging=staging)
    assert "channel=embed" in text
    assert "channel=id" not in text
    assert "mem-20260616-1607-cognitive-directionality" in text
    assert "Casey prefers visual outlines for architecture talks." in text
    assert "one-line:" not in text
    assert len(_printed_card_ids(text)) <= 20


CASEY_ID = "mem-20260616-1607-cognitive-directionality"


def _vec_for_cosine(x: float) -> list[float]:
    """Build a unit vector whose cosine with [1,0] equals x so stubs do not load GTE."""
    y = (max(0.0, 1.0 - x * x)) ** 0.5
    return [x, y]


def _write_linked_events(root: Path, specs: list[tuple[str, str, str]]) -> None:
    """One daily file per event so the newest day is the cap-1 survivor."""
    daily = root / "daily"
    daily.mkdir(parents=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    by_day: dict[str, list[str]] = {}
    for mem_id, day, _vec_name in specs:
        by_day.setdefault(day, []).append(
            _block(
                mem_id=mem_id,
                type_="event",
                entity="Casey",
                body="linked situation",
                related="mem-cited",
            )
        )
    for day, blocks in by_day.items():
        (daily / f"{day}.md").write_text("\n".join(blocks), encoding="utf-8")


def test_linked_event_scores_use_the_usage_centroid_not_the_closest_event(tmp_path):
    """One aligned episode must not outvote two orthogonal ones.

    Max pooling would report 1.0 and hide that most of this card's usage does
    not match the query. The centroid of three orthonormal events is 1/sqrt(3).
    Cap 1 still has to equal that single newest event.
    """
    from recall.ids import BlockIndex
    from recall.tools import linked_event_scores

    aligned = "mem-2026-08-12-event-aaaaaaaaaaaa"
    side = "mem-2026-08-10-event-bbbbbbbbbbbb"
    other = "mem-2026-08-08-event-cccccccccccc"
    _write_linked_events(
        tmp_path,
        [
            (aligned, "2026-08-12", "aligned"),
            (side, "2026-08-10", "side"),
            (other, "2026-08-08", "other"),
        ],
    )
    cache = {
        aligned: {"embedding": [1.0, 0.0, 0.0]},
        side: {"embedding": [0.0, 1.0, 0.0]},
        other: {"embedding": [0.0, 0.0, 1.0]},
    }
    store = BlockIndex(tmp_path)
    centroids: dict[str, list[float]] = {}
    scores = linked_event_scores(
        [1.0, 0.0, 0.0],
        {"card": ["mem-cited"]},
        store,
        cap=5,
        cache=cache,
        centroids_out=centroids,
    )
    expect = 1.0 / (3.0 ** 0.5)
    assert abs(scores["card"] - expect) < 1e-6
    assert scores["card"] != 1.0
    assert abs(centroids["card"][0] - expect) < 1e-6

    capped = linked_event_scores(
        [1.0, 0.0, 0.0],
        {"card": ["mem-cited"]},
        store,
        cap=1,
        cache=cache,
    )
    assert abs(capped["card"] - 1.0) < 1e-6


def test_stored_centroid_matches_a_fresh_usage_score(tmp_path):
    """A centroid saved at 01:00 must score the message the same as a fresh mean.

    Prefetch multiplies the message by that stored vector. Rebuilding the mean
    on the message path would do the same arithmetic twice and could drift.
    """
    from recall.ids import BlockIndex
    from recall.tools import linked_event_scores

    event_id = "mem-2026-08-12-event-aaaaaaaaaaaa"
    _write_linked_events(tmp_path, [(event_id, "2026-08-12", "aligned")])
    cache = {event_id: {"embedding": [1.0, 0.0, 0.0]}}
    store = BlockIndex(tmp_path)
    targets = {"card": ["mem-cited"]}
    built: dict[str, list[float]] = {}
    fresh = linked_event_scores(
        [1.0, 0.0, 0.0],
        targets,
        store,
        cap=5,
        cache=cache,
        centroids_out=built,
    )
    stored = linked_event_scores(
        [1.0, 0.0, 0.0],
        targets,
        store,
        cap=5,
        cache={},
        stored=built,
    )
    assert abs(stored["card"] - fresh["card"]) < 1e-6
    assert abs(stored["card"] - 1.0) < 1e-6


def test_r2_cosine_drops_a_shared_cone_that_raw_cosine_keeps():
    """Two vectors that only agree along the model mean must not look like a match.

    Raw cosine stays high because both sit in the same cone. After projection
    off that axis they are orthogonal, so guidance can stop treating the cone
    as evidence.
    """
    from recall.embed import _cosine, _l2_normalize

    mu = [1.0, 0.0, 0.0]
    left = [10.0, 1.0, 0.0]
    right = [10.0, 0.0, 1.0]
    assert _cosine(left, right) > 0.8
    assert abs(_cosine(left, right, mean_dir=mu)) < 1e-6
    import numpy as np

    projected = _l2_normalize(np.array([left, right], dtype="float32"), mean_dir=mu)
    assert abs(float(projected[0, 0])) < 1e-5
    assert abs(float(projected[1, 0])) < 1e-5
    assert abs(float(projected[0] @ projected[1])) < 1e-5


def test_embed_flat_pile_keeps_rank1_only(staging, monkeypatch):
    """Int8 piles of 0.83 vs 0.82 must not dump sibling cards into the LLM context."""
    def _stub_encode(texts):
        out = []
        for i, text in enumerate(texts):
            if i == 0:
                out.append([1.0, 0.0])
                continue
            if "Casey prefers visual outlines" in text:
                x = 0.83
            else:
                x = 0.82
            out.append(_vec_for_cosine(x))
        return out

    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    live = BlockIndex(staging).records
    text = rerank_embed("qzxnmprefersdeckstructure", live, k=8)
    assert isinstance(text, str)
    assert "channel=embed" in text
    assert CASEY_ID in text
    assert text.count("rank=") == 1
    assert HOP1 not in text
    assert HOP2 not in text


def test_embed_real_peak_keeps_two(staging, monkeypatch):
    """A real 0.90 vs 0.70 peak must still keep two cards, not collapse to rank 1."""
    def _stub_encode(texts):
        out = []
        for i, text in enumerate(texts):
            if i == 0:
                out.append([1.0, 0.0])
                continue
            if "Casey prefers visual outlines" in text:
                x = 0.90
            elif "merge slots drifted" in text:
                x = 0.70
            else:
                x = 0.20
            out.append(_vec_for_cosine(x))
        return out

    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    live = BlockIndex(staging).records
    text = rerank_embed("qzxnmprefersdeckstructure", live, k=8)
    assert isinstance(text, str)
    assert CASEY_ID in text
    assert HOP1 in text
    assert text.count("rank=") == 2


def _write_embed_pool(root: Path, n: int) -> list[str]:
    """Give embedding a pool larger than the 20-card BGE shortlist."""
    from recall.conftest import _block

    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    ids: list[str] = []
    for i in range(n):
        mid = f"mem-2026-09-01-fact-{i:012d}"
        ids.append(mid)
        (daily / f"pool-{i:02d}.md").write_text(
            _block(
                mem_id=mid,
                type_="fact",
                entity=f"Pool{i}",
                body=f"pool card {i} uniquepooltoken",
            ),
            encoding="utf-8",
        )
    return ids


def _stub_pool_encode(texts):
    """Rank pool cards by index so cosine order is deterministic without GTE."""
    out = []
    for i, text in enumerate(texts):
        if i == 0:
            out.append([1.0, 0.0])
            continue
        marker = "pool card "
        if marker in text:
            idx = int(text.split(marker, 1)[1].split()[0])
            out.append(_vec_for_cosine(0.90 - idx * 0.01))
        else:
            out.append([0.0, 1.0])
    return out


def test_rerank_embed_shortlist_keeps_twenty_close_scores(tmp_path, monkeypatch):
    """BGE needs a 20-card cosine shortlist even when neighbouring scores sit inside COSINE_GAP."""
    ids = _write_embed_pool(tmp_path, 24)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    live = BlockIndex(tmp_path).records
    text = rerank_embed("qzxnmprefersdeckstructure", live, k=20, shortlist=True)
    assert isinstance(text, str)
    assert text.count("rank=") == 20
    assert ids[0] in text
    assert ids[19] in text
    assert ids[20] not in text


def test_recall_embed_reranks_twenty_candidates_to_twenty(tmp_path, monkeypatch):
    """Cosine nominates 20; BGE keeps that page in rerank order, not day/strength."""
    ids = _write_embed_pool(tmp_path, 24)
    seen: dict[str, int] = {"pairs": 0}

    def _score(pairs):
        seen["pairs"] = len(pairs)
        # Reverse cosine order: last shortlist card should become rank 1.
        return [float(i) for i in range(len(pairs))]

    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.tools.score_guidance_pairs", _score)
    trace: dict = {}
    text = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path, _trace=trace)
    printed = _printed_card_ids(text)
    assert seen["pairs"] == 20
    assert "channel=embed" in text
    assert "channel=id" not in text
    assert len(printed) == 20
    assert printed[0] == ids[19]
    assert ids[0] in printed
    assert ids[20] not in printed
    assert "pool card 19 uniquepooltoken" in text
    assert "one-line:" not in text
    assert trace["stages_ms"]["embedding"] >= 0
    assert trace["stages_ms"]["rerank"] >= 0


def test_recall_embed_rerank_unavailable_falls_back_to_cosine(tmp_path, monkeypatch):
    """A missing BGE session must not turn a cosine hit into a miss."""
    from recall.embed import GuidanceRerankError

    ids = _write_embed_pool(tmp_path, 8)

    def _boom(*_a, **_k):
        raise GuidanceRerankError("unavailable", "missing")

    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.tools.score_guidance_pairs", _boom)
    text = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path)
    assert "channel=embed" in text
    assert ids[0] in text
    assert len(_printed_card_ids(text)) <= 20
    assert "channel=miss" not in text
    assert "one-line:" not in text


def test_guidance_mode_monthly_preference_before_procedure(staging, monkeypatch):
    """Make both views qualify independently so ordering never depends on padding."""

    from recall.embed_cache import scale_block_id

    monthly = staging / "monthly" / "2026-08.md"
    monthly.write_text(
        monthly.read_text(encoding="utf-8")
        + "key_decisions:\n"
        + "  - id: mem-2026-08-05-decision-PREF\n"
        + "    kind: preference\n"
        + "    text: user prefers concise review summaries\n"
        + "    why_it_matters: still changes the next weekly review\n"
        + "    context: writing weekly review summaries\n"
        + "    exceptions: do not shorten quotes\n"
        + "    evidence: [mem-2026-08-05-decision-PREF]\n"
        + "    strength: 1.0\n"
        + "key_procedures:\n"
        + "  - id: mem-2026-08-05-procedure-SUMM\n"
        + "    trigger: writing weekly review summaries\n"
        + "    problem: reviews too long\n"
        + "    obstacles: [reviews too long]\n"
        + "    solution: keep bullets under forty words\n"
        + "    insight: the next review still needs the short form\n"
        + "    evidence: [mem-2026-08-05-procedure-SUMM]\n"
        + "    strength: 9.0\n",
        encoding="utf-8",
    )
    import sys
    from pathlib import Path as _Path

    mdir = _Path(__file__).resolve().parent.parent / "monthly"
    if str(mdir) not in sys.path:
        sys.path.insert(0, str(mdir))
    from monthly_actions import _iter_payloads

    cache: dict[str, dict] = {}
    for payload in _iter_payloads(staging):
        for row in (*payload.key_decisions, *payload.key_procedures):
            bid = scale_block_id(
                {
                    "scale": "month",
                    "kind": "dp",
                    "text": row.lookup_text().strip(),
                    "mem_id": str(row.id).strip(),
                    "month_key": str(payload.key).strip(),
                }
            )
            cache[bid] = {"embedding": [1.0, 0.0]}

    encodes = []
    reads = []

    def _stub_encode(texts):
        """Catch per-card encoding without depending on network or the local model."""
        encodes.append(texts)
        return [[1.0, 0.0] if "review summaries" in text else [0.0, 1.0] for text in texts]

    def _stub_meta():
        """Keep the test deterministic across workstation cache snapshots."""
        reads.append(1)
        return {}

    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    monkeypatch.setattr("recall.embed_cache._load_meta", _stub_meta)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    text = recall_memory(
        "writing weekly review summaries",
        staging=staging,
        mode="guidance",
    )
    assert "channel=monthly_guidance" in text
    assert "mem-2026-08-05-decision-PREF" in text
    pref_at = text.index("mem-2026-08-05-decision-PREF")
    proc_at = text.index("mem-2026-08-05-procedure-SUMM")
    assert pref_at < proc_at
    assert "channel=fts5" not in text
    assert reads == [1]
    assert encodes == [["writing weekly review summaries"]]

    monkeypatch.setenv("MYMEMORY_EMBED_FORCE", "1")
    monkeypatch.setenv("HERMES_HOME", str(staging.parent))
    (staging.parent / "config.yaml").write_text(
        "plugins:\n  entries:\n    MyMemory:\n      guidance:\n"
        "        mode: structured\n        model: glm-test\n",
        encoding="utf-8",
    )
    from recall.tools import _guidance_recall

    store = BlockIndex(staging)
    for _ in range(2):
        trace = {}
        _guidance_recall("writing weekly review summaries", staging=staging, store=store,
                         k=4, trace=trace)
    assert trace["contextual_cache"]["snapshot"] == "hit"
    assert trace["contextual_cache"]["raw_vector"] == "hit"
    assert reads == [1, 1]
    assert encodes == [["writing weekly review summaries"]] * 2
    # A repeat only reuses the interpretation when the same session and actual
    # history match; a different session must generate its own profile.
    calls = []
    from worker_llm import _plugin_worker_runtime

    assert _plugin_worker_runtime("memory-guidance", "request_scope")["model"] == "glm-test"

    def infer(prompt, **options):
        """Exercise the cache contract without sending test text to a provider."""
        assert "required_model" not in options
        calls.append(prompt)
        return {"failed": False, "model": "glm-test", "tool_args": {
            "rewrite": "writing weekly review summaries", "compatibility": {
                "task": "review summaries", "intent": "concise summary", "audience": None,
                "situation": None, "constraints": [], "exclusions": [],
            },
        }}

    monkeypatch.setattr("worker_llm.run_worker_llm_oneshot", infer)
    import time

    history = ((time.time() - 1, "Summarize the review"),)
    for sid in ("a", "a", "b"):
        trace = {"session_id": sid}
        _guidance_recall("writing weekly review summaries", staging=staging, store=store,
                         k=4, trace=trace, history=history)
        if len(calls) == 1 and trace["contextual_cache"]["profile"] == "hit":
            assert trace["contextual_cache"]["field_misses"] == 0
    assert len(calls) == 2
    assert reads == [1, 1]
    from recall.embed_cache import _cache_root

    cache_root = _cache_root()
    cache_root.mkdir(parents=True, exist_ok=True)
    (cache_root / "embed-cache-meta.json").write_text("{}", encoding="utf-8")
    trace = {}
    _guidance_recall("writing weekly review summaries", staging=staging, store=store, k=4, trace=trace)
    assert trace["contextual_cache"]["snapshot"] == "build"
    assert trace["contextual_cache"]["raw_vector"] == "hit"
    assert reads == [1, 1, 1]
    (staging.parent / "config.yaml").write_text("plugins:\n  entries:\n    MyMemory: {}\n", encoding="utf-8")
    miss = recall_memory("unrelated weather chat", staging=staging, mode="guidance")
    # A flat zero cloud has no deviation to cut, so the fixed 0.31 miss no longer applies.
    assert "channel=monthly_guidance" in miss

    def rejected_shortlist(_query, *, compatibility_check, **_kwargs):
        """Model a rejected monthly shortlist, distinct from a genuine search miss."""
        allowed, _ = compatibility_check("month:2026-08:test", {"exclusions": ["review summaries"]})
        assert not allowed
        return []

    def daily_after_rejection(*_args, **kwargs):
        """A monthly contradiction is one tier. Daily cards still get the same admission."""
        trace_in = kwargs.get("trace") or {}
        trace_in.update(outcome="hit", reason="daily_dp", selected=[{"id": "mem-daily"}])
        return "## Memory / recall  channel=daily_dp\n- mem-daily"

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", rejected_shortlist)
    monkeypatch.setattr("recall.tools._daily_dp_from_vectors", daily_after_rejection)
    trace = {}
    text = recall_memory("writing weekly review summaries", staging=staging, mode="guidance", _trace=trace)
    assert "channel=daily_dp" in text
    assert trace["reason"] == "daily_dp"


def test_guidance_mode_daily_dp_fallback_skips_events(staging):
    text = recall_memory("strip semicolon digest bug", staging=staging, mode="guidance")
    assert "channel=daily_dp" in text or "channel=miss" in text
    if "channel=daily_dp" in text:
        assert "type: event" not in text
        assert "- mem-" in text
    normal = recall_memory("what did we do about memory digest?", staging=staging)
    assert "channel=" in normal
    assert "channel=monthly_guidance" not in normal


SHANGHAI = ZoneInfo("Asia/Shanghai")
NEW_YORK = ZoneInfo("America/New_York")
_CACHE_BLOCK_ID = "mem-2026-08-16-fact-embedcache01"


def _embed_cache_staging(tmp_path: Path, monkeypatch, body: str = "Casey uses a blue notebook.") -> None:
    from recall import embed_cache

    staging = tmp_path / "staging"
    daily = staging / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (staging / "weekly").mkdir(exist_ok=True)
    (daily / "2026-08-16.md").write_text(
        (
            f"id: {_CACHE_BLOCK_ID}\n"
            "type: fact\n"
            "entity: Casey\n"
            "predicate: notebook\n"
            "confidence: high\n"
            "status: candidate\n"
            "related: []\n"
            "---\n"
            f"{body}\n"
        ),
        encoding="utf-8",
    )
    cache = tmp_path / "embeddings"
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    monkeypatch.setattr(embed_cache, "_cache_root", lambda: cache)
    monkeypatch.setattr(embed_cache, "_embed_cache_tz", lambda: SHANGHAI)


def _legacy_split_blocks(content: str) -> list[dict]:
    """The retired ``\\n---\\n`` scanner, kept only as an oracle for hash stability."""
    import yaml

    sections = content.split("\n---\n")
    blocks = []
    i = 0
    while i < len(sections):
        sec = sections[i].strip()
        if not sec.startswith("id:"):
            i += 1
            continue
        body = ""
        if i + 1 < len(sections):
            nxt = sections[i + 1].strip()
            if nxt and not nxt.startswith("id:") and not nxt.startswith("type:"):
                body = nxt
                i += 2
            else:
                i += 1
        else:
            i += 1
        parsed = yaml.safe_load(sec)
        blocks.append({
            "id": str(parsed.get("id", "")).strip(),
            "type": str(parsed.get("type", "")).strip(),
            "entity": str(parsed.get("entity", "")).strip(),
            "predicate": str(parsed.get("predicate", "")).strip(),
            "body": body.strip()[:500],
        })
    return blocks


def test_scan_all_blocks_keeps_first_card_when_file_opens_with_fence(tmp_path, monkeypatch):
    from recall import embed_cache

    staging = tmp_path / "staging"
    daily = staging / "daily"
    daily.mkdir(parents=True)
    (daily / "2026-08-16.md").write_text(
        "---\n"
        "id: mem-first\n"
        "type: event\n"
        "entity: Casey\n"
        "predicate: opened\n"
        "---\n"
        "First card body.\n"
        "\n"
        "---\n"
        "id: mem-second\n"
        "type: decision\n"
        "entity: Casey\n"
        "predicate: chose\n"
        "---\n"
        "Second card body.\n"
        "\n"
        "---\n"
        "id: mem-third\n"
        "type: procedure\n"
        "entity: Casey\n"
        "predicate: steps\n"
        "---\n"
        "Third card body.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    found = embed_cache.scan_all_blocks()
    assert list(found) == ["mem-first", "mem-second", "mem-third"]
    assert found["mem-first"]["body"] == "First card body."
    assert found["mem-first"]["type"] == "event"


def test_scan_all_blocks_embeds_procedure_obstacle_and_solution(tmp_path, monkeypatch):
    """A slotted procedure gets two view ids; a decision body does not."""
    from recall import embed_cache
    from recall.embed_cache import scale_block_id

    staging = tmp_path / "staging"
    daily = staging / "daily"
    daily.mkdir(parents=True)
    (daily / "2026-08-16.md").write_text(
        "---\n"
        "id: mem-proc\n"
        "type: procedure\n"
        "entity: Casey\n"
        "predicate: send\n"
        "---\n"
        "Obstacle: WeChat has no file flag; Solution: send the chapter via MEDIA.\n"
        "\n"
        "---\n"
        "id: mem-dec\n"
        "type: decision\n"
        "entity: Casey\n"
        "predicate: chose\n"
        "---\n"
        "Preference: keep one next action.\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    found = embed_cache.scan_all_blocks()
    obs = scale_block_id({"scale": "day", "kind": "obstacle", "mem_id": "mem-proc"})
    sol = scale_block_id({"scale": "day", "kind": "solution", "mem_id": "mem-proc"})
    assert found["mem-proc"]["body"].startswith("Obstacle:")
    assert found[obs]["body"] == "WeChat has no file flag"
    assert found[sol]["body"] == "send the chapter via MEDIA."
    assert found[obs]["kind"] == "obstacle"
    assert found[sol]["kind"] == "solution"
    assert found[obs]["scale"] == "day"
    view_owners = [
        row.get("mem_id")
        for key, row in found.items()
        if str(key).startswith("emb-scale:")
    ]
    assert view_owners == ["mem-proc", "mem-proc"]


def test_month_scale_views_stay_out_of_channel_four(tmp_path, monkeypatch):
    """Channel 4 locates from summary and dp rows; solution and context are cache-only."""
    from recall.tools import _scale_embed_locate, collect_month_scale_rows

    staging = tmp_path / "staging"
    monthly = staging / "monthly"
    monthly.mkdir(parents=True)
    (monthly / "2026-08.md").write_text(
        "schema_version: 2\n"
        "cycle: monthly\n"
        "month_key: '2026-08'\n"
        "key_decisions:\n"
        "  - id: mem-d\n"
        "    kind: preference\n"
        "    text: Prefer one next action.\n"
        "    why_it_matters: still changes the next time\n"
        "    context: When planning the week\n"
        "    evidence: [mem-d]\n"
        "key_procedures:\n"
        "  - id: mem-p\n"
        "    problem: Reviews run long\n"
        "    solution: send the chapter via MEDIA\n"
        "    insight: keep it short\n"
        "    trigger: Writing the weekly review\n"
        "    obstacles: [The first note was incomplete.]\n"
        "    evidence: [mem-p]\n"
        "summary:\n"
        "  - text: June start\n"
        "    weeks: ['2026-W32']\n",
        encoding="utf-8",
    )
    plain = collect_month_scale_rows(staging)
    assert {row["kind"] for row in plain} <= {"summary", "dp"}
    assert all("MEDIA" not in str(row.get("text") or "") for row in plain)
    assert all("planning the week" not in str(row.get("text") or "").casefold() for row in plain)
    viewed = collect_month_scale_rows(staging, views=True)
    by_kind = {row["kind"]: row for row in viewed}
    assert by_kind["dp_solution"]["text"] == "send the chapter via MEDIA"
    assert by_kind["dp_solution"]["mem_id"] == "mem-p"
    assert by_kind["dp_context"]["text"] == "When planning the week"
    assert by_kind["dp_context"]["mem_id"] == "mem-d"
    seen: list[bool] = []

    def _spy(root, views=False):
        seen.append(bool(views))
        return []

    monkeypatch.setattr("recall.tools.collect_month_scale_rows", _spy)
    monkeypatch.setattr("recall.tools.collect_week_scale_rows", lambda *_a, **_k: [])
    assert _scale_embed_locate("send the chapter via MEDIA", staging) is None
    assert seen == [False]


def test_parse_blocks_matches_legacy_split_when_file_has_no_opening_fence(tmp_path, monkeypatch):
    from recall import embed_cache

    staging = tmp_path / "staging"
    daily = staging / "daily"
    daily.mkdir(parents=True)
    content = (
        "id: mem-a\n"
        "type: fact\n"
        "entity: Casey\n"
        "predicate: notebook\n"
        "confidence: high\n"
        "status: candidate\n"
        "related: []\n"
        "---\n"
        "Casey uses a blue notebook.\n"
        "\n"
        "---\n"
        "id: mem-b\n"
        "type: decision\n"
        "entity: Hermes\n"
        "predicate: ship\n"
        "confidence: high\n"
        "status: active\n"
        "related:\n"
        "  - mem-a\n"
        "---\n"
        "Ship the notebook change.\n"
    )
    path = daily / "2026-08-16.md"
    path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    new = embed_cache._parse_blocks_from_file(path)
    old = _legacy_split_blocks(content)
    assert [b["id"] for b in new] == [b["id"] for b in old]
    for got, expect in zip(new, old):
        for key in ("id", "type", "entity", "predicate", "body"):
            assert got[key] == expect[key]


def test_embed_cache_reembeds_on_hash_change(tmp_path, monkeypatch):
    """Keep applicability refreshes out of factual embeddings and the shared mean axis."""
    from recall import embed_cache

    calls: list[list[str]] = []

    def encode_fn(texts):
        calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    _embed_cache_staging(tmp_path, monkeypatch, "first body")
    first = embed_cache.incremental_update(encode_fn=encode_fn)
    assert first["embedded"] == 1
    assert len(calls) == 1
    same = embed_cache.incremental_update(encode_fn=encode_fn)
    assert same["embedded"] == 0
    assert len(calls) == 1
    _embed_cache_staging(tmp_path, monkeypatch, "second body")
    changed = embed_cache.incremental_update(encode_fn=encode_fn)
    assert changed["embedded"] == 1
    assert len(calls) == 2

    daily = tmp_path / "staging" / "daily" / "2026-08-16.md"
    original = daily.read_text(encoding="utf-8")
    scoped = "compatibility: {task: 'Draft an announcement', audience: any, intent: null, constraints: [private], exclusions: [public]}\n"
    daily.write_text(original.replace("---\n", scoped + "---\n", 1), encoding="utf-8")
    embed_cache.incremental_update(encode_fn=encode_fn)
    assert len(calls) == 2  # Applicability on a fact must never become a guidance view.

    decision = original.replace("type: fact", "type: decision")
    daily.write_text(decision.replace("---\n", scoped + "---\n", 1), encoding="utf-8")
    embed_cache.incremental_update(encode_fn=encode_fn)
    assert ["Draft an announcement"] in calls
    assert set(embed_cache._load_meta()["compatibility"][_CACHE_BLOCK_ID]["vectors"]) == {"task"}
    corpus = embed_cache.load_cache()
    direction = embed_cache.mean_direction(corpus)
    daily.write_text(decision.replace("---\n", scoped.replace("Draft an announcement", "起草通知") + "---\n", 1), encoding="utf-8")
    assert embed_cache.incremental_update(encode_fn=encode_fn)["embedded"] == 0
    assert calls[-1] == ["起草通知"]
    daily.write_text(decision, encoding="utf-8")
    before_remove = len(calls)
    assert embed_cache.incremental_update(encode_fn=encode_fn)["embedded"] == 0
    assert len(calls) == before_remove
    assert "compatibility" not in embed_cache._load_meta()
    assert embed_cache.load_cache() == corpus
    assert embed_cache.mean_direction(corpus) == direction


def test_embed_cache_skips_before_one_am_shanghai(tmp_path, monkeypatch):
    from recall import embed_cache

    calls: list[int] = []

    def encode_fn(texts):
        calls.append(len(texts))
        return [[1.0, 0.0] for _ in texts]

    _embed_cache_staging(tmp_path, monkeypatch)
    now = datetime(2026, 8, 16, 0, 30, tzinfo=SHANGHAI)
    stats = embed_cache.incremental_update(encode_fn=encode_fn, now=now)
    assert calls == []
    assert stats.get("embedded", 0) == 0
    meta = json.loads((tmp_path / "embeddings" / "embed-cache-meta.json").read_text()) if (
        tmp_path / "embeddings" / "embed-cache-meta.json"
    ).is_file() else {}
    assert meta.get("last_checked_on") != "2026-08-16"


def test_embed_cache_one_am_stamps_last_checked_on(tmp_path, monkeypatch):
    from recall import embed_cache

    def encode_fn(texts):
        return [[1.0, 0.0] for _ in texts]

    _embed_cache_staging(tmp_path, monkeypatch)
    now = datetime(2026, 8, 16, 1, 0, tzinfo=SHANGHAI)
    stats = embed_cache.incremental_update(encode_fn=encode_fn, now=now)
    assert stats["embedded"] == 1
    meta = json.loads((tmp_path / "embeddings" / "embed-cache-meta.json").read_text(encoding="utf-8"))
    assert meta["last_checked_on"] == "2026-08-16"


def test_embed_cache_stores_own_event_centroid(tmp_path, monkeypatch):
    """The 01:00 save must keep one centroid for a decision and the event it owns.

    Reloading that vector and dotting the message with it has to match a centroid
    built from the same cache, or prefetch would score a different episode.
    """
    from recall import embed_cache
    from recall.ids import BlockIndex
    from recall.tools import linked_event_scores

    decision_id = "mem-2026-08-16-decision-aaaaaaaaaaaa"
    event_id = "mem-2026-08-16-event-bbbbbbbbbbbb"
    staging = tmp_path / "staging"
    daily = staging / "daily"
    daily.mkdir(parents=True)
    (staging / "weekly").mkdir()
    (daily / "2026-08-16.md").write_text(
        (
            "---\n"
            f"id: {event_id}\n"
            "type: event\n"
            "entity: Casey\n"
            "predicate: class_correction\n"
            "confidence: explicit\n"
            "status: candidate\n"
            f"related: [{decision_id}]\n"
            "---\n"
            "Nina was filed under the wrong class.\n"
            "\n"
            "---\n"
            f"id: {decision_id}\n"
            "type: decision\n"
            "entity: User\n"
            "predicate: ask_before_class\n"
            "confidence: explicit\n"
            "status: candidate\n"
            "related: []\n"
            "---\n"
            "Ask for the class before writing a class-linked note.\n"
        ),
        encoding="utf-8",
    )
    cache_dir = tmp_path / "embeddings"
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    monkeypatch.setattr(embed_cache, "_cache_root", lambda: cache_dir)
    monkeypatch.setattr(embed_cache, "_embed_cache_tz", lambda: SHANGHAI)

    def encode_fn(texts):
        rows = []
        for text in texts:
            if "wrong class" in text:
                rows.append([1.0, 0.0, 0.0])
            else:
                rows.append([0.0, 1.0, 0.0])
        return rows

    embed_cache.incremental_update(
        encode_fn=encode_fn, now=datetime(2026, 8, 16, 1, 0, tzinfo=SHANGHAI)
    )
    meta = json.loads((cache_dir / "embed-cache-meta.json").read_text(encoding="utf-8"))
    assert decision_id in meta["centroids"]
    blocks = json.loads((cache_dir / "embed-cache.json").read_text(encoding="utf-8"))["blocks"]
    store = BlockIndex(staging)
    fresh: dict[str, list[float]] = {}
    linked_event_scores(
        None,
        {decision_id: [decision_id]},
        store,
        cap=5,
        cache=blocks,
        mean_dir=meta["mean_dir"],
        centroids_out=fresh,
    )
    assert meta["centroids"][decision_id] == fresh[decision_id]
    query = [1.0, 0.0, 0.0]
    from_disk = linked_event_scores(
        query,
        {decision_id: [decision_id]},
        store,
        cap=5,
        cache=blocks,
        mean_dir=meta["mean_dir"],
        stored=meta["centroids"],
    )
    rebuilt = linked_event_scores(
        query,
        {decision_id: [decision_id]},
        store,
        cap=5,
        cache=blocks,
        mean_dir=meta["mean_dir"],
    )
    assert abs(from_disk[decision_id] - rebuilt[decision_id]) < 1e-6


def test_embed_cache_writes_mean_direction_and_keeps_it_on_noop_tick(tmp_path, monkeypatch):
    """The 01:00 rebuild must store the cone axis, and a no-op next day must not drop it.

    R2 reads mean_dir from meta. A stamp-only tick that rewrote meta from a
    fresh dict would erase the axis and every later query would score raw cosine.
    """
    from recall import embed_cache

    def encode_fn(texts):
        return [[3.0, 4.0] for _ in texts]

    _embed_cache_staging(tmp_path, monkeypatch)
    now = datetime(2026, 8, 16, 1, 0, tzinfo=SHANGHAI)
    embed_cache.incremental_update(encode_fn=encode_fn, now=now)
    meta = json.loads((tmp_path / "embeddings" / "embed-cache-meta.json").read_text(encoding="utf-8"))
    assert len(meta["mean_dir"]) == 2
    assert meta["mean_dir"] == [0.6, 0.8]
    assert meta["mean_norm"] == 5.0
    assert embed_cache.mean_direction() == [0.6, 0.8]

    later = embed_cache.incremental_update(
        encode_fn=encode_fn, now=datetime(2026, 8, 17, 1, 0, tzinfo=SHANGHAI)
    )
    assert later["embedded"] == 0
    kept = json.loads((tmp_path / "embeddings" / "embed-cache-meta.json").read_text(encoding="utf-8"))
    assert kept["mean_dir"] == [0.6, 0.8]
    assert kept["mean_norm"] == 5.0
    assert kept["last_checked_on"] == "2026-08-17"


def test_mean_direction_recomputes_when_meta_width_mismatches(tmp_path, monkeypatch):
    """A supplied snapshot must avoid disk without disabling stale-width recovery."""
    from recall import embed_cache

    _embed_cache_staging(tmp_path, monkeypatch)
    cache = {
        "a": {"embedding": [1.0, 0.0]},
        "b": {"embedding": [0.0, 1.0]},
    }
    embed_cache.save_cache(cache, {"mean_dir": [1.0], "dim": 1})
    assert embed_cache.mean_direction(cache) == [0.7071067811865475, 0.7071067811865475]
    assert embed_cache.mean_direction({}) is None
    assert embed_cache.mean_direction(cache, {"mean_dir": [1.0, 0.0]}) == [1.0, 0.0]
    assert embed_cache.mean_direction(cache, {"mean_dir": [float("nan"), 0.0]}) == [
        0.7071067811865475, 0.7071067811865475,
    ]


def test_embed_cache_once_per_civil_day(tmp_path, monkeypatch):
    from recall import embed_cache

    calls: list[int] = []

    def encode_fn(texts):
        calls.append(len(texts))
        return [[1.0, 0.0] for _ in texts]

    _embed_cache_staging(tmp_path, monkeypatch)
    embed_cache.incremental_update(
        encode_fn=encode_fn, now=datetime(2026, 8, 16, 1, 0, tzinfo=SHANGHAI)
    )
    _embed_cache_staging(tmp_path, monkeypatch, "changed after first check")
    later = embed_cache.incremental_update(
        encode_fn=encode_fn, now=datetime(2026, 8, 16, 8, 0, tzinfo=SHANGHAI)
    )
    assert later["embedded"] == 0
    assert len(calls) == 1


def test_embed_cache_01am_includes_month_week_sidecar(tmp_path, monkeypatch):
    """Month/week sentences share the daily 01:00 pass, not a 03:00 clock."""
    from recall import embed_cache

    _embed_cache_staging(tmp_path, monkeypatch)
    staging = tmp_path / "staging"
    (staging / "weekly" / "2026-W32.md").write_text(
        "---\nweek: 2026-W32\n---\n"
        "schema_version: 2\nweek_key: 2026-W32\n"
        "range:\n  start: '2026-08-03'\n  end: '2026-08-09'\n"
        "summary:\n  - text: Pitch-line WeChat to Zhang.\n    weekdays: [Wednesday]\n",
        encoding="utf-8",
    )
    encode_calls: list[int] = []

    def encode_fn(texts):
        encode_calls.append(len(texts))
        return [[1.0, 0.0] for _ in texts]

    stats = embed_cache.incremental_update(
        encode_fn=encode_fn, now=datetime(2026, 8, 16, 1, 0, tzinfo=SHANGHAI)
    )
    assert stats.get("outcome") != "idle"
    assert stats["embedded"] >= 2
    cache = json.loads((tmp_path / "embeddings" / "embed-cache.json").read_text())
    scale_ids = [k for k in cache.get("blocks", {}) if str(k).startswith("emb-scale:")]
    assert scale_ids, cache.get("blocks", {}).keys()
    assert embed_cache.EMBED_TICK == (1, 0)


def test_embed_clock_next_wake_shanghai(tmp_path, monkeypatch):
    from recall import embed_cache

    monkeypatch.setattr(embed_cache, "_embed_cache_tz", lambda: SHANGHAI)
    before = datetime(2026, 8, 16, 0, 30, tzinfo=SHANGHAI)
    assert embed_cache._next_embed_check_at(before, SHANGHAI) == datetime(
        2026, 8, 16, 1, 0, tzinfo=SHANGHAI
    )
    after = datetime(2026, 8, 16, 1, 5, tzinfo=SHANGHAI)
    assert embed_cache._next_embed_check_at(after, SHANGHAI) == datetime(
        2026, 8, 17, 1, 0, tzinfo=SHANGHAI
    )


def test_parse_embedding_slot_coerces_none_and_yaml_bool():
    from recall.embed_cache import parse_embedding_slot

    assert parse_embedding_slot(None) == "false"
    assert parse_embedding_slot("false") == "false"
    assert parse_embedding_slot("true") == "true"
    assert parse_embedding_slot(True) == "true"
    assert parse_embedding_slot(False) == "false"


def test_blocks_embedded_requires_every_id_with_vector(tmp_path, monkeypatch):
    from recall import embed_cache

    cache_dir = tmp_path / "embeddings"
    cache_dir.mkdir()
    (cache_dir / "embed-cache.json").write_text(
        json.dumps(
            {
                "blocks": {
                    "mem-1": {"hash": "a", "embedding": [0.1, 0.2]},
                    "mem-empty": {"hash": "b", "embedding": []},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_cache, "_cache_root", lambda: cache_dir)
    assert embed_cache.blocks_embedded(()) == "false"
    assert embed_cache.blocks_embedded(("mem-1",)) == "true"
    assert embed_cache.blocks_embedded(("mem-1", "mem-missing")) == "false"
    assert embed_cache.blocks_embedded(("mem-empty",)) == "false"


def test_monthly_entity_embedded_unions_week_blocks(tmp_path, monkeypatch):
    from recall import embed_cache

    staging = tmp_path / "staging"
    weekly = staging / "weekly"
    weekly.mkdir(parents=True)
    (weekly / "2026-W31.md").write_text(
        "---\nweek: 2026-W31\n---\n"
        "week_key: 2026-W31\n"
        "entities:\n"
        "  - key: memorydigest\n"
        "    canonical: memory-digest\n"
        "    week_blocks: [mem-1]\n",
        encoding="utf-8",
    )
    cache_dir = tmp_path / "embeddings"
    cache_dir.mkdir()
    (cache_dir / "embed-cache.json").write_text(
        json.dumps({"blocks": {"mem-1": {"hash": "a", "embedding": [1.0]}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(embed_cache, "_staging_root", lambda: staging)
    monkeypatch.setattr(embed_cache, "_cache_root", lambda: cache_dir)
    assert (
        embed_cache.monthly_entity_embedded("memorydigest", ("2026-W31",)) == "true"
    )
    assert embed_cache.monthly_entity_embedded("memorydigest", ("2026-W99",)) == "false"


def test_embed_cache_gate_follows_injected_zone_not_host(tmp_path, monkeypatch):
    from recall import embed_cache

    calls: list[str] = []

    def encode_fn(texts):
        calls.append("ran")
        return [[1.0, 0.0] for _ in texts]

    utc = datetime(2026, 8, 16, 4, 30, tzinfo=ZoneInfo("UTC"))
    _embed_cache_staging(tmp_path, monkeypatch)
    monkeypatch.setattr(embed_cache, "_embed_cache_tz", lambda: NEW_YORK)
    ny = embed_cache.incremental_update(encode_fn=encode_fn, now=utc)
    assert calls == []
    assert ny.get("embedded", 0) == 0
    monkeypatch.setattr(embed_cache, "_embed_cache_tz", lambda: SHANGHAI)
    sh = embed_cache.incremental_update(encode_fn=encode_fn, now=utc)
    assert calls == ["ran"]
    assert sh["embedded"] == 1


def test_scale_embed_month_locates_civil_day_before_daily(staging, monkeypatch):
    """Month cosine hit must re-enter recall_memory on one day, not dump channel=embed."""
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "recall.tools.collect_month_scale_rows",
        lambda *_a, **_k: [
            {"kind": "summary", "text": "Pitch-line WeChat to Zhang", "weeks": ("2026-W32",)}
        ],
    )
    monkeypatch.setattr(
        "recall.tools.collect_week_scale_rows",
        lambda *_a, **_k: [
            {
                "kind": "summary",
                "text": "Pitch-line WeChat to Zhang",
                "week_key": "2026-W32",
                "start": "2026-08-03",
                "weekdays": ("Monday",),
            }
        ],
    )
    monkeypatch.setattr(
        "recall.tools.rank_plain_passages",
        lambda _q, rows: [(0.91, dict(rows[0]))] if rows else [],
    )
    daily_calls: list[str] = []

    def _spy_daily(query, records=None, k=8, *_a, **_k):
        daily_calls.append(str(query))
        return []

    monkeypatch.setattr("recall.tools.rerank_embed", _spy_daily)
    text = recall_memory("qzxnmprefersdeckstructure", staging=staging)
    assert "channel=embed" not in text
    assert "time_from=2026-08-03" in text or "channel=time_or" in text or "channel=miss" in text
    assert daily_calls, "bounded re-entry should still be allowed to try daily embed"


def test_scale_embed_skipped_when_time_bounds_set(staging, monkeypatch):
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)

    def _boom(*_a, **_k):
        raise AssertionError("month/week bags must not run when bounds are set")

    monkeypatch.setattr("recall.tools._scale_embed_locate", _boom)
    text = recall_memory(
        "picnic",
        staging=staging,
        time_from="2026-08-12",
        time_to="2026-08-12",
    )
    assert "channel=time_or" in text or "channel=id" in text


def test_scale_embed_dp_locates_channel_embed(staging, monkeypatch):
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "recall.tools._scale_embed_locate",
        lambda *_a, **_k: ("id", "mem-20260616-1607-cognitive-directionality"),
    )
    text = recall_memory("qzxnmprefersdeckstructure", staging=staging)
    assert "channel=embed" in text
    assert "channel=id" not in text
    assert "mem-20260616-1607-cognitive-directionality" in text
    assert "Casey prefers visual outlines for architecture talks." in text
    assert "one-line:" not in text


def test_embed_all_scales_miss_returns_channel_miss(staging, tmp_path, monkeypatch):
    """A card and embed miss must return channel=miss even when state.db still has the words."""
    import sqlite3
    from datetime import datetime, timezone

    home = tmp_path / "hermes-home"
    home.mkdir()
    db = home / "state.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE messages ("
        "id INTEGER PRIMARY KEY, role TEXT, content TEXT, timestamp REAL, active INTEGER)"
    )
    con.execute(
        "CREATE VIRTUAL TABLE messages_fts USING fts5(content, content=messages, content_rowid=id)"
    )
    ts = datetime(2026, 8, 12, tzinfo=timezone.utc).timestamp()
    con.execute(
        "INSERT INTO messages (id, role, content, timestamp, active) VALUES (?, ?, ?, ?, ?)",
        (1, "user", "qzxnmprefersdeckstructure exact chat wording", ts, 1),
    )
    con.execute("INSERT INTO messages_fts(rowid, content) SELECT id, content FROM messages")
    con.commit()
    con.close()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.tools.rerank_embed", lambda *_a, **_k: [])
    text = recall_memory("qzxnmprefersdeckstructure", staging=staging)
    assert "channel=embed" not in text
    assert "channel=miss" in text
    assert "exact chat wording" not in text


def _dp_card(root: Path, mem_id: str, type_: str, *, recall_n: float = 0, last: str = "") -> None:
    extra = ""
    if recall_n or last:
        extra = f"recall_n: {recall_n}\nlast_recall_at: '{last}'\nfirst_seen: '2026-01-01'\n"
    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    path = daily / f"{mem_id.replace(':', '')}.md"
    path.write_text(
        _block(mem_id=mem_id, type_=type_, entity="Guide", body=f"body {mem_id}", extra=extra),
        encoding="utf-8",
    )


def _zero_daily_peers(root: Path, cache: dict, count: int = 20) -> None:
    """Add low body scores so one high card can clear the deviation cutoff."""
    for index in range(count):
        mem_id = f"mem-2026-08-02-procedure-peer{index:02d}"
        _dp_card(root, mem_id, "procedure")
        cache[mem_id] = {"embedding": [0.0, 1.0]}


def _guidance_rows(monkeypatch, rows: list[dict]) -> None:
    monkeypatch.setattr(
        "monthly_actions.rank_monthly_guidance",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr("recall.tools.search_lexical", lambda *_a, **_k: rows)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)


def test_daily_guidance_splits_six_and_spills_to_decisions(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    rows = []
    for i in range(10):
        mid = f"mem-2026-08-01-decision-{i:012d}"
        _dp_card(tmp_path, mid, "decision")
        rows.append({"id": mid, "bm25": -2.0})
    for i in range(4):
        mid = f"mem-2026-08-02-procedure-{i:012d}"
        _dp_card(tmp_path, mid, "procedure")
        rows.append({"id": mid, "bm25": -1.0})
    _guidance_rows(monkeypatch, rows)
    text = recall_memory("balance the kinds", staging=tmp_path, mode="guidance")
    assert text.count("  decision  ") == 2
    assert text.count("  procedure  ") == 2
    rows[:] = rows[:10]
    trace = {}
    text = recall_memory("balance", staging=tmp_path, mode="guidance", _trace=trace)
    assert text.count("  decision  ") == len(trace["selected"]) == 4
    assert all(hit["id"] in text and hit["rank"] is not None for hit in trace["selected"])
    for rank, row in enumerate(rows, 1):
        row.update(rank=rank, day="2026-08-01")
    normal = recall_memory("balance", staging=tmp_path)
    printed = _printed_card_ids(normal)
    assert all("decision" not in mid and "procedure" not in mid for mid in printed)


def test_daily_guidance_tops_up_the_short_kind(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    rows = []
    for i in range(5):
        mid = f"mem-2026-08-03-decision-{i:012d}"
        _dp_card(tmp_path, mid, "decision")
        rows.append({"id": mid, "bm25": -2.0})
    only = "mem-2026-08-04-procedure-000000000001"
    _dp_card(tmp_path, only, "procedure")
    rows.append({"id": only, "bm25": -1.0})
    extra = "mem-2026-08-04-procedure-000000000002"
    _dp_card(tmp_path, extra, "procedure")
    _guidance_rows(monkeypatch, rows)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [])
    monkeypatch.setattr("recall.tools.rerank_embed", lambda *_a, **_k: extra)
    text = recall_memory("need both kinds", staging=tmp_path, mode="guidance")
    assert text.count("  procedure  ") == 1
    assert extra not in text


def test_daily_guidance_asks_again_when_rerank_returns_one_card(tmp_path, monkeypatch):
    """Avoid manufacturing guidance from unrelated cards or a standalone edit verb."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    rows = []
    for i in range(2):
        mid = f"mem-2026-08-04-procedure-{i:012d}"
        _dp_card(tmp_path, mid, "procedure")
        rows.append({"id": mid, "bm25": -1.0})
    first = "mem-2026-08-05-decision-000000000001"
    second = "mem-2026-08-05-decision-000000000002"
    _dp_card(tmp_path, first, "decision")
    _dp_card(tmp_path, second, "decision")
    _guidance_rows(monkeypatch, rows)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [])
    pending = [first, second]

    def _one(*_a, **_k):
        return pending.pop(0) if pending else ""

    monkeypatch.setattr("recall.tools.rerank_embed", _one)
    text = recall_memory("need two decisions", staging=tmp_path, mode="guidance")
    assert text.count("  decision  ") == 0
    assert pending == [first, second]
    import time
    from unittest.mock import Mock
    monthly = Mock(return_value=[])
    lexical = Mock(return_value=[])
    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", monthly)
    monkeypatch.setattr("recall.tools.search_lexical", lexical)
    anchor = "重写一条给家长的消息"
    for q, expected in [("把这种结论全部删掉", True), ("周日提醒六年级班主任", False)]:
        recall_memory(q, staging=tmp_path, mode="guidance", history=[(time.time(), anchor)])
        assert (anchor in monthly.call_args.args[0]) is expected
        assert monthly.call_args.args[0] == lexical.call_args.args[0]
        assert monthly.call_args.args[0].count(q) == 1


def test_daily_guidance_rank_uses_live_strength(tmp_path, monkeypatch):
    """Live strength orders a near-tie. A cached scope cosine must not jump the weaker card ahead."""
    import hashlib
    import json
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    fresh = "mem-2026-08-05-decision-000000000010"
    stale = "mem-2026-08-05-decision-000000000011"
    _dp_card(tmp_path, fresh, "decision", recall_n=6, last="2026-11-18")
    _dp_card(tmp_path, stale, "decision", recall_n=6, last="2026-01-02")
    _guidance_rows(
        monkeypatch,
        [{"id": fresh, "bm25": -1.0}, {"id": stale, "bm25": -1.0}],
    )
    text = recall_memory("same score", staging=tmp_path, mode="guidance")
    assert text.index(fresh) < text.index(stale)

    scope = {"task": "起草通知"}
    for mid in (fresh, stale):
        (tmp_path / "daily" / f"{mid}.md").write_text(
            _block(mem_id=mid, type_="decision", entity="Guide", body="Prefer short copy.",
                   extra="compatibility: {task: 起草通知}\n"), encoding="utf-8",
        )
    scope_hash = hashlib.sha256(json.dumps(scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    entry = {"hash": scope_hash, "model": "gte-multilingual-base", "vectors": {"task": {"vector": [1.0, 0.0]}}}
    encoded = []
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: encoded.extend(texts) or [[1.0, 0.0]])
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_a: None)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {mid: {"embedding": [1.0, 0.0]} for mid in (fresh, stale)})
    monkeypatch.setattr("recall.embed_cache._load_meta", lambda: {"compatibility": {stale: entry}})
    query = "write an announcement"
    text = recall_memory(query, staging=tmp_path, mode="guidance", k=1)
    assert text.index(fresh) < text.index(stale)
    assert encoded == [query]
    entry["hash"] = "obsolete"
    text = recall_memory(query, staging=tmp_path, mode="guidance", k=1)
    assert text.index(fresh) < text.index(stale)


def _unit_vec(cosine: float) -> list[float]:
    import math

    c = max(-1.0, min(1.0, cosine))
    return [c, math.sqrt(max(0.0, 1.0 - c * c))]


def test_daily_guidance_event_lifts_a_card_the_text_misses(tmp_path, monkeypatch):
    """The usage centroid lifts a card whose own text is orthogonal to the query.

    The toy cache is the whole vector set, so its mean is the signal. Freezing
    the cone keeps the planted axes as the R2 input.
    """
    near = "mem-2026-08-02-procedure-000000000001"
    far = "mem-2026-08-02-procedure-000000000002"
    filler = "mem-2026-08-02-procedure-000000000004"
    event = "mem-2026-08-09-event-000000000003"
    _dp_card(tmp_path, near, "procedure")
    _dp_card(tmp_path, far, "procedure")
    _dp_card(tmp_path, filler, "procedure")
    (tmp_path / "daily" / "2026-08-09.md").write_text(
        _block(
            mem_id=event,
            type_="event",
            entity="Guide",
            body="Beginning: the weekly file went out.",
            related=near,
        ),
        encoding="utf-8",
    )
    cache = {
        near: {"embedding": [0.0, 1.0]},
        far: {"embedding": [0.0, 1.0]},
        filler: {"embedding": [1.0, 0.0]},
        event: {"embedding": [1.0, 0.0]},
    }
    _zero_daily_peers(tmp_path, cache)
    calls: list[list[str]] = []

    def _encode(texts):
        calls.append(list(texts))
        return [[1.0, 0.0]]

    def _boom(*_a, **_k):
        raise AssertionError("vector path must not search by keyword")

    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_args: None)
    monkeypatch.setattr("recall.tools.search_lexical", _boom)
    monkeypatch.setattr("recall.tools.rerank_embed", _boom)
    query = "zzzz event situation"
    text = recall_memory(query, staging=tmp_path, mode="guidance")
    assert "channel=daily_dp" in text
    assert near in text
    assert far not in text
    assert event not in text
    assert calls == [[query]]


def _day_view_id(mem_id: str, kind: str) -> str:
    from recall.embed_cache import scale_block_id

    return scale_block_id({"scale": "day", "kind": kind, "mem_id": mem_id})


def _slotted_procedure(root: Path, mem_id: str) -> None:
    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    (daily / f"{mem_id}.md").write_text(
        _block(
            mem_id=mem_id,
            type_="procedure",
            entity="Guide",
            body="Obstacle: WeChat has no file flag; Solution: send the chapter via MEDIA.",
        ),
        encoding="utf-8",
    )


def test_daily_guidance_solution_view_rescues_a_slotted_procedure(tmp_path, monkeypatch):
    """The solution vector admits a procedure whose full-card vector is orthogonal."""
    slotted = "mem-2026-08-02-procedure-000000000031"
    _slotted_procedure(tmp_path, slotted)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_args: None)
    monkeypatch.setattr(
        "recall.embed_cache.load_cache",
        lambda: {
            slotted: {"embedding": [0.0, 1.0]},
            _day_view_id(slotted, "obstacle"): {"embedding": [0.0, 1.0]},
            _day_view_id(slotted, "solution"): {"embedding": [1.0, 0.0]},
        },
    )
    text = recall_memory("zzzz media delivery", staging=tmp_path, mode="guidance")
    assert "channel=daily_dp" in text
    assert slotted in text
    assert "via=solution" in text


def test_daily_guidance_ignores_full_card_when_slots_miss(tmp_path, monkeypatch):
    """A slotted procedure whose views miss stays out even if the full card matches."""
    good = "mem-2026-08-02-procedure-000000000041"
    other = "mem-2026-08-02-procedure-000000000042"
    bad = "mem-2026-08-02-procedure-000000000043"
    _dp_card(tmp_path, good, "procedure")
    _dp_card(tmp_path, other, "procedure")
    _slotted_procedure(tmp_path, bad)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_args: None)
    cache = {
        good: {"embedding": [1.0, 0.0]},
        other: {"embedding": [1.0, 0.0]},
        bad: {"embedding": [1.0, 0.0]},
        _day_view_id(bad, "obstacle"): {"embedding": [0.0, 1.0]},
        _day_view_id(bad, "solution"): {"embedding": [0.0, 1.0]},
    }
    _zero_daily_peers(tmp_path, cache)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    text = recall_memory("zzzz media delivery", staging=tmp_path, mode="guidance")
    assert good in text and other in text
    assert bad not in text


def test_daily_guidance_shared_event_orders_by_card_score(tmp_path, monkeypatch):
    """Two cards that share one centroid still sort by their own text score."""
    closer = "mem-2026-08-02-procedure-000000000011"
    farther = "mem-2026-08-02-procedure-000000000012"
    event = "mem-2026-08-09-event-000000000013"
    _dp_card(tmp_path, closer, "procedure")
    _dp_card(tmp_path, farther, "procedure")
    (tmp_path / "daily" / "2026-08-09.md").write_text(
        _block(
            mem_id=event,
            type_="event",
            entity="Guide",
            body="Beginning: both procedures share this episode.",
            extra=f"related: [{closer}, {farther}]\n",
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_args: None)
    monkeypatch.setattr(
        "recall.embed_cache.load_cache",
        lambda: {
            closer: {"embedding": _unit_vec(0.50)},
            farther: {"embedding": _unit_vec(0.20)},
            event: {"embedding": [1.0, 0.0]},
        },
    )
    text = recall_memory("zzzz event situation", staging=tmp_path, mode="guidance")
    assert text.index(closer) < text.index(farther)


def test_daily_guidance_keeps_card_when_only_the_event_clears_the_floor(tmp_path, monkeypatch):
    """A 0.20 card score stays under the shared cosine gate; the event centroid does not.

    The event centroid has to clear the kind's deviation cutoff. A raw 0.20 body
    does not, and a lower raw floor cannot bring that body back by itself.
    """
    lifted = "mem-2026-08-02-procedure-000000000021"
    plain = "mem-2026-08-02-procedure-000000000022"
    filler = "mem-2026-08-02-procedure-000000000024"
    event = "mem-2026-08-09-event-000000000023"
    _dp_card(tmp_path, lifted, "procedure")
    _dp_card(tmp_path, plain, "procedure")
    _dp_card(tmp_path, filler, "procedure")
    (tmp_path / "daily" / "2026-08-09.md").write_text(
        _block(
            mem_id=event,
            type_="event",
            entity="Guide",
            body="Beginning: only one procedure is named.",
            related=lifted,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *_args: None)
    cache = {
        lifted: {"embedding": _unit_vec(0.20)},
        plain: {"embedding": _unit_vec(0.20)},
        filler: {"embedding": [1.0, 0.0]},
        event: {"embedding": [1.0, 0.0]},
    }
    _zero_daily_peers(tmp_path, cache)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    text = recall_memory("zzzz event situation", staging=tmp_path, mode="guidance")
    assert lifted in text
    assert plain not in text


def test_daily_guidance_without_a_vector_stays_on_keywords(tmp_path, monkeypatch):
    """A cold cache keeps legacy recall working, and an exclusion still blocks a card.

    A free-text audience no longer has to appear verbatim after "for" or "给".
    """
    mid = "mem-2026-08-06-decision-000000000031"
    _dp_card(tmp_path, mid, "decision")
    seen: list[str] = []

    def _lexical(*_a, **_k):
        seen.append("lexical")
        return [{"id": mid, "bm25": -1.0}]

    def _rerank(*_a, **_k):
        seen.append("rerank")
        return ""

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr("recall.tools.search_lexical", _lexical)
    monkeypatch.setattr("recall.tools.rerank_embed", _rerank)
    text = recall_memory("balance the kinds", staging=tmp_path, mode="guidance")
    assert mid in text
    assert seen == ["lexical"]

    path = tmp_path / "daily" / f"{mid}.md"
    path.write_text(
        _block(mem_id=mid, type_="decision", entity="Guide", body="Prefer short copy.",
               extra="compatibility: {audience: Grade 6 teachers, constraints: [], exclusions: [external recipients]}\n"),
        encoding="utf-8",
    )
    assert mid in recall_memory("Draft this for parents", staging=tmp_path, mode="guidance")
    assert mid in recall_memory("Not for Grade 6 teachers", staging=tmp_path, mode="guidance")
    assert "channel=miss" in recall_memory("Draft for Grade 6 teachers and external recipients", staging=tmp_path, mode="guidance")
    assert mid in recall_memory("Draft for Grade 6 teachers", staging=tmp_path, mode="guidance")


def test_daily_guidance_full_miss(tmp_path, monkeypatch):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    _guidance_rows(monkeypatch, [])
    text = recall_memory("nothing here", staging=tmp_path, mode="guidance")
    assert "channel=miss" in text


def test_daily_deviation_cutoff_drops_a_mid_score(monkeypatch):
    """A daily score above 0.39 still drops when it is under the kind's mean plus three deviations.

    The trace stores that computed cutoff. A card above it can survive, and a
    weak intent on that survivor cannot.
    """
    import math
    from types import SimpleNamespace

    from recall.tools import _daily_dp_from_vectors

    def emb(score: float) -> list[float]:
        return [score, math.sqrt(1.0 - score * score)]

    rows = [("mid", 0.45)] + [(f"bulk-{i}", 0.40) for i in range(46)] + [("high", 0.99)]
    records = []
    cache = {}
    for name, score in rows:
        records.append(SimpleNamespace(
            item_type="decision", block_id=name, day="2026-09-01", body=name,
            related=(), parsed={"importance": 3, "compatibility": {}},
        ))
        cache[name] = {"embedding": emb(score)}
    store = SimpleNamespace(records=records)
    monkeypatch.setattr("recall.tools.linked_event_scores", lambda *_a, **_k: {})

    def check(card_id, _scope):
        if card_id == "high":
            return True, {"task": 0.90, "intent": 0.10}
        return True, {"task": 0.80, "audience": 0.80, "situation": 0.80, "intent": 0.80}

    trace: dict = {"selected": []}
    text = _daily_dp_from_vectors(
        "remind the parent", k=4, store=store, query_vec=[1.0, 0.0], cache=cache, trace=trace,
        mean_dir=None, compatibility_check=check,
    )
    assert "mid" not in text
    assert "high" not in text
    assert trace["selected"] == [] or all(item["threshold"] != 0.39 for item in trace["selected"])

    def keep_high(card_id, _scope):
        return True, {"task": 0.80, "audience": 0.80, "situation": 0.80, "intent": 0.80}

    trace = {"selected": []}
    text = _daily_dp_from_vectors(
        "remind the parent", k=4, store=store, query_vec=[1.0, 0.0], cache=cache, trace=trace,
        mean_dir=None, compatibility_check=keep_high,
    )
    assert "high" in text
    assert "mid" not in text
    assert trace["selected"][0]["threshold"] > 0.45


def test_field_floor_rejects_a_weak_field_and_keeps_a_complete_one():
    """Each populated field has to clear 0.20. A strong task does not cover a weak intent.

    A field that was never scored is not a failure. An empty score map is,
    because the weighted total used to treat that absence as a pass.
    """
    from monthly_actions import _populated_fields_clear

    assert _populated_fields_clear(
        {"task": 0.8, "audience": 0.8, "situation": 0.8, "intent": 0.8}
    )
    assert _populated_fields_clear({"task": 0.20, "audience": 0.20, "situation": 0.20, "intent": 0.20})
    assert _populated_fields_clear({"task": 0.8, "intent": 0.8})
    assert not _populated_fields_clear({"task": 0.9, "audience": 0.9, "situation": 0.9, "intent": 0.19})
    assert _populated_fields_clear({})
    assert not _populated_fields_clear({}, require=True)


def test_scope_variance_weights_follow_the_spread():
    """A flat scope must not outvote the one column that actually separates the cards.

    Equal weights are the fallback when the candidate set sits together on every
    field. A missing field counts as 0 so it cannot invent spread.
    """
    from recall.tools import _scope_variance_weights

    spread = _scope_variance_weights(
        [
            {"task": 0.5, "audience": 0.2, "situation": 0.2, "intent": 0.2},
            {"task": 0.5, "audience": 0.2, "situation": 0.2, "intent": 0.8},
            {"task": 0.5, "audience": 0.2, "situation": 0.2},
        ]
    )
    assert spread["intent"] > 0.99
    assert spread["task"] < 0.01
    assert spread["audience"] < 0.01
    assert spread["situation"] < 0.01
    flat = _scope_variance_weights(
        [
            {"task": 0.4, "audience": 0.4, "situation": 0.4, "intent": 0.4},
            {"task": 0.4, "audience": 0.4, "situation": 0.4, "intent": 0.4},
        ]
    )
    assert flat == {"task": 0.25, "audience": 0.25, "situation": 0.25, "intent": 0.25}


def test_guidance_scope_cosine_reads_the_cache_without_the_cone(tmp_path, monkeypatch):
    """A cached scope row is plain cosine, including when that cosine is under the old 0.13 floor.

    Residualizing against the cone drops a query that lies on the cone, so the
    card never gets a score. The card text must not be encoded again at search.
    """
    import hashlib
    import json

    from recall.embed import _cosine
    from recall.ids import BlockIndex
    import recall.tools as recall_tools
    from recall.tools import _guidance_recall

    recall_tools._CONTEXT_SNAPSHOT = None
    staging = tmp_path / "staging"
    staging.mkdir()
    cache_root = tmp_path / "embeddings"
    cache_root.mkdir()
    card_id = "month:2026-09:card"
    card_scope = {
        "task": "CACHED CARD TASK",
        "audience": "妈妈",
        "situation": None,
        "intent": "remind",
        "constraints": [],
        "exclusions": [],
    }
    digest = hashlib.sha256(json.dumps(card_scope, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    meta = {
        "dim": 2,
        "compatibility": {
            card_id: {
                "hash": digest,
                "model": "gte-multilingual-base",
                "vectors": {"task": {"vector": [1.0, 20.0]}, "intent": {"vector": [1.0, 20.0]}},
            }
        },
    }
    encoded: list[str] = []

    def _encode(texts):
        encoded.extend(texts)
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setenv("MYMEMORY_EMBED_FORCE", "1")
    monkeypatch.setattr("recall.embed_cache._cache_root", lambda: cache_root)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.embed_cache._load_meta", lambda: meta)
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None, meta=None: [1.0, 0.0])
    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "structured")
    monkeypatch.setattr("worker_llm._plugin_worker_runtime", lambda *_a, **_k: {"model": "glm-test"})
    monkeypatch.setattr("recall.tools._daily_dp_from_vectors", lambda *_a, **_k: "miss\n")

    def _oneshot(*_a, **_k):
        return {
            "failed": False,
            "model": "glm-test",
            "api_calls": 1,
            "tool_args": {
                "rewrite": "send the note",
                "compatibility": {
                    "task": "send the note",
                    "audience": "妈妈",
                    "situation": None,
                    "intent": "remind",
                    "constraints": [],
                    "exclusions": [],
                },
            },
        }

    monkeypatch.setattr("worker_llm.run_worker_llm_oneshot", _oneshot)
    captured: dict = {}

    def _rank(*_a, compatibility_check=None, **_k):
        eligible, scores = compatibility_check(card_id, card_scope, "send the note please", [1.0, 0.0])
        captured["eligible"] = eligible
        captured["scores"] = scores
        return []

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", _rank)
    trace: dict = {"session_id": "scope-cosine"}
    _guidance_recall(
        "send the note please",
        staging=staging,
        store=BlockIndex(staging),
        k=4,
        trace=trace,
    )
    expected = round(_cosine([1.0, 0.0], [1.0, 20.0]), 6)
    assert captured["eligible"] is False
    assert captured["scores"]["task"] == expected
    assert expected < 0.13
    assert "CACHED CARD TASK" not in encoded
    assert trace["compatibility"][0]["reason"] == "field_floor"
    assert trace["compatibility"][0]["scores"]["task"] == expected


def test_constraint_paraphrase_stays_eligible_and_a_conflict_rejects(tmp_path, monkeypatch):
    """A card constraint the message paraphrases is unknown. An exclusion or a missed prerequisite rejects.

    The literal phrase used to be the pass test, so a parent message never
    reached the scope cosine. A direct contradiction still has to lose.
    """
    from recall.ids import BlockIndex
    from recall.tools import _guidance_recall

    monkeypatch.setenv("MYMEMORY_EMBED_FORCE", "1")
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.embed_cache._load_meta", lambda: {"compatibility": {}})
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None, meta=None: None)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0] for _text in texts])
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "structured")
    monkeypatch.setattr("worker_llm._plugin_worker_runtime", lambda *_a, **_k: {"model": "glm-test"})
    monkeypatch.setattr("recall.tools._daily_dp_from_vectors", lambda *_a, **_k: "## Memory / recall  channel=miss\n")

    def _oneshot(*_a, **_k):
        return {"failed": False, "model": "glm-test", "api_calls": 1, "tool_args": {
            "rewrite": "remind the parent",
            "compatibility": {
                "task": "remind the parent", "audience": "妈妈", "situation": None, "intent": "ask",
                "constraints": ["gym is full"], "exclusions": [],
            },
        }}

    monkeypatch.setattr("worker_llm.run_worker_llm_oneshot", _oneshot)
    captured: dict = {}

    def _rank(*_a, compatibility_check=None, **_k):
        captured["paraphrase"] = compatibility_check("month:2026-09:para", {
            "task": "gym is full so tell the parent", "audience": None, "situation": None,
            "intent": None, "constraints": ["upload tonight"], "exclusions": [],
        }, "please remind the parent", None)
        captured["exclusion"] = compatibility_check("month:2026-09:ex", {
            "task": "gym is full", "audience": None, "situation": None, "intent": None,
            "constraints": [], "exclusions": ["parent"],
        }, "please remind the parent", None)
        captured["prerequisite"] = compatibility_check("month:2026-09:pre", {
            "task": "unrelated card", "audience": None, "situation": None, "intent": None,
            "constraints": [], "exclusions": [],
        }, "please remind the parent", None)
        return []

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", _rank)
    trace: dict = {"session_id": "constraint-scope"}
    _guidance_recall("please remind the parent", staging=tmp_path, store=BlockIndex(tmp_path), k=4, trace=trace)
    reasons = {entry["id"]: entry["reason"] for entry in trace["compatibility"]}
    assert captured["paraphrase"][0] is True
    assert reasons["month:2026-09:para"] == "constraint_unknown"
    assert captured["exclusion"][0] is False
    assert reasons["month:2026-09:ex"] == "explicit_exclusion"
    assert captured["prerequisite"][0] is False
    assert reasons["month:2026-09:pre"] == "required_scope_unverified"


def test_monthly_hit_skips_daily_and_a_double_miss_stays_a_miss(tmp_path, monkeypatch):
    """One qualifying monthly card stops the search. Two empty tiers stay a miss.

    A monthly rejection used to return before daily cards were scored. That
    skip remains only when the monthly tier already has a card to show.
    """
    import sys

    from recall.tools import recall_memory

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    import monthly_actions

    monkeypatch.setenv("MYMEMORY_EMBED_FORCE", "1")
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0] for _text in texts])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.embed_cache._load_meta", lambda: {})
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None, meta=None: None)
    calls = {"daily": 0}

    def monthly_hit(*_a, **_k):
        return [{"kind": "decision", "via": "context", "sim": 0.4, "s_trig": 0.4, "s_view": 0.4, "s_use": 0.0,
                 "rank": 0.4, "compatibility": {}, "row": type("Row", (), {"id": "mem-month", "context": "parent note",
                 "text": "soften the note", "exceptions": ""})()}]

    def daily(*_a, **_k):
        calls["daily"] += 1
        return "## Memory / recall  channel=daily_dp\n"

    monkeypatch.setattr(monthly_actions, "rank_monthly_guidance", monthly_hit)
    monkeypatch.setattr("recall.tools._daily_dp_from_vectors", daily)
    monkeypatch.setattr(monthly_actions, "format_guidance_hits", lambda hits: "## Memory / recall  channel=monthly_guidance\n")
    text = recall_memory("remind the parent", staging=tmp_path, mode="guidance")
    assert "channel=monthly_guidance" in text
    assert calls["daily"] == 0

    def monthly_reject(*_a, compatibility_check=None, **_k):
        compatibility_check("month:2026-09:no", {"exclusions": ["parent"]})
        return []

    def daily_miss(*_a, **_k):
        calls["daily"] += 1
        return "## Memory / recall  channel=miss  q=remind the parent\n"

    monkeypatch.setattr(monthly_actions, "rank_monthly_guidance", monthly_reject)
    monkeypatch.setattr("recall.tools._daily_dp_from_vectors", daily_miss)
    trace: dict = {}
    text = recall_memory("remind the parent", staging=tmp_path, mode="guidance", _trace=trace)
    assert "channel=miss" in text
    assert calls["daily"] == 1
    assert trace["reason"] == "monthly_compatibility_rejected"


def test_daily_scope_admission_orders_the_stronger_body_first(monkeypatch):
    """Daily uses the same cutoff, then the stronger body, including a card under the old 0.39 gate.

    A high body score on a rejected scope must not re-enter through the daily gate.
    """
    from types import SimpleNamespace

    from recall.tools import _apply_scope_order, _daily_dp_from_vectors

    low = SimpleNamespace(
        item_type="decision", block_id="low-body", day="2026-09-01", body="low body",
        parsed={"importance": 1, "compatibility": {}},
    )
    high = SimpleNamespace(
        item_type="decision", block_id="high-body", day="2026-09-01", body="high body",
        parsed={"importance": 9, "compatibility": {}},
    )
    rejected = SimpleNamespace(
        item_type="decision", block_id="rejected-body", day="2026-09-01", body="rejected body",
        parsed={"importance": 10, "compatibility": {}},
    )
    store = SimpleNamespace(records=[low, high, rejected])
    monkeypatch.setattr("recall.tools.linked_event_scores", lambda *_a, **_k: {})

    def check(card_id, _scope):
        if card_id == "rejected-body":
            return False, {}
        return True, {"task": 0.8, "audience": 0.8, "situation": 0.8, "intent": 0.8}

    def prepare(hits, relock=True):
        _apply_scope_order(hits, state={}, relock=relock)

    prepare.prepare = prepare
    trace: dict = {"selected": []}
    text = _daily_dp_from_vectors(
        "remind the parent", k=4, store=store, query_vec=[1.0, 0.0], cache={}, trace=trace,
        compatibility_check=check, scope_candidates=prepare,
    )
    assert text.index("high-body") < text.index("low-body")
    assert "rejected-body" not in text


def test_recall_credits_every_hit_and_partial_neighbors(tmp_path, monkeypatch):
    """Hits get a full recall; a shown neighbor gets fractional credit only."""
    from datetime import date

    from recall.tools import _recall_then_expand

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    hits = [
        "mem-2026-08-06-fact-000000000021",
        "mem-2026-08-06-fact-000000000022",
        "mem-2026-08-06-fact-000000000023",
    ]
    neighbor = "mem-2026-08-06-fact-000000000031"
    two_hop = "mem-2026-08-06-fact-000000000032"
    for mid in (*hits, neighbor, two_hop):
        extra = ""
        if mid == neighbor:
            extra = "recall_n: 1\nlast_recall_at: '2020-01-01'\nfirst_seen: '2020-01-01'\n"
        daily = tmp_path / "daily"
        daily.mkdir(parents=True, exist_ok=True)
        (daily / f"{mid[-6:]}.md").write_text(
            _block(mem_id=mid, type_="fact", entity="N", body="n", extra=extra),
            encoding="utf-8",
        )
    found = (
        "## Memory / recall  channel=key_word_match  q=anything\n"
        + "\n".join(
            f"## Memory / block  channel=key_word_match  file=daily/{mid[-6:]}.md\n"
            f"id: {mid}\n"
            f"related: [{neighbor}, {two_hop}]\n"
            "---\n"
            f"body cites {neighbor} and {two_hop}\n"
            for mid in hits
        )
    )
    blob = (
        "## Memory / expand  seed=x  depth=2\n"
        f"- π=0.20  {neighbor}  2026-08-06\n"
        f"- π=0.10  {two_hop}  2026-08-06\n"
        f"- π=0.10  {hits[0]}  2026-08-06\n"
    )
    monkeypatch.setattr("recall.tools.recall_memory", lambda *_a, **_k: found)
    monkeypatch.setattr("recall.tools.expand_memory", lambda *_a, **_k: blob)
    monkeypatch.setattr("recall.tools.load_edges", lambda *_a, **_k: [])

    def _adj(_edges, min_weight=0.5):
        del min_weight
        return {
            hits[0]: {
                neighbor: (1.0, "related", "x"),
                hits[1]: (1.0, "related", "x"),
            }
        }

    monkeypatch.setattr("recall.tools.adjacency", _adj)
    text = _recall_then_expand("anything", staging=tmp_path)
    assert "## Memory / expand" not in text
    _drain_stamps()
    from recall.ids import BlockIndex

    store = BlockIndex(tmp_path)
    today = date.today().isoformat()
    for mid in hits:
        parsed = store.get(mid).parsed
        assert float(parsed["recall_n"]) == 1.0
        assert str(parsed["last_recall_at"])[:10] == today
    neighbor_row = store.get(neighbor).parsed
    assert abs(float(neighbor_row["recall_n"]) - 1.25) < 1e-9
    assert str(neighbor_row["last_recall_at"])[:10] == "2020-01-01"
    assert "recall_n" not in store.get(two_hop).parsed


def _stamp_queue_rows(home: Path) -> list[dict]:
    """Read stamp-queue ledger rows so a test can join enqueue to finish by job_id."""
    path = home / "metrics" / "llm-usage.jsonl"
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if row.get("purpose") == "stamp_queue":
            rows.append(row)
    return rows


def test_stamp_queue_runs_jobs_in_enqueue_order(tmp_path, monkeypatch):
    """Two overlapping stamp jobs must write in FIFO order, not race the same daily file."""
    from recall.strength import drain_stamp_queue, enqueue_stamp_job

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    order: list[str] = []
    enqueue_stamp_job(lambda: order.append("first"))
    enqueue_stamp_job(lambda: order.append("second"))
    drain_stamp_queue()
    assert order == ["first", "second"]


def test_stamp_queue_ledger_records_enqueue_start_finish(tmp_path, monkeypatch):
    """Each queued stamp job must leave enqueue, start, and finish rows on the usage ledger."""
    from recall.strength import drain_stamp_queue, enqueue_stamp_job

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    enqueue_stamp_job(lambda: None, kind="full_hit_stamp", card_ids=["mem-a"], trace_id="trace-1")
    enqueue_stamp_job(lambda: None, kind="neighbor_stamp", card_ids=["mem-a"], trace_id="trace-1")
    drain_stamp_queue()
    rows = _stamp_queue_rows(tmp_path)
    events_by_job: dict[str, list[str]] = {}
    for row in rows:
        retrieval = row["retrieval"]
        events_by_job.setdefault(retrieval["job_id"], []).append(retrieval["event"])
        assert row["plugin"] == "memory-stamp"
        assert row["api_calls"] == 0
        assert retrieval["trace_id"] == "trace-1"
    assert len(events_by_job) == 2
    for events in events_by_job.values():
        assert events == ["enqueue", "start", "finish"]
    kinds = [row["retrieval"]["kind"] for row in rows if row["retrieval"]["event"] == "finish"]
    assert kinds == ["full_hit_stamp", "neighbor_stamp"]


def test_stamp_queue_ledger_records_fail_then_next_job(tmp_path, monkeypatch):
    """A failed stamp job must log fail with exception type only, then the next job still runs."""
    from recall.strength import drain_stamp_queue, enqueue_stamp_job

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    ran: list[str] = []

    def _boom() -> None:
        raise RuntimeError("secret card body must not land on the ledger")

    enqueue_stamp_job(_boom, kind="full_hit_stamp", card_ids=["mem-fail"])
    enqueue_stamp_job(lambda: ran.append("next"), kind="neighbor_stamp", card_ids=["mem-next"])
    drain_stamp_queue()
    assert ran == ["next"]
    rows = _stamp_queue_rows(tmp_path)
    fail_rows = [row for row in rows if row["retrieval"]["event"] == "fail"]
    assert len(fail_rows) == 1
    fail = fail_rows[0]["retrieval"]
    assert fail["kind"] == "full_hit_stamp"
    assert fail["error_type"] == "RuntimeError"
    blob = json.dumps(fail_rows[0])
    assert "secret card body" not in blob
    finish_kinds = [row["retrieval"]["kind"] for row in rows if row["retrieval"]["event"] == "finish"]
    assert finish_kinds == ["neighbor_stamp"]


def test_handle_tool_ledger_traces_stamp_jobs(staging, tmp_path, monkeypatch):
    """A drained id-open recall must leave stamp-queue rows joined to that recall trace_id."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    handle_tool("recall_memory", {"query": SEED}, staging=staging)
    _drain_stamps()
    ledger = [
        json.loads(line)
        for line in (tmp_path / "metrics" / "llm-usage.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    recall_rows = [row for row in ledger if row.get("purpose") == "recall_memory"]
    assert len(recall_rows) == 1
    trace_id = recall_rows[0]["retrieval"]["trace_id"]
    stamp_rows = [row for row in ledger if row.get("purpose") == "stamp_queue"]
    assert stamp_rows
    assert all(row["retrieval"]["trace_id"] == trace_id for row in stamp_rows)
    finish = {
        row["retrieval"]["kind"]: row["retrieval"]["card_ids"]
        for row in stamp_rows
        if row["retrieval"]["event"] == "finish"
    }
    assert SEED in finish["full_hit_stamp"]
    assert "neighbor_stamp" in finish
    assert SEED in finish["neighbor_stamp"]


def test_neighbor_stamp_finish_ids_include_direct_neighbor_not_two_hop(tmp_path, monkeypatch):
    """Neighbor finish ids must name the credited direct neighbor and omit a two-hop card."""
    from recall.tools import _recall_then_expand

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    hits = [
        "mem-2026-08-06-fact-000000000021",
        "mem-2026-08-06-fact-000000000022",
        "mem-2026-08-06-fact-000000000023",
    ]
    neighbor = "mem-2026-08-06-fact-000000000031"
    two_hop = "mem-2026-08-06-fact-000000000032"
    for mid in (*hits, neighbor, two_hop):
        extra = ""
        if mid == neighbor:
            extra = "recall_n: 1\nlast_recall_at: '2020-01-01'\nfirst_seen: '2020-01-01'\n"
        daily = tmp_path / "daily"
        daily.mkdir(parents=True, exist_ok=True)
        (daily / f"{mid[-6:]}.md").write_text(
            _block(mem_id=mid, type_="fact", entity="N", body="n", extra=extra),
            encoding="utf-8",
        )
    found = (
        "## Memory / recall  channel=key_word_match  q=anything\n"
        + "\n".join(
            f"## Memory / block  channel=key_word_match  file=daily/{mid[-6:]}.md\n"
            f"id: {mid}\n"
            f"related: [{neighbor}, {two_hop}]\n"
            "---\n"
            f"body cites {neighbor} and {two_hop}\n"
            for mid in hits
        )
    )
    blob = (
        "## Memory / expand  seed=x  depth=2\n"
        f"- π=0.20  {neighbor}  2026-08-06\n"
        f"- π=0.10  {two_hop}  2026-08-06\n"
        f"- π=0.10  {hits[0]}  2026-08-06\n"
    )
    monkeypatch.setattr("recall.tools.recall_memory", lambda *_a, **_k: found)
    monkeypatch.setattr("recall.tools.expand_memory", lambda *_a, **_k: blob)
    monkeypatch.setattr("recall.tools.load_edges", lambda *_a, **_k: [])

    def _adj(_edges, min_weight=0.5):
        del min_weight
        return {
            hits[0]: {
                neighbor: (1.0, "related", "x"),
                hits[1]: (1.0, "related", "x"),
            }
        }

    monkeypatch.setattr("recall.tools.adjacency", _adj)
    _recall_then_expand("anything", staging=tmp_path, trace={"trace_id": "trace-neigh"})
    _drain_stamps()
    finish = [
        row["retrieval"]
        for row in _stamp_queue_rows(tmp_path)
        if row["retrieval"]["event"] == "finish" and row["retrieval"]["kind"] == "neighbor_stamp"
    ]
    assert len(finish) == 1
    ids = finish[0]["card_ids"]
    assert neighbor in ids
    assert two_hop not in ids
    for mid in hits:
        assert mid in ids


def test_miss_and_ghost_recall_write_no_stamp_queue_rows(tmp_path, monkeypatch):
    """A miss or unresolved id must not enqueue stamp jobs or ledger rows."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    write_fake_staging(tmp_path)
    miss = handle_tool("recall_memory", {"query": "qzxnmprefersdeckstructure"}, staging=tmp_path)
    ghost = handle_tool(
        "recall_memory",
        {"query": "mem-2026-01-01-fact-ffffffffffff"},
        staging=tmp_path,
    )
    _drain_stamps()
    assert "channel=miss" in miss or "miss" in miss
    assert "channel=miss" in ghost or "miss" in ghost
    assert _stamp_queue_rows(tmp_path) == []


def test_ack_guidance_returns_miss_without_encoding(tmp_path, monkeypatch):
    """An acknowledgment must not encode, or a nod would inject whatever card is nearest."""
    calls: list = []
    monkeypatch.setattr(
        "recall.embed._encode_texts",
        lambda texts: calls.append(list(texts)) or [[1.0, 0.0]],
    )
    monkeypatch.setattr("recall.embed.embed_enabled", lambda staging=None: True)
    from recall.tools import recall_memory

    text = recall_memory("哈哈", staging=tmp_path, mode="guidance")
    assert "channel=miss" in text
    assert calls == []


def test_history_decision_matches_the_pile_stops():
    """The offline grid must stop where the live pile stops, or calibration would ship a looser rule."""
    from recall.probe_guidance_gate import _history_decision

    labels = {"right"}
    step0 = [("right", 0.95), ("other", 0.40)]
    kind, used = _history_decision([step0], labels, floor=0.85, margin=0.10, eps=0.15, gate=0.92, positive=True)
    assert kind == "step0" and used == 1

    missed = [[("right", 0.40), ("other", 0.20)], [("right", 0.90), ("other", 0.70)]]
    kind, used = _history_decision(missed, labels, floor=0.85, margin=0.10, eps=0.15, gate=0.92, positive=True)
    assert kind == "pile" and used == 2

    close = [[("right", 0.40), ("other", 0.20)], [("right", 0.90), ("other", 0.85)]]
    kind, used = _history_decision(close, labels, floor=0.85, margin=0.10, eps=0.15, gate=0.92, positive=True)
    assert kind == "miss" and used == 2

    wrong = [[("other", 0.95), ("right", 0.40)]]
    kind, used = _history_decision(wrong, labels, floor=0.85, margin=0.10, eps=0.15, gate=0.92, positive=True)
    assert kind == "miss" and used == 1

    flat = [
        [("right", 0.40), ("other", 0.39)],
        [("right", 0.40), ("other", 0.39)],
        [("right", 0.99), ("other", 0.10)],
    ]
    kind, used = _history_decision(flat, labels, floor=0.85, margin=0.10, eps=0.15, gate=0.92, positive=True)
    assert kind == "miss" and used == 2


def test_guidance_cutoff_keeps_only_scores_above_mean_plus_two_std():
    """One global cutoff drops a flat set and a score that only ties the bar."""
    from recall.tools import guidance_score_cutoff

    kept, stats = guidance_score_cutoff([0, 0, 0, 0, 0, 10])
    assert kept == [5]
    assert stats["reason"] == "mean_plus_two_std"
    assert stats["cutoff"] > 0
    flat, flat_stats = guidance_score_cutoff([2, 2, 2])
    assert flat == []
    assert flat_stats["reason"] == "zero_variance"


def test_rerank_background_keeps_unknown_fields_null():
    """A missing compatibility fact must not become a constraint for the reranker."""
    from recall.tools import guidance_rerank_background

    text = guidance_rerank_background(
        "send the file",
        {
            "task": "send",
            "audience": None,
            "situation": "any",
            "intent": "",
            "constraints": [],
            "exclusions": None,
            "extra": "ignore me",
        },
    )
    payload = json.loads(text.split("compatibility: ", 1)[1])
    assert payload["task"] == "send"
    assert payload["audience"] is None
    assert payload["situation"] is None
    assert payload["intent"] is None
    assert payload["constraints"] == []
    assert payload["exclusions"] == []
    assert "extra" not in payload


def test_explicit_guidance_waits_long_enough_for_the_profile(tmp_path, monkeypatch):
    """A tool call must not discard the compatibility model after embedding uses the old 7s budget."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    seen = {}

    def oneshot(*_args, **kwargs):
        seen["timeout"] = kwargs.get("timeout_s")
        return {"failed": True, "llm_issue": "stopped"}

    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "structured")
    monkeypatch.setattr("worker_llm._plugin_worker_runtime", lambda *_a, **_k: {"model": "guidance-test"})
    monkeypatch.setattr("worker_llm.run_worker_llm_oneshot", oneshot)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]] * len(texts))
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.embed_cache._load_meta", lambda: {})
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda *a, **k: None)
    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", lambda *_a, **_k: [])
    from recall.tools import monthly_guidance

    payload = json.loads(monthly_guidance("draft the parent note", staging=tmp_path, session_id="sess-profile"))
    assert seen["timeout"] >= 25
    assert payload["profile_status"] != "timeout"


def test_capture_asks_for_sixteen_and_skips_daily_fallback(tmp_path, monkeypatch):
    """The explicit tool widens the monthly shortlist and does not fill it from daily cards."""
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    seen = {}

    def rank(*_args, **kwargs):
        seen["limit"] = kwargs.get("limit")
        return []

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", rank)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "")
    from recall.tools import _guidance_recall

    capture: dict = {}
    text = _guidance_recall(
        "draft the parent note",
        k=8,
        staging=tmp_path,
        store=BlockIndex(tmp_path),
        capture=capture,
    )
    assert text == ""
    assert seen["limit"] == 16
    assert capture["hits"] == []


def test_monthly_guidance_returns_the_card_above_the_global_cutoff(tmp_path, monkeypatch):
    """Compatibility text reaches the reranker, and only the separated card comes back."""
    import sys
    from types import SimpleNamespace

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    hits = []
    for index in range(6):
        hits.append({
            "kind": "decision" if index < 3 else "procedure",
            "row": SimpleNamespace(
                id=f"mem-2026-08-key-decision-{index}",
                text=f"rule {index}",
                context="planning",
                exceptions="",
                trigger="task",
                solution=f"step {index}",
                obstacles=(),
            ),
            "via": "index",
            "compatibility": {"task": 0.9},
        })

    def rank(*_args, **kwargs):
        assert kwargs["limit"] == 16
        return hits

    monkeypatch.setattr("monthly_actions.rank_monthly_guidance", rank)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "")
    seen = {}

    def score(pairs, **_kwargs):
        seen["background"] = pairs[0][0]
        return [0, 0, 0, 0, 0, 10]

    monkeypatch.setattr("recall.tools.score_guidance_pairs", score)
    from recall.tools import monthly_guidance

    payload = json.loads(monthly_guidance(
        "draft the parent note",
        staging=tmp_path,
        history=[(1.0, "earlier parent note")],
    ))
    assert payload["reranker_status"] == "ok"
    assert [card["id"] for card in payload["cards"]] == ["mem-2026-08-key-decision-5"]
    assert payload["cards"][0]["kind"] == "procedure"
    assert payload["cards"][0]["embedding_rank"] == 6
    assert payload["shortlist_counts"] == {"decision": 3, "procedure": 3, "total": 6}
    assert "compatibility:" in seen["background"]
    assert "ask whether to use it" in payload["uncertainty"]
    assert payload["timings_ms"]["rerank"] >= 0
    assert "not proof" in payload["note"]


def test_monthly_guidance_fail_open_when_the_reranker_is_unavailable(tmp_path, monkeypatch):
    """A missing reranker returns no cards instead of injecting the embedding shortlist."""
    import sys
    from types import SimpleNamespace

    from recall.embed import GuidanceRerankError

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "monthly"))
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "")
    monkeypatch.setattr(
        "monthly_actions.rank_monthly_guidance",
        lambda *_a, **_k: [{
            "kind": "decision",
            "row": SimpleNamespace(id="mem-kept", text="rule", context="", exceptions=""),
            "via": "index",
        }],
    )

    def boom(*_args, **_kwargs):
        raise GuidanceRerankError("unavailable", "missing")

    monkeypatch.setattr("recall.tools.score_guidance_pairs", boom)
    from recall.tools import monthly_guidance

    payload = json.loads(monthly_guidance("draft it", staging=tmp_path))
    assert payload["reranker_status"] == "unavailable"
    assert payload["cards"] == []
    assert payload["cutoff"]["reason"] == "unavailable"


def test_guidance_reranker_reuses_one_session_and_rejects_a_bad_batch(tmp_path, monkeypatch):
    """The ONNX session loads once, batches stay bounded, and a bad logit fails open."""
    from types import SimpleNamespace

    import numpy as np

    from recall.embed import reset_guidance_reranker, score_guidance_pairs

    reset_guidance_reranker()
    loads = {"tok": 0, "sess": 0}
    batches: list[int] = []

    class FakeTok:
        def enable_truncation(self, **_kwargs):
            return None

        def enable_padding(self, **_kwargs):
            return None

        def encode_batch(self, pairs):
            return [
                SimpleNamespace(ids=[1, 2], attention_mask=[1, 1], type_ids=[0, 1])
                for _pair in pairs
            ]

    class FakeSession:
        def __init__(self, *_args, **_kwargs):
            loads["sess"] += 1

        def get_inputs(self):
            return [
                SimpleNamespace(name=name)
                for name in ("input_ids", "attention_mask", "token_type_ids")
            ]

        def run(self, _unused, feeds):
            count = len(feeds["input_ids"])
            batches.append(count)
            return [np.asarray([[0.2]] * count)]

    def from_file(_path):
        loads["tok"] += 1
        return FakeTok()

    model = tmp_path / "model.onnx"
    model.write_bytes(b"not-a-real-model")
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MYMEMORY_BGE_RERANKER", str(tmp_path))
    monkeypatch.setattr("tokenizers.Tokenizer.from_file", from_file)
    monkeypatch.setattr("onnxruntime.InferenceSession", FakeSession)
    scores = score_guidance_pairs([("q", "a")])
    again = score_guidance_pairs([("q", str(i)) for i in range(5)], batch_size=2)
    assert scores == [0.2]
    assert again == [0.2, 0.2, 0.2, 0.2, 0.2]
    assert batches == [1, 2, 2, 1]
    assert loads == {"tok": 1, "sess": 1}

    class BadSession(FakeSession):
        def __init__(self, *_args, **_kwargs):
            return None

        def run(self, _unused, feeds):
            return [np.asarray([[0.2], [0.3]])]

    reset_guidance_reranker()
    monkeypatch.setattr("onnxruntime.InferenceSession", BadSession)
    try:
        score_guidance_pairs([("q", "only")])
        raised = False
    except Exception as exc:
        raised = getattr(exc, "status", "") == "malformed"
    assert raised
    reset_guidance_reranker()


def _write_two_span_cards(tmp_path: Path) -> tuple[str, str]:
    """Two live cards with different source sessions so a later search can target either pin."""
    daily = tmp_path / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (tmp_path / "weekly").mkdir(exist_ok=True)
    (tmp_path / "monthly").mkdir(exist_ok=True)
    first = "mem-2026-12-16-event-aaaaaaaaaaaa"
    second = "mem-2026-12-17-event-bbbbbbbbbbbb"
    (daily / "2026-12-16.md").write_text(
        "---\n"
        f"id: {first}\n"
        "type: event\n"
        "entity: SpanTopic\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session sess-first#100-150]\n"
        "---\n"
        "Beginning: first span card; Course: logged; Outcome: noted.\n",
        encoding="utf-8",
    )
    (daily / "2026-12-17.md").write_text(
        "---\n"
        f"id: {second}\n"
        "type: event\n"
        "entity: SpanTopic\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session sess-second#200-250]\n"
        "---\n"
        "Beginning: second span card; Course: logged; Outcome: noted.\n",
        encoding="utf-8",
    )
    return first, second


def test_key_word_match_stores_every_printed_source_span(tmp_path):
    """A multi-card keyword recall must keep every printed range for later session_search."""
    from recall import tools as recall_tools

    recall_tools._SESSION_SPANS.clear()
    first, second = _write_two_span_cards(tmp_path)
    text = handle_tool(
        "recall_memory", {"query": "SpanTopic"}, session_id="chat-a", staging=tmp_path
    )
    assert "channel=key_word_match" in text
    assert first in text and second in text
    assert "session_id=sess-first around_message_id=100 until_message_id=150" in text
    assert "session_id=sess-second around_message_id=200 until_message_id=250" in text
    assert "Beginning: first span card;" in text
    assert "Beginning: second span card;" in text
    spans = recall_tools._SESSION_SPANS["chat-a"]
    assert [row["source_session_id"] for row in spans] == ["sess-second", "sess-first"]
    targeted = recall_tools.pre_tool_call(
        "session_search",
        {"session_id": "sess-second", "around_message_id": 200},
        "chat-a",
    )
    assert targeted is None or targeted["args"].get("session_id", "sess-second") == "sess-second"
    if targeted is not None:
        assert targeted["args"].get("around_message_id", 200) == 200
    bare = recall_tools.pre_tool_call("session_search", {"query": "wording"}, "chat-a")
    assert bare is not None
    assert bare["args"]["session_id"] == "sess-second"
    assert bare["args"]["around_message_id"] == 200
    recall_tools.post_tool_call(
        "session_search",
        {"session_id": "sess-second", "around_message_id": 200},
        {"messages": [{"id": 200}, {"id": 210}]},
        "chat-a",
    )
    spans = recall_tools._SESSION_SPANS["chat-a"]
    by_source = {row["source_session_id"]: row for row in spans}
    assert by_source["sess-second"]["next"] == 210
    assert by_source["sess-first"]["next"] == 100
    miss = handle_tool(
        "recall_memory",
        {"query": "mem-2026-12-18-event-cccccccccccc"},
        session_id="chat-miss",
        staging=tmp_path,
    )
    assert "channel=miss" in miss
    assert "chat-miss" not in recall_tools._SESSION_SPANS


def test_embed_and_time_or_print_and_store_source_spans(tmp_path, monkeypatch):
    """Embed and time-window hits must print each card's pins and store every range."""
    from recall import tools as recall_tools

    recall_tools._SESSION_SPANS.clear()
    first, second = _write_two_span_cards(tmp_path)

    def _stub_encode(texts):
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.tools.score_guidance_pairs", lambda pairs: [1.0 for _ in pairs])
    embed = handle_tool(
        "recall_memory",
        {"query": "qzxnmprefersdeckstructure"},
        session_id="chat-embed",
        staging=tmp_path,
    )
    assert "channel=embed" in embed
    assert first in embed and second in embed
    assert "session_id=sess-first around_message_id=100 until_message_id=150" in embed
    assert "session_id=sess-second around_message_id=200 until_message_id=250" in embed
    assert "Beginning: first span card;" in embed
    assert "Beginning: second span card;" in embed
    assert len(recall_tools._SESSION_SPANS["chat-embed"]) == 2

    timed = handle_tool(
        "recall_memory",
        {
            "query": "SpanTopic",
            "time_from": "2026-12-16",
            "time_to": "2026-12-17",
        },
        session_id="chat-time",
        staging=tmp_path,
    )
    assert "channel=time_or" in timed
    assert "session_id=sess-first around_message_id=100 until_message_id=150" in timed
    assert "session_id=sess-second around_message_id=200 until_message_id=250" in timed
    assert "Beginning: first span card;" in timed
    assert "Beginning: second span card;" in timed
    assert len(recall_tools._SESSION_SPANS["chat-time"]) == 2


def _write_keyword_staging(root: Path, cards: list[dict]) -> Path:
    """Write one daily file per card so keyword recall can prove union, order, and cap."""
    daily = root / "daily"
    daily.mkdir(parents=True, exist_ok=True)
    (root / "weekly").mkdir(exist_ok=True)
    (root / "monthly").mkdir(exist_ok=True)
    for card in cards:
        extra = card.get("extra") or ""
        text = _block(
            mem_id=card["id"],
            type_=card.get("type", "fact"),
            entity=card.get("entity", "Topic"),
            body=card["body"],
            extra=extra,
        )
        if card.get("rejected"):
            text = text.replace("status: candidate\n", "status: rejected\n", 1)
        (daily / f"{card['day']}.md").write_text(text, encoding="utf-8")
    return root


def test_key_word_match_returns_uncapped_full_bodies(tmp_path):
    """Chat recall must return every live keyword hit with the full body, not a 12-stub page."""
    cards = []
    for i in range(13):
        cards.append(
            {
                "id": f"mem-2026-12-{i+1:02d}-fact-{i:012d}",
                "day": f"2026-12-{i+1:02d}",
                "entity": "UncappedTopic",
                "body": f"Factual: uncappedtoken body {i} with Beginning: full card {i}.",
            }
        )
    _write_keyword_staging(tmp_path, cards)
    text = recall_memory("uncappedtoken", staging=tmp_path)
    printed = _printed_card_ids(text)
    assert "channel=key_word_match" in text
    assert len(printed) == 13
    assert "one-line:" not in text
    assert "Beginning: full card 0." in text
    assert "Beginning: full card 12." in text


def test_key_word_match_hits_involves_and_participants_only(tmp_path):
    """Names that live only in involves or participants must still return the full card."""
    involves_id = "mem-2026-12-19-fact-111111111111"
    participant_id = "mem-2026-12-18-event-ffffffffffff"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-12-19.md").write_text(
        _block(
            mem_id=involves_id,
            type_="fact",
            entity="Seating chart",
            body="Factual: the chart was updated after lunch.",
            extra="involves:\n  - entity: NiaInvolvesOnly\n    role: student\n",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-18.md").write_text(
        _block(
            mem_id=participant_id,
            type_="event",
            entity="Classroom incident",
            body="Beginning: logged a seating dispute; Course: noted; Outcome: closed.",
            extra=(
                "participants:\n"
                "  - entity: User\n"
                "    role: requester\n"
                "  - entity: NiaParticipantOnly\n"
                "    role: student\n"
            ),
        ),
        encoding="utf-8",
    )
    involves = recall_memory("NiaInvolvesOnly", staging=tmp_path)
    participants = recall_memory("NiaParticipantOnly", staging=tmp_path)
    assert "channel=key_word_match" in involves
    assert involves_id in involves
    assert "Factual: the chart was updated after lunch." in involves
    assert "channel=key_word_match" in participants
    assert participant_id in participants
    assert "Beginning: logged a seating dispute; Course: noted; Outcome: closed." in participants


def test_key_word_match_orders_newer_day_then_strength(tmp_path):
    """Newer day prints first; same-day cards compare live strength, missing strength as 0."""
    older = "mem-2026-12-10-fact-aaaaaaaaaaaa"
    newer_weak = "mem-2026-12-16-fact-bbbbbbbbbbbb"
    newer_strong = "mem-2026-12-16-fact-cccccccccccc"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-12-10.md").write_text(
        _block(
            mem_id=older,
            type_="fact",
            entity="Picnic",
            body="Factual: older picnic blanket packed.",
            extra="recall_n: 9\nfirst_seen: '2026-12-10'\nimportance: 5\n",
        ),
        encoding="utf-8",
    )
    (daily / "2026-12-16.md").write_text(
        _block(
            mem_id=newer_weak,
            type_="fact",
            entity="Picnic",
            body="Factual: newer weak picnic basket packed.",
        )
        + "\n"
        + _block(
            mem_id=newer_strong,
            type_="fact",
            entity="Picnic",
            body="Factual: newer strong picnic hamper packed.",
            extra="recall_n: 8\nfirst_seen: '2026-12-16'\nlast_recall_at: '2026-12-16'\nimportance: 5\n",
        ),
        encoding="utf-8",
    )
    text = recall_memory("picnic", staging=tmp_path)
    printed = _printed_card_ids(text)
    assert printed[:3] == [newer_strong, newer_weak, older]


def test_recall_opens_every_exact_id_in_query(tmp_path):
    """A query of several mem- ids must open every found card in query order."""
    first = "mem-2026-12-11-fact-aaaaaaaaaaaa"
    second = "mem-2026-12-12-fact-bbbbbbbbbbbb"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-12-11.md").write_text(
        _block(mem_id=first, type_="fact", entity="Alpha", body="Factual: first opened card."),
        encoding="utf-8",
    )
    (daily / "2026-12-12.md").write_text(
        _block(mem_id=second, type_="fact", entity="Beta", body="Factual: second opened card."),
        encoding="utf-8",
    )
    single = recall_memory(first, staging=tmp_path)
    both = recall_memory(f"{first} {second}", staging=tmp_path)
    partial = recall_memory(f"{first} mem-2026-12-13-fact-cccccccccccc", staging=tmp_path)
    missing = recall_memory(
        "mem-2026-12-13-fact-cccccccccccc mem-2026-12-14-fact-dddddddddddd",
        staging=tmp_path,
    )
    dup = recall_memory(f"{first} {first}", staging=tmp_path)
    assert "channel=id" in single
    assert single.count("## Memory / block") == 1
    assert "Factual: first opened card." in single
    assert "channel=id" in both
    assert _printed_card_ids(both) == [first, second]
    assert "Factual: first opened card." in both
    assert "Factual: second opened card." in both
    assert first in partial
    assert "channel=miss" in partial or "miss" in partial
    assert "channel=miss" in missing
    assert dup.count(f"id: {first}") == 1


def test_time_or_prints_full_bodies(tmp_path):
    """A bounded recall must print the same full card bodies as keyword hits."""
    root = _clocked_time_staging(tmp_path)
    text = recall_memory(
        "Memory Digest",
        time_from="2026-08-10",
        time_to="2026-08-10",
        staging=root,
    )
    assert "channel=time_or" in text
    assert "Memory Digest plugin shipped in June." in text
    assert "id: " in text
    assert "one-line:" not in text


def test_embed_prints_decision_full_body(tmp_path, monkeypatch):
    """Chat embed must not print a decision; D/P stay on monthly guidance."""
    decision_id = "mem-2026-08-17-decision-A4E9C8CBE86B"
    fact_id = "mem-2026-08-17-fact-4E29203F0247"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-08-17.md").write_text(
        _block(
            mem_id=decision_id,
            type_="decision",
            entity="User",
            body="Decision: user prefers concise review summaries.",
            extra="kind: Decision\nsubject: user\nruling: prefers concise summaries\n",
        )
        + "\n"
        + _block(
            mem_id=fact_id,
            type_="fact",
            entity="Project",
            body="Factual: concise review summaries stay on the fact card.",
        ),
        encoding="utf-8",
    )

    def _stub_encode(texts):
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: True)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr(
        "recall.tools.score_guidance_pairs",
        lambda pairs: [1.0 for _ in pairs],
    )
    text = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path)
    opened = recall_memory(decision_id, staging=tmp_path)
    assert decision_id not in text
    assert "Decision: user prefers concise review summaries." not in text
    assert fact_id in text
    assert "channel=embed" in text
    assert "one-line:" not in text
    assert "channel=id" in opened
    assert decision_id in opened


def test_handle_tool_mixed_cjk_english_prints_each_card_once(tmp_path):
    """A bilingual query must not reprint the same full card once per script chunk.

    Chat recall now dumps the whole body, so joining every _script_queries hit
    would triple a WeChat page that already found the card on the glued string.
    """
    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    mem_id = "mem-2026-12-16-event-aaaaaaaaaaaa"
    (daily / "2026-12-16.md").write_text(
        "---\n"
        f"id: {mem_id}\n"
        "type: event\n"
        "entity: 爱德华 Edward\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session sess-mix#10-20]\n"
        "---\n"
        "Beginning: met Edward; Course: talked; Outcome: noted.\n",
        encoding="utf-8",
    )
    text = handle_tool(
        "recall_memory",
        {"query": "爱德华 Edward"},
        session_id="chat-mix",
        staging=tmp_path,
    )
    assert text.count(f"id: {mem_id}") == 1
    assert "Beginning: met Edward;" in text
    assert "## Memory / expand" not in text


def test_script_split_miss_then_hit_still_stores_source_span(tmp_path, monkeypatch):
    """A miss on the glued query must not drop pins printed by a later script chunk.

    session_search copies stored ranges; skipping the store because the first
    header is channel=miss would leave the hit card's transcript unreachable.
    """
    from recall import tools as recall_tools

    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    mem_id = "mem-2026-12-16-fact-bbbbbbbbbbbb"
    (daily / "2026-12-16.md").write_text(
        "---\n"
        f"id: {mem_id}\n"
        "type: fact\n"
        "entity: 还餐具\n"
        "confidence: high\n"
        "status: candidate\n"
        "sources: [session sess-zh#10-12]\n"
        "---\n"
        "还餐具 to the canteen.\n",
        encoding="utf-8",
    )
    real = recall_tools.recall_memory

    def _miss_glued(query, *args, **kwargs):
        if str(query) == "还餐具abc":
            return "## Memory / recall  channel=miss  q=还餐具abc\n"
        return real(query, *args, **kwargs)

    monkeypatch.setattr(recall_tools, "recall_memory", _miss_glued)
    recall_tools._SESSION_SPANS.clear()
    text = handle_tool(
        "recall_memory",
        {"query": "还餐具abc"},
        session_id="chat-mix2",
        staging=tmp_path,
    )
    assert mem_id in text
    assert "session_id=sess-zh around_message_id=10 until_message_id=12" in text
    spans = recall_tools._SESSION_SPANS["chat-mix2"]
    assert spans == [
        {
            "source_session_id": "sess-zh",
            "start": 10,
            "end": 12,
            "next": 10,
        }
    ]


def test_overlapping_recalls_increment_recall_n_twice(tmp_path, monkeypatch):
    """Two chat recalls that parse before either stamp must persist recall_n=2.

    FIFO stops torn writes; a stamp that increments the recall-time BlockIndex
    snapshot would write 1 twice and lose a hit.
    """
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    write_fake_staging(tmp_path)
    from recall import tools as recall_tools
    from recall.strength import drain_stamp_queue, enqueue_stamp_job

    held: list = []

    def _hold(job, *args, **kwargs):
        del args, kwargs
        held.append(job)

    monkeypatch.setattr(recall_tools, "enqueue_stamp_job", _hold)
    handle_tool("recall_memory", {"query": SEED}, staging=tmp_path)
    handle_tool("recall_memory", {"query": SEED}, staging=tmp_path)
    assert len(held) == 4
    for job in held:
        enqueue_stamp_job(job)
    drain_stamp_queue()
    parsed = BlockIndex(tmp_path).get(SEED).parsed
    assert float(parsed["recall_n"]) == 1.5


def test_chat_keyword_returns_fact_and_event_only(tmp_path):
    """A shared token on a decision must not dump that card into chat keyword recall."""
    fact_id = "mem-2026-12-20-fact-aaaaaaaaaaaa"
    decision_id = "mem-2026-12-20-decision-bbbbbbbbbbbb"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-12-20.md").write_text(
        _block(
            mem_id=fact_id,
            type_="fact",
            entity="FactEventOnly",
            body="Factual: facteventonlytoken lives on the fact.",
        )
        + "\n"
        + _block(
            mem_id=decision_id,
            type_="decision",
            entity="FactEventOnly",
            body="Decision: facteventonlytoken lives on the decision.",
            extra="kind: Decision\nsubject: user\nruling: keep decisions off chat recall\n",
        ),
        encoding="utf-8",
    )
    text = recall_memory("facteventonlytoken", staging=tmp_path)
    assert "channel=key_word_match" in text
    assert fact_id in text
    assert decision_id not in text
    opened = recall_memory(decision_id, staging=tmp_path)
    assert "channel=id" in opened
    assert decision_id in opened


def test_chat_stage3_any_token_is_not_keyword(tmp_path, monkeypatch):
    """One kept token must not win chat keyword; embed or miss is the fallback."""
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    mem_id = "mem-2026-12-21-fact-cccccccccccc"
    (daily / "2026-12-21.md").write_text(
        _block(
            mem_id=mem_id,
            type_="fact",
            entity="Outing",
            body="Factual: picnic blanket packed.",
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    text = recall_memory("picnic umbrella", staging=tmp_path)
    assert "channel=key_word_match" not in text
    guided = recall_memory("picnic umbrella", staging=tmp_path, mode="guidance")
    assert mem_id not in guided or "channel=key_word_match" not in guided


def test_channel_embed_skips_keyword_ladder(tmp_path, monkeypatch):
    """channel=embed must ignore a Stage 1 substring hit and go straight to embedding."""
    mem_id = "mem-2026-12-22-fact-dddddddddddd"
    daily = tmp_path / "daily"
    daily.mkdir()
    (tmp_path / "weekly").mkdir()
    (tmp_path / "monthly").mkdir()
    (daily / "2026-12-22.md").write_text(
        _block(
            mem_id=mem_id,
            type_="fact",
            entity="EmbedSkip",
            body="Factual: embedskiptoken is a substring hit.",
        ),
        encoding="utf-8",
    )

    def _stub_encode(texts):
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.embed._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.tools.score_guidance_pairs", lambda pairs: [1.0 for _ in pairs])
    keyword = recall_memory("embedskiptoken", staging=tmp_path)
    embed = recall_memory("embedskiptoken", staging=tmp_path, channel="embed")
    assert "channel=key_word_match" in keyword
    assert "channel=embed" in embed
    assert mem_id in embed


def test_embed_overflow_hint_and_k_raise(tmp_path, monkeypatch):
    """A capped embed page must tell the agent the answer used k memories."""
    ids = _write_embed_pool(tmp_path, 24)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr(
        "recall.tools.score_guidance_pairs",
        lambda pairs: [float(len(pairs) - i) for i in range(len(pairs))],
    )
    page = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path)
    printed = _printed_card_ids(page)
    assert "channel=embed" in page
    assert len(printed) == 20
    assert "20" in page
    assert "larger" in page.casefold() or "more" in page.casefold()
    raised = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path, k=24)
    assert len(_printed_card_ids(raised)) == 24
    assert ids[23] in raised
    tool = handle_tool(
        "recall_memory",
        {"query": "qzxnmprefersdeckstructure", "channel": "embed", "k": 20},
        staging=tmp_path,
    )
    assert "channel=embed" in tool
    assert len(_printed_card_ids(tool)) == 20


def test_chat_embed_runs_when_gate_closed(tmp_path, monkeypatch):
    """Chat embed fallback must run after a keyword miss even if the 20% gate is closed."""
    ids = _write_embed_pool(tmp_path, 3)
    monkeypatch.setattr("recall.tools.embed_enabled", lambda *_a, **_k: False)
    monkeypatch.setattr("recall.embed._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._encode_texts", _stub_pool_encode)
    monkeypatch.setattr("recall.tools._scale_embed_locate", lambda *_a, **_k: None)
    monkeypatch.setattr("recall.embed_cache.search_cache", lambda *_a, **_k: [])
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    monkeypatch.setattr("recall.tools.score_guidance_pairs", lambda pairs: [1.0 for _ in pairs])
    text = recall_memory("qzxnmprefersdeckstructure", staging=tmp_path)
    assert "channel=embed" in text
    assert ids[0] in text


def test_recall_schema_exposes_channel_and_embed_k():
    """The tool schema must teach channel=embed, default k=20, and the overflow hint."""
    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "recall_memory")
    props = schema["parameters"]["properties"]
    assert "channel" in props
    assert props["k"]["default"] == 20
    k_desc = props["k"]["description"]
    channel_desc = props["channel"]["description"]
    assert "Default 20" in k_desc
    assert "based on 20 memories" in k_desc
    assert "Pass embed" in channel_desc or "channel=embed" in channel_desc
    assert "20" in channel_desc
    assert "session_search" in schema["description"]


def test_load_cache_memo_invalidates_on_save(tmp_path, monkeypatch):
    """A second in-process load must reuse the parsed cache; save_cache forces a reload."""
    from recall import embed_cache

    cache_dir = tmp_path / "embeddings"
    cache_dir.mkdir()
    monkeypatch.setattr(embed_cache, "_cache_root", lambda: cache_dir)
    first = {"mem-a": {"embedding": [1.0, 0.0], "hash": "aaa"}}
    embed_cache.save_cache(first)
    reads = {"n": 0}
    original = Path.read_text

    def _counted(self, *args, **kwargs):
        if self.name == "embed-cache.json":
            reads["n"] += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _counted)
    loaded = embed_cache.load_cache()
    assert loaded["mem-a"]["hash"] == "aaa"
    assert reads["n"] == 1
    again = embed_cache.load_cache()
    assert again["mem-a"]["hash"] == "aaa"
    assert reads["n"] == 1
    embed_cache.save_cache({"mem-a": {"embedding": [0.0, 1.0], "hash": "bbb"}})
    reloaded = embed_cache.load_cache()
    assert reloaded["mem-a"]["hash"] == "bbb"
    assert reads["n"] == 2
    hits = embed_cache.search_cache([0.0, 1.0], k=1)
    assert hits and hits[0][0] == "mem-a"


def _checkpoint_id(text: str) -> str:
    """Read the episode checkpoint the next recall_memory assessment must echo."""
    match = re.search(r"(?m)^checkpoint_id:\s*(\S+)", text or "")
    assert match, text
    return match.group(1)


def _write_overlap_staging(root: Path) -> dict[str, str]:
    """Four fact cards so round 1 can return AB and round 2 ABCD."""
    daily = root / "daily"
    daily.mkdir(parents=True)
    (root / "weekly").mkdir()
    (root / "monthly").mkdir()
    ids = {
        "A": "mem-2026-09-01-fact-aaaaaaaaaaaa",
        "B": "mem-2026-09-02-fact-bbbbbbbbbbbb",
        "C": "mem-2026-09-03-fact-cccccccccccc",
        "D": "mem-2026-09-04-fact-dddddddddddd",
    }
    bodies = {
        "A": "Factual: alphacard uniquebodyA.",
        "B": "Factual: betacard uniquebodyB.",
        "C": "Factual: gammacard uniquebodyC.",
        "D": "Factual: deltacard uniquebodyD.",
    }
    tokens = {
        "A": "pairabtoken allfourtoken",
        "B": "pairabtoken allfourtoken",
        "C": "paircdtoken allfourtoken",
        "D": "paircdtoken allfourtoken",
    }
    entities = {"A": "AlphaCard", "B": "BetaCard", "C": "GammaCard", "D": "DeltaCard"}
    days = {"A": "2026-09-01", "B": "2026-09-02", "C": "2026-09-03", "D": "2026-09-04"}
    for key, mem_id in ids.items():
        (daily / f"{days[key]}.md").write_text(
            _block(
                mem_id=mem_id,
                type_="fact",
                entity=entities[key],
                body=f"{bodies[key]} {tokens[key]}",
            ),
            encoding="utf-8",
        )
    return ids


def test_recall_schema_exposes_optional_checkpoint_fields():
    """Checkpoint fields stay optional so the first recall_memory call remains query-only."""
    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "recall_memory")
    props = schema["parameters"]["properties"]
    assert schema["parameters"]["required"] == ["query"]
    for field in (
        "checkpoint_id",
        "decision",
        "reason",
        "evidence_ids",
        "missing",
        "strategy",
        "next_query",
    ):
        assert field in props
        assert field not in schema["parameters"]["required"]


def test_initial_recall_emits_checkpoint_and_full_bodies(staging):
    """The first lookup still returns full cards and now names the episode checkpoint."""
    text = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-a",
        staging=staging,
    )
    assert SEED in text
    assert "Beginning: semicolon digest bug returned" in text
    assert _checkpoint_id(text)
    assert "novel_ids:" in text or "evidence_ids:" in text


def test_checkpoint_continue_appends_only_novel_card_bodies(tmp_path):
    """AB then ABCD must not reprint A and B; C and D arrive as full bodies."""
    ids = _write_overlap_staging(tmp_path)
    first = handle_tool(
        "recall_memory",
        {"query": "pairabtoken"},
        session_id="ckpt-ab",
        staging=tmp_path,
    )
    assert ids["A"] in first and ids["B"] in first
    assert ids["C"] not in first and ids["D"] not in first
    assert "uniquebodyA" in first and "uniquebodyB" in first
    ckpt = _checkpoint_id(first)
    second = handle_tool(
        "recall_memory",
        {
            "query": "pairabtoken",
            "checkpoint_id": ckpt,
            "decision": "continue",
            "reason": "Need the remaining overlap cards.",
            "evidence_ids": [ids["A"], ids["B"]],
            "missing": "C and D",
            "strategy": "refined_keyword",
            "next_query": "allfourtoken",
        },
        session_id="ckpt-ab",
        staging=tmp_path,
    )
    assert "uniquebodyC" in second and "uniquebodyD" in second
    assert "uniquebodyA" not in second
    assert "uniquebodyB" not in second
    assert ids["A"] in second and ids["B"] in second
    assert ids["C"] in second and ids["D"] in second


def test_repeated_checkpoint_result_stops_the_loop(tmp_path):
    """A follow-up that returns the same cards must stop instead of looping."""
    ids = _write_overlap_staging(tmp_path)
    first = handle_tool(
        "recall_memory",
        {"query": "pairabtoken"},
        session_id="ckpt-repeat",
        staging=tmp_path,
    )
    ckpt = _checkpoint_id(first)
    second = handle_tool(
        "recall_memory",
        {
            "query": "pairabtoken",
            "checkpoint_id": ckpt,
            "decision": "continue",
            "reason": "Trying the same keyword again.",
            "evidence_ids": [ids["A"], ids["B"]],
            "missing": "nothing new",
            "strategy": "refined_keyword",
            "next_query": "pairabtoken",
        },
        session_id="ckpt-repeat",
        staging=tmp_path,
    )
    lowered = second.lower()
    assert "stop" in lowered or "exhausted" in lowered or "same cards" in lowered
    assert "uniquebodyA" not in second


def test_satisfied_checkpoint_does_not_retrieve_or_stamp(staging, monkeypatch):
    """A satisfied assessment is not a new recall and must not bump strength."""
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    first = handle_tool(
        "recall_memory",
        {"query": SEED},
        session_id="ckpt-sat",
        staging=staging,
    )
    _drain_stamps()
    before = float(BlockIndex(staging).get(SEED).parsed.get("recall_n") or 0)
    ckpt = _checkpoint_id(first)
    done = handle_tool(
        "recall_memory",
        {
            "query": SEED,
            "checkpoint_id": ckpt,
            "decision": "satisfied",
            "reason": "The opened card already answers the question.",
            "evidence_ids": [SEED],
        },
        session_id="ckpt-sat",
        staging=staging,
    )
    _drain_stamps()
    after = float(BlockIndex(staging).get(SEED).parsed.get("recall_n") or 0)
    assert after == before
    assert "satisfied" in done.lower()
    assert "Beginning: semicolon digest bug returned" not in done


def test_original_source_and_exhausted_exit_without_followup(staging):
    """Terminal original_source and exhausted decisions leave memory search."""
    first = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-exit",
        staging=staging,
    )
    ckpt = _checkpoint_id(first)
    source = handle_tool(
        "recall_memory",
        {
            "query": "semicolon",
            "checkpoint_id": ckpt,
            "decision": "original_source",
            "reason": "The missing wording is in the anecdote file.",
            "evidence_ids": [SEED],
            "missing": "verbatim chat line",
            "strategy": "original_source",
        },
        session_id="ckpt-exit",
        staging=staging,
    )
    assert "original_source" in source
    first_b = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-exh",
        staging=staging,
    )
    exhausted = handle_tool(
        "recall_memory",
        {
            "query": "semicolon",
            "checkpoint_id": _checkpoint_id(first_b),
            "decision": "exhausted",
            "reason": "No remaining retrieval strategy.",
            "evidence_ids": [SEED],
        },
        session_id="ckpt-exh",
        staging=staging,
    )
    assert "exhausted" in exhausted.lower()


def test_stale_checkpoint_and_unknown_evidence_are_rejected(staging):
    """A foreign checkpoint or invented card id must not route another lookup."""
    first = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-stale",
        staging=staging,
    )
    stale = handle_tool(
        "recall_memory",
        {
            "query": "semicolon",
            "checkpoint_id": "ckpt-does-not-exist",
            "decision": "continue",
            "reason": "stale",
            "evidence_ids": [SEED],
            "strategy": "embed",
            "next_query": "semicolon digest",
        },
        session_id="ckpt-stale",
        staging=staging,
    )
    assert "stale" in stale.lower() or "unknown checkpoint" in stale.lower()
    bad = handle_tool(
        "recall_memory",
        {
            "query": "semicolon",
            "checkpoint_id": _checkpoint_id(first),
            "decision": "continue",
            "reason": "cites a card that was never returned",
            "evidence_ids": ["mem-2026-01-01-fact-ffffffffffff"],
            "strategy": "embed",
            "next_query": "semicolon digest",
        },
        session_id="ckpt-stale",
        staging=staging,
    )
    assert "evidence" in bad.lower()


def test_weekly_and_monthly_keyword_search_substitutes_recall_memory(monkeypatch):
    """Weekly and monthly staging folders are managed stores, same as daily."""
    from recall import tools as recall_tools

    calls = []
    recalled = []

    def fake_handle(self, tool_name, args, **kwargs):
        recalled.append((tool_name, dict(args)))
        return "## Memory / locate  channel=lexical\nok"

    _patch_recall_handle(monkeypatch, fake_handle)
    weekly = recall_tools.substitute_daily_search_with_recall(
        tool_name="search_files",
        args={
            "pattern": "还餐具",
            "path": "/root/.hermes/memories/staging/weekly",
            "target": "content",
        },
        session_id="chat-w",
        next_call=_daily_search_next_call(calls),
    )
    monthly = recall_tools.substitute_daily_search_with_recall(
        tool_name="terminal",
        args={"command": 'rg "无故缺席" /root/.hermes/memories/staging/monthly'},
        session_id="chat-m",
        next_call=_daily_search_next_call(calls),
    )
    assert calls == []
    assert recalled == [
        ("recall_memory", {"query": "还餐具"}),
        ("recall_memory", {"query": "无故缺席"}),
    ]
    assert "GREP_RAN" not in weekly
    assert "GREP_RAN" not in monthly
    ordinary = recall_tools.substitute_daily_search_with_recall(
        tool_name="search_files",
        args={"pattern": "TODO", "path": "/root/Me"},
        next_call=_daily_search_next_call(calls),
    )
    assert ordinary == "GREP_RAN"


def _request_tool_names(tools: list) -> list[str]:
    """Read OpenAI function.name and Anthropic name rows from one tools list."""
    names: list[str] = []
    for row in tools or []:
        if not isinstance(row, dict):
            continue
        fn = row.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            names.append(str(fn["name"]))
        elif row.get("name"):
            names.append(str(row["name"]))
    return names


def test_checkpoint_block_sits_under_recall_header(staging):
    """Spillover keeps a ~1500-char preview, so checkpoint fields must sit under the header."""
    text = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-header",
        staging=staging,
    )
    ckpt_at = text.find("checkpoint_id:")
    body_at = text.find("## Memory / block ")
    assert ckpt_at != -1, text
    assert body_at != -1, text
    assert ckpt_at < body_at, text
    preview = text[:1500]
    assert "checkpoint_id:" in preview
    assert "evidence_ids:" in preview
    assert "novel_ids:" in preview


def test_awaiting_checkpoint_request_keeps_only_recall_and_read_file(staging):
    """While a checkpoint is open, MiniMax-CN must not see terminal or grep.

    OpenAI chat completions take the string ``required``. Anthropic Messages
    (MiniMax-CN) rejects that string with HTTP 400, so the same middleware
    must emit ``{"type": "any"}`` on that wire.
    """
    from recall.tools import force_recall_checkpoint_request

    handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-tools",
        staging=staging,
    )
    openai_tools = [
        {"type": "function", "function": {"name": "recall_memory"}},
        {"type": "function", "function": {"name": "read_file"}},
        {"type": "function", "function": {"name": "terminal"}},
        {"type": "function", "function": {"name": "search_files"}},
    ]
    rewritten = force_recall_checkpoint_request(
        session_id="ckpt-tools",
        request={"tools": openai_tools, "messages": []},
    )
    assert rewritten is not None
    request = rewritten["request"]
    assert _request_tool_names(request["tools"]) == ["recall_memory", "read_file"]
    assert request["tool_choice"] == "required"

    anthropic_tools = [
        {"name": "recall_memory", "description": "recall"},
        {"name": "read_file", "description": "read"},
        {"name": "terminal", "description": "shell"},
        {"name": "search_files", "description": "grep"},
    ]
    rewritten_anth = force_recall_checkpoint_request(
        session_id="ckpt-tools",
        api_mode="anthropic_messages",
        request={"tools": anthropic_tools, "messages": []},
    )
    assert rewritten_anth is not None
    anth_request = rewritten_anth["request"]
    assert _request_tool_names(anth_request["tools"]) == ["recall_memory", "read_file"]
    assert anth_request["tool_choice"] == {"type": "any"}


def test_closed_checkpoint_request_does_not_shrink_tools(staging):
    """A satisfied close must restore the original tool menu on the next request."""
    from recall.tools import force_recall_checkpoint_request

    first = handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-closed",
        staging=staging,
    )
    handle_tool(
        "recall_memory",
        {
            "query": "semicolon",
            "checkpoint_id": _checkpoint_id(first),
            "decision": "satisfied",
            "reason": "The opened card already answers the question.",
            "evidence_ids": [SEED],
        },
        session_id="ckpt-closed",
        staging=staging,
    )
    tools = [
        {"type": "function", "function": {"name": "recall_memory"}},
        {"type": "function", "function": {"name": "read_file"}},
        {"type": "function", "function": {"name": "terminal"}},
    ]
    assert (
        force_recall_checkpoint_request(
            session_id="ckpt-closed",
            request={"tools": tools, "messages": []},
        )
        is None
    )


def test_worker_llm_skips_checkpoint_tool_shrink(staging):
    """Digest and weekly workers must keep their own tool menus during a chat checkpoint."""
    from recall.tools import force_recall_checkpoint_request
    from worker_llm import worker_llm_scope

    handle_tool(
        "recall_memory",
        {"query": "semicolon"},
        session_id="ckpt-worker",
        staging=staging,
    )
    tools = [
        {"type": "function", "function": {"name": "recall_memory"}},
        {"type": "function", "function": {"name": "terminal"}},
    ]
    with worker_llm_scope():
        assert (
            force_recall_checkpoint_request(
                session_id="ckpt-worker",
                request={"tools": tools, "messages": []},
            )
            is None
        )

