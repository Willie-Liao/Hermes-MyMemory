"""Prefetch has no LiteLLM failover budget; reshape is local and free."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def test_reshape_does_not_consume_prefetch_budget():
    """Removing the proxy means worker URL pick is not a second HTTP timeout."""
    spec = importlib.util.spec_from_file_location(
        "prefetch_timeout_no_gw",
        Path(__file__).with_name("prefetch_timeout.py"),
    )
    assert spec is not None and spec.loader is not None
    pt = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pt)
    assert pt.DEFAULT_PREFETCH_TIMEOUT_S >= 20.0


def test_prefetch_stamps_each_guidance_id_once_per_session(tmp_path, monkeypatch):
    """Prefetch must not retrieve guidance; the explicit tool queues one stamp per session."""
    import sys
    import types
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    agent = types.ModuleType("agent")
    memory_provider = types.ModuleType("agent.memory_provider")

    class MemoryProvider:
        pass

    memory_provider.MemoryProvider = MemoryProvider
    sys.modules.setdefault("agent", agent)
    sys.modules.setdefault("agent.memory_provider", memory_provider)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    mem_id = "mem-2026-08-09-fact-000000000099"
    daily = tmp_path / "memories" / "staging" / "daily"
    daily.mkdir(parents=True)
    daily.joinpath("2026-08-09.md").write_text(
        "---\n"
        f"id: {mem_id}\n"
        "type: fact\n"
        "entity: Guide\n"
        "status: candidate\n"
        "---\n"
        "body\n",
        encoding="utf-8",
    )
    import json

    import MyMemory.provider as provider

    monkeypatch.setattr(provider.digest, "on_pre_llm_call", lambda **_k: None)
    monkeypatch.setattr(provider.weekly, "on_pre_llm_call", lambda **_k: None)
    monkeypatch.setattr(provider.digest, "on_agent_end", lambda *_a, **_k: None)
    called: list[str] = []
    monkeypatch.setattr(
        "recall.tools.recall_memory",
        lambda *_a, **_k: called.append("recall") or "",
    )
    guided = json.dumps({
        "cards": [{"id": mem_id, "kind": "decision", "text": "send the weekly file"}],
        "uncertainty": "ask the user whether to use it",
    })
    monkeypatch.setattr("recall.tools.monthly_guidance", lambda *_a, **_k: guided)
    host = provider.MyMemoryProvider()
    assert mem_id not in host.prefetch("send the file", session_id="sess-1")
    assert called == []
    ledger = tmp_path / "metrics" / "llm-usage.jsonl"
    row = json.loads(ledger.read_text().splitlines()[-1])
    trace = row["retrieval"]
    assert trace["session_id"] == "sess-1" and trace["trace_id"]
    assert trace["mode"] == "prefetch"
    assert set(trace["stages_ms"]) >= {"digest", "weekly"}
    assert "send the file" not in json.dumps(row)
    text = daily.joinpath("2026-08-09.md").read_text(encoding="utf-8")
    assert "recall_n" not in text
    from recall.strength import drain_stamp_queue

    host.sync_turn("send the file", "done", session_id="sess-1")
    drain_stamp_queue()
    host.handle_tool_call(
        "mymemory_monthly_guidance",
        {"query": "send the file"},
        session_id="sess-1",
    )
    host.sync_turn("send the file", "done", session_id="sess-1")
    drain_stamp_queue()
    text = daily.joinpath("2026-08-09.md").read_text(encoding="utf-8")
    assert "recall_n: 1" in text
    stamp_rows = [
        json.loads(line)
        for line in ledger.read_text().splitlines()
        if line.strip() and json.loads(line).get("purpose") == "stamp_queue"
    ]
    guidance_finish = [
        row for row in stamp_rows
        if row["retrieval"]["event"] == "finish" and row["retrieval"]["kind"] == "guidance_stamp"
    ]
    assert guidance_finish
    assert mem_id in guidance_finish[0]["retrieval"]["card_ids"]
    assert guidance_finish[0]["retrieval"]["session_id"] == "sess-1"
    host.sync_turn("send the file", "done", session_id="sess-1")
    drain_stamp_queue()
    text = daily.joinpath("2026-08-09.md").read_text(encoding="utf-8")
    assert "recall_n: 1" in text
    host.handle_tool_call(
        "mymemory_monthly_guidance",
        {"query": "send the file"},
        session_id="sess-2",
    )
    host.sync_turn("send the file", "again", session_id="sess-2")
    drain_stamp_queue()
    text = daily.joinpath("2026-08-09.md").read_text(encoding="utf-8")
    # Same-day second session is a direct hit, so cooldown credits 0.5 rather than another 1.0.
    assert "recall_n: 1.5" in text
    assert "direct_recall_day_n: 2" in text

    def boom(*_a, **_k):
        raise ValueError("sensitive message")

    monkeypatch.setattr("recall.tools.monthly_guidance", boom)
    failed = host.handle_tool_call(
        "mymemory_monthly_guidance",
        {"query": "private question"},
        session_id="sess-3",
    )
    assert "sensitive message" not in failed
    assert json.loads(failed)["reranker_status"] == "unavailable"
    assert json.loads(failed)["cards"] == []
    host.prefetch("private question", session_id="sess-3")
    last = ledger.read_text().splitlines()[-1]
    assert "private question" not in last and "sensitive message" not in last
    monkeypatch.setattr("MyMemory.worker_llm.record_worker_usage", lambda *_a, **_k: (_ for _ in ()).throw(OSError()))
    assert mem_id not in host.prefetch("send the file", session_id="sess-4")


def _provider(monkeypatch, tmp_path):
    import sys
    import types
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    agent = types.ModuleType("agent")
    memory_provider = types.ModuleType("agent.memory_provider")

    class MemoryProvider:
        pass

    memory_provider.MemoryProvider = MemoryProvider
    sys.modules.setdefault("agent", agent)
    sys.modules.setdefault("agent.memory_provider", memory_provider)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    import MyMemory.provider as provider

    monkeypatch.setattr(provider.digest, "on_pre_llm_call", lambda **_k: None)
    monkeypatch.setattr(provider.weekly, "on_pre_llm_call", lambda **_k: None)
    monkeypatch.setattr(provider.digest, "on_agent_end", lambda *_a, **_k: None)
    return provider


def test_prefetch_passes_history_newest_first_and_seeds_once(tmp_path, monkeypatch):
    """A short line seeds earlier user rows once, and prefetch does not call guidance."""
    provider = _provider(monkeypatch, tmp_path)
    seen: list = []

    def fake(*_a, **_k):
        seen.append("recall")
        return ""

    monkeypatch.setattr("recall.tools.recall_memory", fake)
    fetches = {"n": 0}

    def fetch(sid, after_id=0):
        fetches["n"] += 1
        return [
            {"id": 1, "role": "user", "content": "older weekly report", "timestamp": 100},
            {"id": 2, "role": "user", "content": "哈哈", "timestamp": 150},
            {"id": 3, "role": "user", "content": "newer wechat note", "timestamp": 200},
        ]

    monkeypatch.setattr(provider.digest, "_fetch_messages", fetch)
    host = provider.MyMemoryProvider()
    host.prefetch("发给我", session_id="sess")
    assert fetches["n"] == 1
    assert seen == []
    history = host._history_for("sess", "再发")
    assert history[0][1] == "发给我"
    assert (200.0, "newer wechat note") in history
    assert (100.0, "older weekly report") in history
    host.prefetch("再发", session_id="sess")
    assert fetches["n"] == 1
    assert host._history_for("sess", "next")[0][1] == "再发"
    host.prefetch("哈哈", session_id="sess")
    assert all(line != "哈哈" for _ts, line in host._user_turns["sess"])


def test_prefetch_seeds_only_a_short_line(tmp_path, monkeypatch):
    """A long line must not read state.db, because it does not need earlier lines."""
    provider = _provider(monkeypatch, tmp_path)
    monkeypatch.setattr("recall.tools.recall_memory", lambda *_a, **_k: "")
    fetches = {"n": 0}
    monkeypatch.setattr(
        provider.digest,
        "_fetch_messages",
        lambda *_a, **_k: fetches.__setitem__("n", fetches["n"] + 1) or [],
    )
    host = provider.MyMemoryProvider()
    host.prefetch("this line is already long enough to carry its own situation", session_id="sess")
    assert fetches["n"] == 0


def test_session_switch_moves_or_drops_the_turn_buffer(tmp_path, monkeypatch):
    """Rewind drops piled lines; a compression switch keeps them on the child session."""
    from collections import deque

    provider = _provider(monkeypatch, tmp_path)
    host = provider.MyMemoryProvider()
    host._user_turns["parent"] = deque([(1.0, "keep me")], maxlen=5)
    host.on_session_switch("child", parent_session_id="parent")
    assert "parent" not in host._user_turns
    assert list(host._user_turns["child"]) == [(1.0, "keep me")]
    host.on_session_switch("child", rewound=True)
    assert "child" not in host._user_turns
