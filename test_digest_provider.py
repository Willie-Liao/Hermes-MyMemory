"""MyMemory provider discovery, prefetch compose, and lifecycle."""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

import pytest

_HERE = Path(__file__).resolve().parent
_PLUGINS = _HERE.parent
_HERMES_HOME = _PLUGINS.parent
_AGENT = _HERMES_HOME / "hermes-agent"
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_PLUGINS) not in sys.path:
    sys.path.insert(0, str(_PLUGINS))
if str(_AGENT) not in sys.path:
    sys.path.insert(0, str(_AGENT))

from MyMemory.digest.slash import handle_digest
from MyMemory.monthly.monthly_actions import handle_monthly
from MyMemory.provider import MyMemoryProvider, _slash_off_loop, reset_bootstrap_for_tests
from MyMemory.weekly.slash import handle_weekly
from MyMemory.digest import digest


@pytest.fixture(autouse=True)
def _stub_wrapped_recall_assessor(monkeypatch):
    """Provider recall_memory now assesses inside the call; unit tests must not hit a live worker."""
    import worker_llm

    real = worker_llm.run_worker_llm_oneshot

    def _satisfied(prompt, **options):
        if str(options.get("purpose") or "") != "recall_checkpoint":
            return real(prompt, **options)
        del prompt
        return {
            "failed": False,
            "tool_args": {
                "decision": "satisfied",
                "reason": "The retrieved cards already answer the query.",
                "evidence_ids": [],
                "missing": "",
                "strategy": "",
            },
        }

    monkeypatch.setattr("worker_llm.run_worker_llm_oneshot", _satisfied)


def _allow_mymemory_discovery(monkeypatch) -> None:
    """Local hermes-home may list MyMemory under plugins.disabled; discovery tests need it on."""
    from hermes_cli import plugins as plugins_mod
    from hermes_cli import plugins_discovery
    import plugins.memory as memory_plugins

    real_disabled = plugins_discovery._get_disabled_plugins
    filtered = lambda: {name for name in real_disabled() if name != "MyMemory"}
    real_explicit = memory_plugins._explicitly_disabled

    monkeypatch.setattr(plugins_discovery, "_get_disabled_plugins", filtered)
    monkeypatch.setattr(plugins_mod, "_get_disabled_plugins", filtered)
    monkeypatch.setattr(
        memory_plugins,
        "_explicitly_disabled",
        lambda name, provider_dir: (
            False if name == "MyMemory" else real_explicit(name, provider_dir)
        ),
    )


def _block(*, block_id: str, body: str) -> str:
    return "\n".join(
        [
            "---",
            f"id: {block_id}",
            "type: fact",
            "entity: Casey",
            "confidence: high",
            "status: candidate",
            "sources: [session s1]",
            "---",
            body,
        ]
    )


def test_init_py_registers_slash_without_hooks():
    text = (_HERE / "__init__.py").read_text(encoding="utf-8")
    assert "register_command" in text
    assert 'ctx.register_hook("pre_tool_call", pre_tool_call)' in text
    assert 'ctx.register_hook("post_tool_call", post_tool_call)' in text
    assert text.count("ctx.register_hook(") == 2
    assert 'if hasattr(ctx, "register_hook"):' in text
    assert 'if hasattr(ctx, "register_middleware"):' in text
    assert 'ctx.register_middleware("tool_execution", substitute_daily_search_with_recall)' in text
    assert 'ctx.register_middleware("llm_request"' not in text
    assert "hasattr" in text
    assert "register_memory_provider" in text
    assert "substitute_daily_search_with_recall" in text
    assert "take_search_hook_registration" in text


@pytest.mark.skipif(
    not (_AGENT / "hermes_cli" / "plugins.py").exists(),
    reason="hermes-agent not vendored",
)
def test_plugin_manager_discover_registers_digest_and_weekly_slash(monkeypatch):
    """Gateway discover_plugins() must attach slash before any AIAgent initialize."""
    from hermes_cli import plugins as plugins_mod

    monkeypatch.setenv("HERMES_HOME", str(_HERMES_HOME))
    _allow_mymemory_discovery(monkeypatch)
    mgr = plugins_mod.PluginManager()
    monkeypatch.setattr(plugins_mod, "_plugin_manager", mgr)
    monkeypatch.setattr(plugins_mod, "get_plugin_manager", lambda: mgr)
    mgr.discover_and_load()
    cmds = mgr._plugin_commands
    digest_handler = cmds["digest"]["handler"]
    weekly_handler = cmds["weekly"]["handler"]
    monthly_handler = cmds["monthly"]["handler"]
    assert digest_handler.__name__ == "handle_digest"
    assert weekly_handler.__name__ == "handle_weekly"
    assert monthly_handler.__name__ == "handle_monthly"
    assert asyncio.iscoroutinefunction(digest_handler)
    assert asyncio.iscoroutinefunction(weekly_handler)
    assert asyncio.iscoroutinefunction(monthly_handler)
    assert asyncio.run(digest_handler("help")) == handle_digest("help")
    assert asyncio.run(weekly_handler("help")) == handle_weekly("help")
    assert asyncio.run(monthly_handler("help")) == handle_monthly("help")
    assert "digest" in cmds
    assert "weekly" in cmds


@pytest.mark.skipif(
    not (_AGENT / "hermes_cli" / "plugins.py").exists(),
    reason="hermes-agent not vendored",
)
def test_registered_monthly_handler_runs_off_calling_thread(monkeypatch):
    """The object stored for /monthly must run handle_monthly off the gateway thread.

    Directory plugins load as hermes_plugins.*, so patching MyMemory.monthly
    does not reach the closure. Track asyncio.to_thread, which both copies share.
    """
    from hermes_cli import plugins as plugins_mod

    caller = threading.get_ident()
    seen: dict[str, object] = {}
    real_to_thread = asyncio.to_thread

    async def tracking(func, /, *args, **kwargs):
        def _mark(*a, **k):
            seen["thread"] = threading.get_ident()
            return func(*a, **k)

        seen["func"] = func
        return await real_to_thread(_mark, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", tracking)
    monkeypatch.setenv("HERMES_HOME", str(_HERMES_HOME))
    _allow_mymemory_discovery(monkeypatch)
    mgr = plugins_mod.PluginManager()
    monkeypatch.setattr(plugins_mod, "_plugin_manager", mgr)
    monkeypatch.setattr(plugins_mod, "get_plugin_manager", lambda: mgr)
    mgr.discover_and_load()
    handler = mgr._plugin_commands["monthly"]["handler"]
    assert asyncio.iscoroutinefunction(handler)
    assert asyncio.run(handler("help")) == handle_monthly("help")
    assert seen["func"] is handler.__wrapped__
    assert seen["thread"] != caller


def test_slash_off_loop_runs_handler_off_calling_thread():
    """A registered slash coroutine must leave the gateway thread free for heartbeats."""
    caller = threading.get_ident()
    seen: dict[str, int] = {}

    def handler(raw_args: str) -> str:
        seen["thread"] = threading.get_ident()
        return f"saw {raw_args}"

    wrapped = _slash_off_loop(handler)
    assert asyncio.iscoroutinefunction(wrapped)
    assert wrapped.__name__ == "handler"
    assert asyncio.run(wrapped("help")) == "saw help"
    assert seen["thread"] != caller
    assert not asyncio.iscoroutine(handler("help"))


def test_name_and_available():
    p = MyMemoryProvider()
    assert p.name == "MyMemory"
    assert p.is_available() is True


def test_system_prompt_block_stable_and_no_index():
    p = MyMemoryProvider()
    a = p.system_prompt_block()
    b = p.system_prompt_block()
    assert a == b
    assert "Memory / recent days" not in a
    assert a.count("MEMORY.md") == 1
    assert "already in the system prompt" in a


def test_system_prompt_band_c_weekday_ladder_not_whole_week():
    """Keep implementation details out of the decision about when to retrieve."""
    text = MyMemoryProvider().system_prompt_block()
    assert "Band " not in text and "daily YAML" not in text
    assert "fact and event cards" in text
    assert "assesses" in text.lower()
    assert "spillover" in text.lower() and "read_file" in text
    assert "daily" in text.lower() and "weekly" in text.lower() and "monthly" in text.lower()
    assert "decisions, preferences, workflows, constraints, exceptions, and procedures" in text
    assert "Keyword lookup of daily memory cards is recall_memory" not in text
    assert "Do not call it merely to answer a factual question" not in text
    assert "expand_memory" not in text and "live roster" in text


def test_system_prompt_names_bands_by_visible_header():
    """A rule naming a band the agent cannot see is never applied, and the trigger comes first."""
    import re

    from recall.tools import RECALL_TRIGGER

    text = MyMemoryProvider().system_prompt_block()
    assert text.startswith(RECALL_TRIGGER)
    assert "distinctive" in RECALL_TRIGGER
    assert "confirm" in RECALL_TRIGGER
    assert "还餐具" in RECALL_TRIGGER
    assert "提醒" in RECALL_TRIGGER
    assert "same meaning as 还餐具 or 无故缺席" in RECALL_TRIGGER
    assert "same meaning as 提醒 or 家长" in RECALL_TRIGGER
    assert "跟昨天一样" in text
    assert "same meaning as 跟昨天一样" in text
    # A later "always fetch" body line would undo the trigger's skip rule.
    assert "summaries, not card bodies" not in text
    assert "if a fact, procedure, or decision is needed" not in text
    assert "summarise" not in text and "summarize" not in text
    assert "does not already state" not in text
    assert "Do not call it merely to answer a factual question" not in text
    assert "Channel 4" not in text
    assert not re.search(r"(?<!\()Band [A-D]\b", text)


def test_prefetch_compose_no_prewrap(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    daily = tmp_path / "memories" / "staging" / "daily"
    daily.mkdir(parents=True)
    from memory_staging import hermes_local_today_str

    (daily / f"{hermes_local_today_str()}.md").write_text(
        _block(block_id="mem-1", body="Casey canteen open.") + "\n",
        encoding="utf-8",
    )
    from MyMemory.weekly import weekly

    monkeypatch.setattr(weekly, "on_pre_llm_call", lambda **_: None)
    p = MyMemoryProvider()
    first = p.prefetch("hello there", session_id="s-pre")
    assert "Memory / recent days" in first or "Memory / entity index" in first
    assert "<memory-context>" not in first
    assert "USER.md" not in first
    second = p.prefetch("hello again", session_id="s-pre")
    assert "mem-1" in second
    assert "<memory-context>" not in second


def test_prefetch_keeps_weekly_when_digest_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    from MyMemory.weekly import weekly

    monkeypatch.setattr(
        weekly,
        "on_pre_llm_call",
        lambda **_: {"context": "## Weekly Brief\nhello"},
    )
    p = MyMemoryProvider()
    p.prefetch("first", session_id="s-w")
    text = p.prefetch("second", session_id="s-w")
    assert "Weekly Brief" in text
    assert "<memory-context>" not in text


def test_sync_turn_calls_digest_extract(monkeypatch):
    seen = []
    monkeypatch.setattr(digest, "on_agent_end", lambda ctx: seen.append(ctx))
    p = MyMemoryProvider()
    p._agent_context = "primary"
    p.sync_turn("hi", "ok", session_id="s-sync")
    assert seen
    assert seen[0]["session_id"] == "s-sync"


def _stub_bootstrap(monkeypatch) -> None:
    monkeypatch.setattr(digest, "start_digest_clock_thread", lambda: None)
    from MyMemory.weekly import weekly
    from MyMemory.retention import retention

    monkeypatch.setattr(weekly, "run_async", lambda reason: None)
    monkeypatch.setattr(retention, "run_async", lambda reason: None)
    monkeypatch.setattr(
        "MyMemory.provider.weekly_tools.ensure_weekly_tools_registered",
        lambda: None,
    )
    monkeypatch.setattr(
        "MyMemory.provider.embed_cache.start_embed_cache_clock_thread",
        lambda: None,
    )


def _fresh_plugin_manager(monkeypatch):
    """Skip PluginManager filesystem scan; keep an empty command table."""
    from hermes_cli import plugins as plugins_mod

    mgr = plugins_mod.PluginManager()
    mgr._discovered = True
    monkeypatch.setattr(plugins_mod, "_plugin_manager", mgr)
    monkeypatch.setattr(plugins_mod, "get_plugin_manager", lambda: mgr)
    return mgr


@pytest.mark.skipif(
    not (_AGENT / "hermes_cli" / "plugins.py").exists(),
    reason="hermes-agent not vendored",
)
def test_initialize_registers_digest_and_weekly_slash(monkeypatch):
    """Slash registration must store the off-loop wrapper, not the raw sync handler.

    A raw handler on the gateway loop blocks heartbeats for the whole MiniMax call.
    """
    from hermes_cli.plugins import get_plugin_commands
    from MyMemory.digest import slash as digest_slash
    from MyMemory.weekly import slash as weekly_slash

    _fresh_plugin_manager(monkeypatch)
    reset_bootstrap_for_tests()
    _stub_bootstrap(monkeypatch)
    p = MyMemoryProvider()
    p.initialize("s1", hermes_home=str(_HERMES_HOME), platform="cli")
    cmds = get_plugin_commands()
    digest_handler = cmds["digest"]["handler"]
    weekly_handler = cmds["weekly"]["handler"]
    assert asyncio.iscoroutinefunction(digest_handler)
    assert asyncio.iscoroutinefunction(weekly_handler)
    assert digest_handler.__wrapped__ is digest_slash.handle_digest
    assert weekly_handler.__wrapped__ is weekly_slash.handle_weekly
    from MyMemory.monthly.monthly_actions import handle_monthly

    monthly_handler = cmds["monthly"]["handler"]
    assert asyncio.iscoroutinefunction(monthly_handler)
    assert monthly_handler.__wrapped__ is handle_monthly


@pytest.mark.skipif(
    not (_AGENT / "hermes_cli" / "plugins.py").exists(),
    reason="hermes-agent not vendored",
)
def test_initialize_registers_slash_in_skip_write_context(monkeypatch):
    """Cron skip-write init must still register the off-loop slash wrappers.

    A context that skips memory writes used to look unregistered; chat then
    treated /digest as an unknown command.
    """
    from hermes_cli.plugins import get_plugin_commands
    from MyMemory.digest import slash as digest_slash
    from MyMemory.weekly import slash as weekly_slash

    _fresh_plugin_manager(monkeypatch)
    reset_bootstrap_for_tests()
    p = MyMemoryProvider()
    p.initialize(
        "s-cron",
        hermes_home=str(_HERMES_HOME),
        platform="cli",
        agent_context="cron",
    )
    cmds = get_plugin_commands()
    digest_handler = cmds["digest"]["handler"]
    weekly_handler = cmds["weekly"]["handler"]
    assert asyncio.iscoroutinefunction(digest_handler)
    assert asyncio.iscoroutinefunction(weekly_handler)
    assert digest_handler.__wrapped__ is digest_slash.handle_digest
    assert weekly_handler.__wrapped__ is weekly_slash.handle_weekly
    from MyMemory.monthly.monthly_actions import handle_monthly

    monthly_handler = cmds["monthly"]["handler"]
    assert asyncio.iscoroutinefunction(monthly_handler)
    assert monthly_handler.__wrapped__ is handle_monthly


def test_initialize_starts_clock_weekly_retention_once(monkeypatch):
    reset_bootstrap_for_tests()
    clock = []
    embed_clock = []
    weekly_reasons = []
    ret_reasons = []
    monkeypatch.setattr(digest, "start_digest_clock_thread", lambda: clock.append(1))
    monkeypatch.setattr(
        "MyMemory.provider.embed_cache.start_embed_cache_clock_thread",
        lambda: embed_clock.append(1),
    )
    from MyMemory.weekly import weekly
    from MyMemory.retention import retention
    monkeypatch.setattr(weekly, "run_async", lambda reason: weekly_reasons.append(reason))
    monkeypatch.setattr(retention, "run_async", lambda reason: ret_reasons.append(reason))
    monkeypatch.setattr("MyMemory.provider.weekly_tools.ensure_weekly_tools_registered", lambda: None)
    p = MyMemoryProvider()
    p.initialize("s1", hermes_home=str(_HERMES_HOME), platform="cli")
    p.initialize("s2", hermes_home=str(_HERMES_HOME), platform="cli")
    assert clock == [1]
    assert embed_clock == [1]
    assert weekly_reasons == ["plugin_load"]
    assert ret_reasons == ["plugin_load"]


@pytest.mark.skipif(
    not (_AGENT / "plugins" / "memory" / "__init__.py").exists(),
    reason="hermes-agent not vendored",
)
def test_hermes_loader_discovers_mymemory(monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(_HERMES_HOME))
    _allow_mymemory_discovery(monkeypatch)
    from plugins.memory import _is_memory_provider_dir, load_memory_provider

    assert _is_memory_provider_dir(_HERE) is True
    loaded = load_memory_provider("MyMemory")
    assert loaded is not None
    assert loaded.name == "MyMemory"
    assert loaded.is_available() is True


_OLD_CANTEEN = "mem-2026-08-01-fact-aaaaaaaaaaaa"
_NEW_CANTEEN = "mem-2026-08-20-fact-bbbbbbbbbbbb"
_ALT_CANTEEN = "mem-2026-08-10-fact-cccccccccccc"


def _fact_card(mem_id: str, entity: str, body: str, *, extra: str = "") -> str:
    return (
        "---\n"
        f"id: {mem_id}\n"
        "type: fact\n"
        f"entity: {entity}\n"
        "confidence: high\n"
        "status: candidate\n"
        f"valid_from: {mem_id[4:14]}\n"
        "valid_to: open\n"
        "sources: [session s-test]\n"
        f"{extra}"
        "---\n"
        f"{body}\n"
    )


def _write_canteen_days(home: Path) -> Path:
    daily = home / "memories" / "staging" / "daily"
    daily.mkdir(parents=True)
    (daily / "2026-08-01.md").write_text(
        _fact_card(_OLD_CANTEEN, "Canteen", "Canteen is open on weekdays."),
        encoding="utf-8",
    )
    (daily / "2026-08-20.md").write_text(
        _fact_card(_NEW_CANTEEN, "Canteen", "Canteen is closed for renovation."),
        encoding="utf-8",
    )
    return daily


def _immediate_digest_threads(monkeypatch) -> list:
    """Run digest background work inline so tests can observe the patch.

    Patching digest.threading.Thread replaces the stdlib Thread class. A FIFO
    stamp worker started during recall would then run on the test thread and
    block forever on an empty queue, so only digest-named threads stay inline.
    """
    started: list = []
    real_thread = threading.Thread

    def _inline_digest(name: str | None) -> bool:
        """Keep digest extract and retrieval Phase-2 observable without a wait."""
        label = str(name or "")
        return label.startswith("memory-digest") or label == "memory-retrieval-phase2"

    class ImmediateThread:
        """Inline digest threads while leaving the stamp worker on a real daemon."""

        def __init__(self, target=None, args=(), kwargs=None, name=None, daemon=None):
            self._target = target
            self._args = args
            self._kwargs = kwargs or {}
            self._real = None
            if not _inline_digest(name):
                self._real = real_thread(
                    target=target,
                    args=args,
                    kwargs=self._kwargs,
                    name=name,
                    daemon=daemon,
                )
            started.append(self)

        def start(self):
            if self._real is not None:
                self._real.start()
                return
            if self._target is not None:
                self._target(*self._args, **self._kwargs)

        def is_alive(self):
            if self._real is not None:
                return self._real.is_alive()
            return False

        def join(self, timeout=None):
            if self._real is not None:
                self._real.join(timeout)

    monkeypatch.setattr(digest.threading, "Thread", ImmediateThread)
    return started


def _wire_provider_home(monkeypatch, tmp_path: Path, *, immediate: bool = True) -> MyMemoryProvider:
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(digest, "_fetch_messages", lambda *a, **k: [])
    monkeypatch.setattr(digest, "maybe_run_digest_clock", lambda **k: {"outcome": "idle"})
    if immediate:
        _immediate_digest_threads(monkeypatch)
    p = MyMemoryProvider()
    p._agent_context = "primary"
    p._session_id = "s-recall"
    p._hermes_home = str(tmp_path)
    return p


def _retrieval_state(home: Path, session_id: str = "s-recall") -> dict:
    path = home / "memories" / "staging" / ".digest-state.json"
    if not path.is_file():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return (payload.get("sessions") or {}).get(session_id) or {}


def test_recall_tool_records_ordered_ids_capped_at_eight(tmp_path, monkeypatch):
    daily = tmp_path / "memories" / "staging" / "daily"
    daily.mkdir(parents=True)
    ids = [f"mem-2026-08-{i:02d}-fact-{chr(97)*12}" for i in range(1, 11)]
    for i, mem_id in enumerate(ids, start=1):
        (daily / f"2026-08-{i:02d}.md").write_text(
            _fact_card(mem_id, "TokenFarm", f"TokenFarm row {i} unique zxqvtoken."),
            encoding="utf-8",
        )
    neighbor = "mem-2026-07-01-fact-dddddddddddd"
    (daily / "2026-08-01.md").write_text(
        _fact_card(
            ids[0],
            "TokenFarm",
            f"TokenFarm row 1 unique zxqvtoken cites {neighbor}.",
            extra=f"related: [{neighbor}]\n",
        ),
        encoding="utf-8",
    )
    p = _wire_provider_home(monkeypatch, tmp_path)
    text = p.handle_tool_call("recall_memory", {"query": "TokenFarm zxqvtoken", "k": 20})
    assert "mem-" in text
    entry = _retrieval_state(tmp_path)
    recorded = entry.get("retrieval", {}).get("ids") or entry.get("retrieval_ids")
    assert recorded, "co-retrieved mem-ids must be stored on digest state"
    assert recorded == list(dict.fromkeys(recorded))
    assert len(recorded) <= 8
    assert neighbor not in recorded
    assert all(mem_id in ids for mem_id in recorded)


def test_retrieval_set_is_session_scoped_and_expires(tmp_path, monkeypatch):
    _write_canteen_days(tmp_path)
    p = _wire_provider_home(monkeypatch, tmp_path)
    p.handle_tool_call("recall_memory", {"query": "Canteen"})
    entry = _retrieval_state(tmp_path, "s-recall")
    recorded = (entry.get("retrieval") or {}).get("ids") or []
    assert _OLD_CANTEEN in recorded or _NEW_CANTEEN in recorded

    other = _retrieval_state(tmp_path, "s-other")
    assert not (other.get("retrieval") or {}).get("ids")

    stale = json.loads(
        (tmp_path / "memories" / "staging" / ".digest-state.json").read_text(encoding="utf-8")
    )
    stale["sessions"]["s-recall"]["retrieval"]["recorded_at"] = time.time() - (31 * 60)
    (tmp_path / "memories" / "staging" / ".digest-state.json").write_text(
        json.dumps(stale), encoding="utf-8"
    )
    old_text = (tmp_path / "memories" / "staging" / "daily" / "2026-08-01.md").read_text(
        encoding="utf-8"
    )
    p.sync_turn("that memory is dated", "ok", session_id="s-recall")
    after = (tmp_path / "memories" / "staging" / "daily" / "2026-08-01.md").read_text(
        encoding="utf-8"
    )
    assert after == old_text
    assert "status: rejected" not in after


def test_sync_turn_does_not_block_on_targeted_phase2(tmp_path, monkeypatch):
    _write_canteen_days(tmp_path)
    started: list = []

    class DeferredThread:
        def __init__(self, target=None, args=(), kwargs=None, name=None, daemon=None):
            started.append(target)
            self._target = target

        def start(self):
            return None

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(digest, "_fetch_messages", lambda *a, **k: [])
    monkeypatch.setattr(digest, "maybe_run_digest_clock", lambda **k: {"outcome": "idle"})
    monkeypatch.setattr(digest.threading, "Thread", DeferredThread)
    p = MyMemoryProvider()
    p._agent_context = "primary"
    p.handle_tool_call("recall_memory", {"query": "Canteen"})
    p.sync_turn("hi", "ok", session_id="s-recall")
    assert started, "targeted Phase 2 must be scheduled on a background thread"
    text = (tmp_path / "memories" / "staging" / "daily" / "2026-08-01.md").read_text(
        encoding="utf-8"
    )
    assert "status: rejected" not in text


def test_automatic_contradiction_sets_rejected_by_latest_id(tmp_path, monkeypatch):
    daily = _write_canteen_days(tmp_path)
    p = _wire_provider_home(monkeypatch, tmp_path)
    p.handle_tool_call("recall_memory", {"query": "Canteen"})
    p.sync_turn("what is the canteen status?", "closed", session_id="s-recall")
    old = (daily / "2026-08-01.md").read_text(encoding="utf-8")
    new = (daily / "2026-08-20.md").read_text(encoding="utf-8")
    assert "Canteen is open on weekdays." in old
    assert "status: rejected" in old
    assert f"rejected_reason: rejected by {_NEW_CANTEEN}" in old
    assert "valid_to: 2026-08-20" in old
    assert "status: candidate" in new
    assert "Canteen is closed for renovation." in new


def test_user_correction_reason_when_one_older_target(tmp_path, monkeypatch):
    daily = _write_canteen_days(tmp_path)
    p = _wire_provider_home(monkeypatch, tmp_path)
    p.handle_tool_call("recall_memory", {"query": "Canteen"})
    p.sync_turn("that memory is dated", "ok", session_id="s-recall")
    old = (daily / "2026-08-01.md").read_text(encoding="utf-8")
    assert "status: rejected" in old
    assert "rejected_reason: rejected by user's correction" in old
    assert "Canteen is open on weekdays." in old


def test_ambiguous_user_correction_is_noop(tmp_path, monkeypatch):
    daily = _write_canteen_days(tmp_path)
    (daily / "2026-08-10.md").write_text(
        _fact_card(_ALT_CANTEEN, "Canteen", "Canteen closes at 14:00."),
        encoding="utf-8",
    )
    p = _wire_provider_home(monkeypatch, tmp_path)
    p.handle_tool_call("recall_memory", {"query": "Canteen"})
    before = {
        name: (daily / name).read_text(encoding="utf-8")
        for name in ("2026-08-01.md", "2026-08-10.md", "2026-08-20.md")
    }
    p.sync_turn("that memory is dated", "ok", session_id="s-recall")
    for name, text in before.items():
        assert (daily / name).read_text(encoding="utf-8") == text


def test_failed_external_patch_keeps_retrieval_for_retry(tmp_path, monkeypatch):
    daily = _write_canteen_days(tmp_path)
    p = _wire_provider_home(monkeypatch, tmp_path)
    p.handle_tool_call("recall_memory", {"query": "Canteen"})

    import memory_staging as ms

    monkeypatch.setattr(
        ms,
        "patch_daily_block_status",
        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")),
    )
    p.sync_turn("that memory is dated", "ok", session_id="s-recall")
    old = (daily / "2026-08-01.md").read_text(encoding="utf-8")
    assert "status: rejected" not in old
    entry = _retrieval_state(tmp_path)
    recorded = (entry.get("retrieval") or {}).get("ids")
    assert recorded, "failed Phase-2 must retain the retrieval set for retry"


def test_recall_tool_schema_exposes_optional_time_bounds():
    from recall.tools import TOOL_SCHEMAS

    schema = next(row for row in TOOL_SCHEMAS if row["name"] == "recall_memory")
    props = schema["parameters"]["properties"]
    assert schema["parameters"]["required"] == ["query"]
    assert "time_from" in props and "time_to" in props
    assert "time_from" not in schema["parameters"]["required"]
    assert "time_to" not in schema["parameters"]["required"]
    assert "not the week span" not in schema["description"]
    assert "not the week span" in props["time_from"]["description"]
    assert "not the week span" in props["time_to"]["description"]
    assert "filled through this same call" not in schema["description"]
    assert "that block's ISO start and end" not in schema["description"]


def test_prefetch_keeps_fact_bands_and_skips_monthly_guidance(tmp_path, monkeypatch):
    """Ordinary prefetch still returns digest and weekly, and does not call guidance."""
    calls = []

    def boom(*_args, **kwargs):
        calls.append(kwargs.get("mode"))
        raise AssertionError("prefetch must not call recall_memory")

    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(
        digest,
        "on_pre_llm_call",
        lambda **_kwargs: {"context": "## Memory / recent days\nfact"},
    )
    from MyMemory.weekly import weekly

    monkeypatch.setattr(
        weekly,
        "on_pre_llm_call",
        lambda **_kwargs: {"context": "## Weekly Brief\nweek"},
    )
    monkeypatch.setattr("recall.tools.recall_memory", boom)
    text = MyMemoryProvider().prefetch("please draft the parent note", session_id="s-guide")
    assert calls == []
    assert text.index("Memory / recent days") < text.index("Weekly Brief")
    assert "monthly_guidance" not in text


def test_monthly_guidance_schema_requires_the_task_and_a_confirmation():
    """The schema and the standing prompt both require the call and a confirmation when unsure."""
    schema = next(
        row for row in MyMemoryProvider().get_tool_schemas()
        if row["name"] == "mymemory_monthly_guidance"
    )
    description = schema["description"].casefold()
    assert schema["parameters"]["required"] == ["query"]
    assert "look up past decisions, preferences, workflows, constraints, exceptions, and procedures" in description
    assert "before acting" in description
    assert "uncertain" in description
    assert "ask the user" in description
    assert "do not call it merely to answer a factual question" not in description
    prompt = MyMemoryProvider().system_prompt_block().casefold()
    assert "mymemory_monthly_guidance" in prompt
    assert "ask the user whether to use it" in prompt
    assert "do not call it merely to answer a factual question" not in prompt


def test_handle_monthly_guidance_returns_the_tool_payload(monkeypatch, tmp_path):
    """The provider passes session history through and returns the tool JSON unchanged."""
    monkeypatch.setattr(digest, "get_hermes_home", lambda: tmp_path)
    seen = {}

    def fake(query, **kwargs):
        seen["query"] = query
        seen["history"] = kwargs.get("history")
        seen["session_id"] = kwargs.get("session_id")
        return json.dumps({
            "query": query,
            "shortlist_counts": {"decision": 1, "procedure": 1, "total": 2},
            "reranker_status": "ok",
            "cutoff": {"mean": 0.1, "std": 0.2, "cutoff": 0.5, "reason": "mean_plus_two_std"},
            "cards": [{"id": "mem-2026-08-key-decision-1", "kind": "decision"}],
            "uncertainty": "ask the user whether to use it",
            "timings_ms": {"total": 1.0},
        })

    monkeypatch.setattr("recall.tools.monthly_guidance", fake)
    provider = MyMemoryProvider()
    provider._user_turns["s1"] = __import__("collections").deque([(1.0, "earlier line")], maxlen=5)
    raw = provider.handle_tool_call(
        "mymemory_monthly_guidance",
        {"query": "draft the parent note"},
        session_id="s1",
    )
    payload = json.loads(raw)
    assert seen["query"] == "draft the parent note"
    assert seen["history"][0][1] == "earlier line"
    assert seen["session_id"] == "s1"
    assert payload["reranker_status"] == "ok"
    assert payload["shortlist_counts"]["total"] == 2
    assert "ask the user whether to use it" in payload["uncertainty"]
    assert "mymemory_monthly" in {row["name"] for row in provider.get_tool_schemas()}


def test_provider_tool_schemas_include_monthly():
    names = {row["name"] for row in MyMemoryProvider().get_tool_schemas()}
    assert "mymemory_digest" in names
    assert "mymemory_weekly" in names
    assert "mymemory_monthly" in names
    assert "recall_memory" in names
    assert "expand_memory" not in names
    monthly = next(row for row in MyMemoryProvider().get_tool_schemas() if row["name"] == "mymemory_monthly")
    assert "suggest" in monthly["description"]
    assert "apply" not in monthly["description"]
