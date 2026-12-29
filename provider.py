"""Hermes memory provider that owns digest extract, weekly generate, and retention sweep.

Without this wrap, PluginManager would load three sibling plugins and inject
recall twice (pre_llm_call plus prefetch). Exclusive MyMemory is the only
inject path Hermes wraps as ``<memory-context>``.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import re
import sys
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Dict, List, Optional

_mymemory = Path(__file__).resolve().parent
if str(_mymemory) not in sys.path:
    sys.path.insert(0, str(_mymemory))
_plugins_root = _mymemory.parent
if str(_plugins_root) not in sys.path:
    sys.path.insert(0, str(_plugins_root))
_hermes_agent = _plugins_root.parent / "hermes-agent"
if _hermes_agent.is_dir() and str(_hermes_agent) not in sys.path:
    sys.path.insert(0, str(_hermes_agent))

from agent.memory_provider import MemoryProvider

from .digest import digest, slash as digest_slash
from .recall import embed_cache
from .retention import retention
from .weekly import slash as weekly_slash
from .weekly import weekly
from .weekly import weekly_tools

_SKIP_WRITE_CONTEXTS = frozenset({"cron", "subagent", "flush"})
_BOOTSTRAPPED = False

from recall.tools import GUIDANCE_TASK_RULE, GUIDANCE_UNCERTAINTY, RECALL_TRIGGER  # noqa: E402

# Why: a band rule the agent cannot map to a visible header is never applied.
# Every band is named by its printed header (which also carries its recall
# arguments), and the trigger sentence comes first so the agent knows when to
# recall before it reads how. Follow-ups such as 跟昨天一样 are examples; a
# same-meaning message is also a follow-up, or the agent would miss the rule.
_SYSTEM_PROMPT_BLOCK = (
    RECALL_TRIGGER + "\n"
    + GUIDANCE_TASK_RULE + "\n"
    "Interpret follow-ups in context. 跟昨天一样 is an example of a follow-up. A user "
    "message with the same meaning as 跟昨天一样 is also a follow-up. Apply preferences "
    "and procedures only when relevant; current instructions take precedence. They "
    "are not evidence that an event occurred. Use an authoritative source for current "
    "data such as a live roster. State uncertainty rather than inventing details. "
    "MEMORY.md and USER.md are already in the system prompt. "
    "After recall_memory returns, submit the checkpoint with accumulated "
    "evidence_ids. If the result is a spillover preview, read_file the saved "
    "path before submitting the checkpoint. If the result is incomplete, "
    "continue with a refined keyword, embed, time range, or card id. Stop when "
    "the evidence is satisfied, exhausted, or the missing fact belongs in an "
    "original source. "
    "Do not grep daily, weekly, or monthly staging folders; those stores "
    "are retrieved through recall_memory."
)


class MyMemoryProvider(MemoryProvider):
    """Selectable ``memory.provider: MyMemory`` backend for this Hermes home."""

    def __init__(self) -> None:
        self._hermes_home = ""
        self._session_id = ""
        self._platform = ""
        self._agent_context = "primary"
        self._prefetch_seen: set[str] = set()
        self._guidance_pending: dict[str, set[str]] = {}
        self._guidance_stamped: dict[str, set[str]] = {}
        self._user_turns: dict[str, deque[tuple[float, str]]] = {}

    @property
    def name(self) -> str:
        return "MyMemory"

    def is_available(self) -> bool:
        """Always on — this pack is local files, not a remote memory API."""
        return True

    def get_config_schema(self) -> List[Dict[str, Any]]:
        return []

    def save_config(self, values: Dict[str, Any], hermes_home: str) -> None:
        """No native config file — worker LLM lives under plugins.entries.MyMemory."""
        return None

    def initialize(self, session_id: str, **kwargs) -> None:
        """Start digest clock plus weekly/retention catch-up once per process.

        Exclusive plugins are not imported at PluginManager boot; the first
        primary-agent initialize is what arms the civil clock. Slash commands
        still register here for cron/subagent/flush so chat handlers exist
        even when those contexts skip the clock. Re-patch prefetch join here
        because MemoryManager is often constructed before this plugin loads.
        """
        self._session_id = str(session_id or "")
        self._hermes_home = str(kwargs.get("hermes_home") or "")
        self._platform = str(kwargs.get("platform") or "")
        self._agent_context = str(kwargs.get("agent_context") or "primary")
        from .prefetch_timeout import apply_external_prefetch_timeout

        apply_external_prefetch_timeout()
        _register_slash_commands()
        if self._agent_context in _SKIP_WRITE_CONTEXTS:
            return
        _bootstrap_background()

    def system_prompt_block(self) -> str:
        """Cache-stable instructions only — daily file names would bust the prefix cache."""
        return _SYSTEM_PROMPT_BLOCK

    def _guidance_limits(self):
        """Load the pile constants from monthly_actions without importing it at module load.

        monthly_actions pulls the month writer. Importing it here would cycle
        through digest while the provider package is still loading.
        """
        mdir = Path(__file__).resolve().parent / "monthly"
        if str(mdir) not in sys.path:
            sys.path.insert(0, str(mdir))
        from monthly_actions import _ACK_RE, _PILE_SHORT_CHARS

        return _ACK_RE, _PILE_SHORT_CHARS

    def _history_for(self, sid: str, query: str) -> list[tuple[float, str]]:
        """Earlier user lines, newest first, so a short follow-up can see what it refers to.

        The buffer is seeded once, and only for a short line, because a long line
        already carries its own situation and a gateway restart would otherwise
        reread state.db on every turn.
        """
        ack_re, short = self._guidance_limits()
        if not sid or not query or ack_re.fullmatch(query):
            buf = self._user_turns.get(sid)
            return list(reversed(buf)) if buf else []
        if sid not in self._user_turns and len(query) <= short:
            self._user_turns[sid] = self._seed_turns(sid, query)
        buf = self._user_turns.get(sid)
        return list(reversed(buf)) if buf else []

    def _seed_turns(self, sid: str, query: str) -> deque[tuple[float, str]]:
        """Fill an empty buffer from active user rows so a restart still sees the prior lines.

        digest.py puts its folder on sys.path, so a later ``import digest`` binds
        that file and ``digest.digest`` is not the package. Reading the module
        this provider already holds keeps a short line after restart from seeing
        no earlier rows. The newest row is dropped when it is this line, and
        acknowledgments are skipped, so the pile does not score the line twice.
        """
        from .digest.digest_run import _as_unix

        ack_re, _short = self._guidance_limits()
        buf: deque[tuple[float, str]] = deque(maxlen=5)
        rows = [row for row in digest._fetch_messages(sid) if row.get("role") == "user"]
        if rows and str(rows[-1].get("content") or "").strip() == query:
            rows = rows[:-1]
        for row in rows:
            text = str(row.get("content") or "").strip()
            if not text or ack_re.fullmatch(text):
                continue
            stamp = _as_unix(row.get("timestamp"))
            if stamp is None:
                continue
            buf.append((float(stamp), text))
        return buf

    def _record_turn(self, sid: str, query: str) -> None:
        """Remember this line unless it is an acknowledgment.

        Recording "哈哈" would make the next short question pile a line that
        carries no situation.
        """
        if not sid or not query:
            return
        ack_re, _short = self._guidance_limits()
        if ack_re.fullmatch(query):
            return
        self._user_turns.setdefault(sid, deque(maxlen=5)).append((time.time(), query))

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """Keep selection diagnostics separate from background memory and model input.

        Hermes wraps the return value; pre-wrapping ``<memory-context>`` would nest fences.
        Ledger ``duration_ms`` with ``api_calls=0`` so a slow embed is not blamed on digest LLM.
        """
        started = time.perf_counter()
        sid = str(session_id or self._session_id or "")
        first = sid not in self._prefetch_seen

        # Stage 1: digest.on_pre_llm_call
        t0_digest = time.perf_counter()
        digest_hit = digest.on_pre_llm_call(
            user_message=query,
            is_first_turn=first,
            session_id=sid,
            platform=self._platform,
        )
        t_digest = time.perf_counter() - t0_digest

        # Stage 2: weekly.on_pre_llm_call
        t0_weekly = time.perf_counter()
        weekly_hit = weekly.on_pre_llm_call(
            user_message=query,
            is_first_turn=first,
            session_id=sid,
            platform=self._platform,
        )
        t_weekly = time.perf_counter() - t0_weekly

        if sid:
            self._prefetch_seen.add(sid)
        parts: list[str] = []
        for hit in (digest_hit, weekly_hit):
            if isinstance(hit, dict):
                text = str(hit.get("context") or "").strip()
                if text:
                    parts.append(text)
        q = str(query or "").strip()
        # Monthly guidance is an explicit tool. Seeding the turn buffer here keeps
        # a later tool call able to see this line without injecting cards now.
        trace = {
            "trace_id": uuid.uuid4().hex,
            "session_id": sid,
            "mode": "prefetch",
            "outcome": "facts",
            "reason": "guidance_not_prefetched",
            "stages_ms": {},
            "selected": [],
        }
        self._history_for(sid, q)
        self._record_turn(sid, q)
        t_recall = 0.0

        joined = "\n\n".join(parts)
        if "<memory-context>" in joined:
            joined = joined.replace("<memory-context>", "").replace("</memory-context>", "")
        out = joined.strip()
        total_ms = max(0, int((time.perf_counter() - started) * 1000))
        try:
            from .worker_llm import record_worker_usage

            trace["stages_ms"].update(digest=round(t_digest * 1000, 3),
                                      weekly=round(t_weekly * 1000, 3),
                                      recall=round(t_recall * 1000, 3))
            record_worker_usage(
                {
                    "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "plugin": "memory-prefetch", "retrieval": trace,
                    "purpose": "prefetch",
                    "model": "",
                    "config_model": "",
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "cache_read_tokens": 0,
                    "cache_write_tokens": 0,
                    "reasoning_tokens": 0,
                    "total_tokens": 0,
                    "cost_usd": 0.0,
                    "api_calls": 0,
                    "chars": len(out),
                    "duration_ms": total_ms,
                }
            )
        except Exception:
            pass
        # Log per-stage timing for diagnostics
        try:
            from .worker_llm import _worker_logger

            _worker_logger.info(
                "[prefetch] digest=%.3fs weekly=%.3fs recall=%.3fs total=%.3fs",
                t_digest,
                t_weekly,
                t_recall,
                (time.perf_counter() - started),
            )
        except Exception:
            pass
        return out

    def on_pre_compress(self, messages: List[Dict[str, Any]]) -> str:
        """Hand Bands A–D to Hermes compact as memory_context, not as a user turn.

        The prefetch fence lives on api_content, so the stored transcript Hermes
        passes here cannot be scraped for it. Returning the band string lets the
        compressor place it in memory-provider-context.
        """
        del messages
        return digest.build_recall_injection_context().strip()

    def sync_turn(
        self,
        user_content: str,
        assistant_content: str,
        *,
        session_id: str = "",
        messages: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Queue digest extract after a primary chat turn — must not block the API loop.

        Guidance stamps enqueue on the same FIFO writer as chat recall so two
        jobs cannot rewrite the same daily file. Passes the user text so a
        just-recalled dated card can be rejected after the turn without waiting
        for the 12-message Phase-1 batch.
        """
        del assistant_content, messages
        if self._agent_context in _SKIP_WRITE_CONTEXTS:
            return
        sid = str(session_id or self._session_id or "")
        pending = self._guidance_pending.pop(sid, set())
        stamped = self._guidance_stamped.setdefault(sid, set())
        fresh = [mem_id for mem_id in pending if mem_id not in stamped]
        stamped.update(fresh)
        if fresh:
            def _stamp(ids: list[str] = fresh) -> None:
                from recall.strength import stamp_recall_on_card

                seen: set[str] = set()
                for mem_id in ids:
                    try:
                        stamp_recall_on_card(mem_id, credit=1.0, seen=seen)
                    except Exception:
                        continue

            from recall.strength import enqueue_stamp_job

            enqueue_stamp_job(
                _stamp, kind="guidance_stamp", card_ids=fresh, session_id=sid
            )
        digest.on_agent_end(
            {
                "session_id": sid,
                "session_key": sid,
                "platform": self._platform,
                "user_content": user_content,
            }
        )

    def on_session_end(self, messages: List[Dict[str, Any]]) -> None:
        """Session boundary leftover extract plus weekly/retention sweeps."""
        del messages
        if self._agent_context in _SKIP_WRITE_CONTEXTS:
            return
        ctx = {
            "session_id": self._session_id,
            "session_key": self._session_id,
            "platform": self._platform,
        }
        self._guidance_pending.pop(self._session_id, None)
        self._guidance_stamped.pop(self._session_id, None)
        self._user_turns.pop(self._session_id, None)
        digest.on_session_boundary(ctx, reason="on_session_finalize")
        weekly.run_async("on_session_finalize")
        retention.run_async("on_session_finalize")

    def on_session_switch(
        self,
        new_session_id: str,
        *,
        parent_session_id: str = "",
        reset: bool = False,
        rewound: bool = False,
        **kwargs,
    ) -> None:
        """Keep provider session id in sync and re-arm weekly/retention like the old hooks.

        A reset or rewind drops the turn buffer so the next short line reseeds
        from active rows. A compression switch keeps the parent's lines under
        the new id; dropping them would make the follow-up look like a new chat.
        """
        del kwargs
        new_id = str(new_session_id or "")
        parent = str(parent_session_id or "")
        if reset or rewound:
            self._user_turns.pop(new_id, None)
            self._user_turns.pop(self._session_id, None)
            if parent:
                self._user_turns.pop(parent, None)
        elif parent:
            moved = self._user_turns.pop(parent, None)
            if moved is not None:
                self._user_turns[new_id] = moved
        self._session_id = new_id
        self._prefetch_seen.discard(self._session_id)
        if self._agent_context in _SKIP_WRITE_CONTEXTS:
            return
        reason = "on_session_reset" if reset else "on_session_start"
        weekly.run_async(reason)
        retention.run_async(reason)

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        """Expose digest, weekly, and monthly slash tokens, including suggest, as chat tools.

        Suggest has to be on this schema or the model cannot pass YYYY-MM tokens for a month list.
        """
        from recall.tools import TOOL_SCHEMAS

        return [
            {
                "name": "mymemory_digest",
                "description": (
                    "Run a digest now, inspect bookmark/status, or estimate/run history backfill. "
                    "Pass the same tokens as /digest (empty, status, bookmark, history …)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "args": {
                            "type": "string",
                            "description": "Digest subcommand tokens, e.g. 'status' or 'bookmark show'.",
                        }
                    },
                },
            },
            {
                "name": "mymemory_weekly",
                "description": (
                    "Weekly memory: ui, update, close, reopen. "
                    "Pass the same tokens as the old /weekly command."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "args": {
                            "type": "string",
                            "description": "Weekly subcommand tokens, e.g. 'ui' or 'update 2026-W33'.",
                        }
                    },
                },
            },
            {
                "name": "mymemory_monthly_guidance",
                "description": (
                    "Look up past decisions, preferences, workflows, constraints, "
                    "exceptions, and procedures. Required before you act on a task. "
                    "When the user asks you to do, draft, change, send, plan, decide, "
                    "or otherwise perform a task, call mymemory_monthly_guidance before "
                    "acting whenever that task could depend on that past guidance. Call "
                    "it even when you are uncertain whether any past guidance applies; "
                    "an empty result means none applies. After it returns a procedure "
                    "or decision, follow that card only when it clearly applies. If you "
                    "are uncertain whether to use a procedure or decision, say that "
                    "monthly guidance retrieved it, state the specific uncertainty, and "
                    "ask the user whether to use it before following it or completing "
                    "the task."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "The task the user asked you to perform.",
                        }
                    },
                    "required": ["query"],
                },
            },
            {
                "name": "mymemory_monthly",
                "description": (
                    "Monthly guidance: update, show, or suggest. "
                    "suggest takes one to four YYYY-MM tokens, then the user talks "
                    "to create a skill, add, replace, or remove. "
                    "Pass the same tokens as /monthly (update, show, suggest, help)."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "args": {
                            "type": "string",
                            "description": "Monthly subcommand tokens, e.g. 'show' or 'update 2026-08'.",
                        }
                    },
                },
            },
            *TOOL_SCHEMAS,
        ]

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any], **kwargs) -> str:
        """Dispatch chat tools to slash handlers or the recall ladder.

        After recall, persist at most 8 printed result-row mem-ids on digest
        state so a later user correction can bind to the co-retrieved set
        without filling the cap from related: lines or body cites.
        """
        if tool_name == "recall_memory":
            from recall.tools import handle_tool

            sid = str(kwargs.get("session_id") or self._session_id or "")
            text = handle_tool(tool_name, args, session_id=sid, turn_id=kwargs.get("turn_id"))
            ordered: list[str] = []
            for mem_id in re.findall(r"(?m)^id: (\S+)", text or ""):
                if not str(mem_id).startswith("mem-"):
                    continue
                if mem_id in ordered:
                    continue
                ordered.append(mem_id)
                if len(ordered) >= digest.RETRIEVAL_ID_CAP:
                    break
            if sid and ordered:
                import time as time_mod

                with digest._digest_lock:
                    state = digest._load_state()
                    sessions = state.setdefault("sessions", {})
                    entry = dict(sessions.get(sid) or {})
                    entry["session_id"] = sid
                    entry["retrieval"] = {
                        "ids": ordered,
                        "query": str(
                            (args or {}).get("query")
                            or (args or {}).get("id_or_key")
                            or ""
                        ),
                        "recorded_at": time_mod.time(),
                        "consumed": False,
                    }
                    sessions[sid] = entry
                    digest._save_state(state)
            return text
        raw = str((args or {}).get("args") or "")
        if tool_name == "mymemory_digest":
            return json.dumps(
                {"ok": True, "text": digest_slash.handle_digest(raw)},
                ensure_ascii=False,
            )
        if tool_name == "mymemory_weekly":
            return json.dumps(
                {"ok": True, "text": weekly_slash.handle_weekly(raw)},
                ensure_ascii=False,
            )
        if tool_name == "mymemory_monthly":
            from .monthly.monthly_actions import handle_monthly

            return json.dumps(
                {"ok": True, "text": handle_monthly(raw)},
                ensure_ascii=False,
            )
        if tool_name == "mymemory_monthly_guidance":
            from recall.tools import _MEM_ID_RE, monthly_guidance

            sid = str(kwargs.get("session_id") or self._session_id or "")
            q = str((args or {}).get("query") or "").strip()
            history = self._history_for(sid, q)
            root = Path(digest.get_hermes_home()) / "memories" / "staging"
            try:
                text = monthly_guidance(q, staging=root, history=history, session_id=sid)
            except Exception:
                text = json.dumps(
                    {
                        "query": q,
                        "rewrite": q,
                        "shortlist_counts": {"decision": 0, "procedure": 0, "total": 0},
                        "reranker_status": "unavailable",
                        "profile_status": "unavailable",
                        "cutoff": {"reason": "unavailable"},
                        "selected_count": 0,
                        "cards": [],
                        "uncertainty": GUIDANCE_UNCERTAINTY,
                        "timings_ms": {},
                        "note": "A retrieved card is not proof that an event happened.",
                    },
                    ensure_ascii=False,
                )
            ordered: list[str] = []
            for match in _MEM_ID_RE.findall(text or ""):
                mem_id = match if isinstance(match, str) else match[0]
                if not str(mem_id).startswith("mem-") or mem_id in ordered:
                    continue
                ordered.append(mem_id)
            if sid and ordered:
                self._guidance_pending.setdefault(sid, set()).update(ordered)
            return text
        raise NotImplementedError(f"Provider {self.name} does not handle tool {tool_name}")

    def shutdown(self) -> None:
        """Stop clocks only under pytest so production daemons keep ticking."""
        if os.environ.get("PYTEST_CURRENT_TEST"):
            digest.stop_digest_clock_thread()
            embed_cache.stop_embed_cache_clock_thread()


def _slash_off_loop(handler: Callable[[str], str]) -> Callable[[str], Awaitable[str]]:
    """Keep a sync slash handler off the gateway loop so a long MiniMax call cannot miss heartbeats.

    The gateway awaits a coroutine and otherwise runs the handler on the loop.
    A string return holds that loop until the watchdog exits 75. CLI and tools
    keep calling the unwrapped function and still receive a string.
    """

    @functools.wraps(handler)
    async def _run(raw_args: str) -> str:
        return await asyncio.to_thread(handler, raw_args)

    return _run


def _register_slash_commands() -> None:
    """Put /digest, /weekly, and /monthly on PluginManager; exclusive load never calls register_command.

    The memory loader's fake context has no register_command. Without this,
    those names never enter _plugin_commands and chat treats them as unknown.
    Fail-open so a missing hermes_cli cannot block provider init. Never
    rediscover with force=True (that wipes the command table). Handlers are
    coroutines so a long slash run yields the gateway loop.
    """
    try:
        from hermes_cli.plugins import (
            PluginContext,
            PluginManifest,
            get_plugin_manager,
        )
    except Exception:
        return
    try:
        mgr = get_plugin_manager()
        mgr.discover_and_load()
        loaded = mgr._plugins.get("MyMemory")
        manifest = (
            loaded.manifest if loaded is not None else PluginManifest(name="MyMemory")
        )
        ctx = PluginContext(manifest, mgr)
        ctx.register_command(
            "digest",
            _slash_off_loop(digest_slash.handle_digest),
            description=(
                "Force a digest run, manage bookmark, or estimate/run history backfill"
            ),
            args_hint="[status|bookmark|history|help]",
        )
        ctx.register_command(
            "weekly",
            _slash_off_loop(weekly_slash.handle_weekly),
            description="Weekly memory: ui / update / close / reopen",
            args_hint="[ui|update [week]|close [week]|reopen [week]|help]",
        )
        from .monthly.monthly_actions import handle_monthly

        ctx.register_command(
            "monthly",
            _slash_off_loop(handle_monthly),
            description="Monthly guidance: update / show",
            args_hint="[update [YYYY-MM]|show [YYYY-MM]|help]",
        )
    except Exception:
        return


def _bootstrap_background() -> None:
    """Idempotent clock + weekly/retention/embed-cache plugin_load equivalent."""
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    _BOOTSTRAPPED = True
    try:
        from memory_staging import migrate_all_weekly_files

        home = digest.get_hermes_home()
        migrate_all_weekly_files(home)
    except Exception:
        pass
    digest.start_digest_clock_thread()
    embed_cache.start_embed_cache_clock_thread()
    try:
        weekly_tools.ensure_weekly_tools_registered()
    except Exception:
        pass
    try:
        from .digest import digest_tools

        digest_tools.ensure_digest_tools_registered()
    except Exception:
        pass
    weekly.run_async("plugin_load")
    retention.run_async("plugin_load")


def reset_bootstrap_for_tests() -> None:
    """Let provider tests assert initialize starts clock/weekly/retention once."""
    global _BOOTSTRAPPED
    _BOOTSTRAPPED = False
