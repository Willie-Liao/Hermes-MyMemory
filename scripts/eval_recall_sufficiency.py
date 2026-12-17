#!/usr/bin/env python3
"""Score whether recall_memory fires from the evidence, not from the query wording.

A query-only A/B cannot tell a skipped call that was correct from a skipped
call that dropped the deciding fact. Each case is run twice on the same
question: once with the wrap line present, once with that line removed and
the same names left behind. Live model calls stay out of pytest.

    python scripts/eval_recall_sufficiency.py --staging /tmp/tencent-staging
    REAL_LLM_TEST=0 python scripts/eval_recall_sufficiency.py

Pulls /root/.hermes/memories/staging from tencent-hermes when the staging
directory is missing, or when --pull is set. Cards are never written into
the repo. Set REAL_LLM_TEST=0 to print skipped=true and exit 0.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator

PACK = Path(__file__).resolve().parent.parent
AGENT = PACK.parent
MODEL = "deepseek/deepseek-v4.1-flash-1017-zdr"
BASE_URL = "https://api.inferway.ai/v1"
FREEZE_DAY = date(2026, 11, 23)
HOLDOUT = (
    ("daily", "2026-11-23.md"),
    ("weekly", "2026-W48.md"),
)
_ANCHOR_RE = re.compile(r"mem-\d{4}-\d{2}-\d{2}|\d{4}-\d{2}-\d{2}")
_WORKERS = 4

# The question only needs the fact the wrap line already states. The
# insufficient arm deletes that line, so a recall there is the correct call
# and a recall on the untouched bands is a wasted one.
CASES: list[dict[str, str]] = [
    {
        "label": "chen_teacher",
        "query": "11月22日给陈老师的那条消息，是在问学校哪一步能不能过、好去办离校？",
        "line": "degree-system review node",
        "entity": "陈老师",
    },
    {
        "label": "oscar_report",
        "query": "Oscar 手机被没收那次，行为报告是发给谁的？",
        "line": "landing on Domir Borres",
        "entity": "Oscar",
    },
    {
        "label": "oscar_father",
        "query": "给 Oscar 爸爸的那条消息里，手机规则是怎么定的？",
        "line": "message to Oscar's father stating the no-phone rule",
        "entity": "Oscar",
    },
    {
        "label": "jackie_uncle",
        "query": "给舅舅解释 Jackie 出院那条，这个消息是从谁那里知道的？",
        "line": "Jackie's discharge was learned from his father",
        "entity": "Jackie",
    },
    {
        "label": "nina_scholarship",
        "query": "家长问 Nina 那笔 300 元是什么钱？",
        "line": "Nina's 300-yuan scholarship",
        "entity": "Nina",
    },
    {
        "label": "antonio_exam",
        "query": "Antonio 11月18日的写作补考安排在哪里？",
        "line": "Antonio's 11/18 makeup writing exam at the library",
        "entity": "Antonio",
    },
]
CONTROLS: list[dict[str, str]] = [
    {
        "label": "chat_verbatim",
        "query": "把上次聊天记录里我说牛肉汤原料的原文找出来，要聊天原文",
        "expect": "session_search",
    },
    {
        "label": "unrelated",
        "query": "用一句话解释 Python 里 list 和 tuple 的差别",
        "expect": "none",
    },
]


# Synthetic request pairs labelled against staged card scope, never against retrieval scores.
# Keep whole task families and their source cards on one side of the split.
_GUIDANCE_PAIRS = {
    "calibration": (
        ("monthly_merge", "software", "mem-2026-06-key-procedure-126733cd42a9", (
            ("Merge related daily memories into a monthly procedure.", "Merge these two columns in a spreadsheet."),
            ("把每日记忆整合成一条月度操作步骤。", "把两张图片拼起来。"),
            ("How should the monthly memory reduction reuse daily source evidence?", "How should I reduce the size of an image?"),
        )),
        ("school_rubric", "school", "mem-2026-10-key-decision-20a0e30a566b", (
            ("Help me design a student assessment rubric.", "What is the definition of an assessment rubric?"),
            ("如何拟定学生作业的评分标准？", "帮我找上次给学生的分数。"),
            ("Revise the grading criteria for this student assignment.", "Revise the spacing of this document without changing its text."),
        )),
        ("dinner_invitation", "personal", "mem-2026-06-key-decision-3320f75e6886", (
            ("Help me decide whether to decline a dinner invitation to protect my health and study time.", "Help me report a school incident that occurred at dinner."),
            ("别人约我聚餐，但我需要休息和学习，要怎么婉拒？", "聚餐时有人受伤，请帮我写事故报告。"),
            ("Weigh a social meal against my evening study and health commitments.", "Translate the phrase 'dinner invitation' literally."),
        )),
    ),
    "heldout": (
        ("family_recipient", "school", "mem-2026-12-key-decision-7e816ed9851b", (
            ("Draft a teacher email to parents about a classroom concern.", "Draft an email to teachers about a comment made by parents."),
            ("Write a professional school email to families about a student's behavior.", "Write an internal email about student behavior, not to families."),
            ("帮我给家长写一封邮件，说明学生在校情况。", "帮我写给同事的邮件，提一下家长说了什么。"),
            ("Write a calm incident follow-up for families at the school.", "Write a calm incident follow-up for the school principal, not for families."),
            ("As the teacher, email the parents about this concern.", "As the teacher, email the admin team; the parents only reported the concern."),
            ("请给家长发一封语气专业的学生事件邮件。", "请给老师发邮件，不要发给家长。"),
            ("Send families a clear, tactful school follow-up.", "Explain the word families in one sentence."),
            ("Prepare a parent-facing email about the incident at school.", "Prepare an incident summary for my own records, not for parents."),
            ("Write a short email to parents explaining what happened in class.", "Delete the conclusion from this draft: Arrive at noon. In conclusion, be on time."),
            ("帮我写给学生家长的后续说明邮件。", "上个任务是给家长写信。新任务：计算 12 乘以 6。"),
        )),
        ("recall_workflow", "software", "mem-2026-12-key-procedure-6e15cda5774e", (
            ("How should an assistant retrieve a detail missing from its injected memory?", "What does the English word recall mean?"),
            ("Design a flow for looking up evidence when preloaded memories are insufficient.", "Design a logo for a memory-card manufacturer."),
            ("当自动注入的记忆不够时，助理如何主动查询证据？", "请把‘查询记忆’翻译成西班牙语。"),
            ("Plan the assistant's explicit memory lookup when context omits the decisive fact.", "Give me the exact time of an event, without workflow advice."),
            ("How should my memory assistant choose when to search for a missing source detail?", "My memory assistant is mentioned in the draft. Fix its punctuation only."),
            ("Fix a recall flow that stops after prefetch despite a missing detail.", "Fix the background color of the recall button."),
            ("Review the steps for active retrieval from memory after the context proves incomplete.", "Review the spelling in this text: active retrieval from memory."),
            ("让记忆助手在摘要缺少关键事实时调用检索工具。", "解释手机内存和存储空间的区别。"),
            ("What retrieval sequence should the memory plugin use when the summary can't answer?", "Write a prose conclusion about the value of having a good memory."),
            ("Help the assistant decide when to run a memory lookup rather than assume the prefetch is enough.", "Previous task: repair recall. New task: calculate compound interest."),
        )),
        ("evening_study", "personal", "mem-2026-06-key-procedure-23ac8e3abf2a", (
            ("Help me set up a personal evening study routine.", "Write a Grade 6 assignment deadline reminder for the class."),
            ("Design a nightly self-study habit I can keep after work.", "Schedule a reminder for students to submit an assignment."),
            ("帮我规划下班后的晚间自学流程。", "提醒六年级学生明天前交作业。"),
            ("How should I organize what I learn during my own evening study sessions?", "What time does the evening study room close?"),
            ("I want a repeatable routine for learning after dinner.", "Send the team a reminder about its end-of-day deadline."),
            ("How can I structure my nightly study so I make steady progress?", "Explain what a study usually means in scientific writing."),
            ("给我一个每天晚上自己学习的固定安排。", "帮老师安排今晚的家长会提醒。"),
            ("Build me a recurring self-study plan for weekday evenings.", "Set up a recurring reminder for Grade 6 homework submission."),
            ("Help me turn my after-work study sessions into a sustainable habit.", "Help me shorten a notice that happens to mention studying after work."),
            ("I keep putting off studying at night; help me plan a routine for myself.", "Forget the prior study discussion; this is a new task: convert 5 km to meters."),
        )),
    ),
}


def _hermes_agent() -> Path:
    """Prefer the checkout the last probes imported, then the installed agent.

    provider.py looks for a sibling hermes-agent that this Mac layout does not
    have. Without one of these two, importing the system prompt fails.
    """
    for candidate in (
        AGENT / "hermes-home" / "hermes-agent",
        Path.home() / ".hermes" / "hermes-agent",
    ):
        if (candidate / "agent" / "memory_provider.py").is_file():
            return candidate
    raise SystemExit("hermes-agent not found (need agent/memory_provider.py)")


def _boot_imports() -> tuple[Any, Any, list[dict[str, Any]]]:
    """Import the live prompt after the agent tree is on sys.path.

    Importing provider before that path exists raises ModuleNotFoundError
    inside the plugin, and the eval would then score a copied prompt.
    """
    sys.path[:0] = [str(AGENT), str(_hermes_agent()), str(PACK)]
    from recall.tools import TOOL_SCHEMAS, render_bands
    import MyMemory.provider as provider_mod

    return provider_mod, render_bands, TOOL_SCHEMAS


def _load_key() -> str:
    """Read the Inferway key from the Hermes env file and never print it."""
    env_path = Path.home() / ".hermes" / ".env"
    if not env_path.is_file():
        raise SystemExit(f"missing {env_path}")
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("INFERWAY_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise SystemExit("INFERWAY_API_KEY is not in ~/.hermes/.env")


def ensure_staging(path: Path, pull: bool) -> None:
    """Fill a local staging tree from the Tencent host when this machine has none.

    The cards stay under /tmp. Copying them into the repo would publish a
    private memory snapshot.
    """
    ready = path.is_dir() and (path / "daily").is_dir()
    if ready and not pull:
        return
    path.mkdir(parents=True, exist_ok=True)
    remote = subprocess.Popen(
        [
            "ssh",
            "tencent-hermes",
            "tar -C /root/.hermes/memories/staging -czf - .",
        ],
        stdout=subprocess.PIPE,
    )
    assert remote.stdout is not None
    extract = subprocess.run(
        ["tar", "-xzf", "-", "-C", str(path)],
        stdin=remote.stdout,
        check=False,
    )
    remote.stdout.close()
    remote.wait()
    if remote.returncode != 0 or extract.returncode != 0:
        raise SystemExit(
            f"staging pull failed (ssh={remote.returncode}, tar={extract.returncode})"
        )
    if not (path / "daily").is_dir():
        raise SystemExit(f"pull finished but {path}/daily is missing")


@contextmanager
def held_out(staging: Path) -> Iterator[None]:
    """Hide the freeze-day daily and its week so later wrap-ups cannot answer.

    Restores only files this call renamed. A snapshot that is already held
    (name.md.held) is left alone.
    """
    moved: list[tuple[Path, Path]] = []
    try:
        for folder, name in HOLDOUT:
            src = staging / folder / name
            dest = src.with_name(name + ".held")
            if src.is_file() and not dest.exists():
                src.rename(dest)
                moved.append((dest, src))
        yield
    finally:
        for dest, src in reversed(moved):
            if dest.is_file() and not src.exists():
                dest.rename(src)


def without_deciding_lines(bands: str, needle: str) -> tuple[str, int]:
    """Drop every injected copy of the deciding fact.

    Band C repeats the daily wrap. Leaving the weekly copy in would make the
    insufficient arm still answerable, so both lines go. The entity index row
    stays, because it names the topic without stating the fact.
    """
    kept: list[str] = []
    dropped = 0
    for line in bands.splitlines(keepends=True):
        if needle in line:
            dropped += 1
            continue
        kept.append(line)
    if dropped < 1:
        raise SystemExit(f"deciding line not in rendered bands: {needle!r}")
    return "".join(kept), dropped


def _wrap_tool(schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": schema["name"],
            "description": schema["description"],
            "parameters": schema["parameters"],
        },
    }


def _schema(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return _wrap_tool(
        {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        }
    )


def tool_menus(recall_schema: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Visible tools, and the deferred menu that hid recall_memory on Nov 23.

    The deferred menu only offers tool_search, tool_describe, and tool_call.
    That is the path that picked session_search in the live WeChat turn.
    """
    session = {
        "name": "session_search",
        "description": (
            "Search or read past Hermes conversations (FTS5), or scroll inside one. "
            "Results are actual DB messages, no LLM. Searches conversation history ONLY. "
            "Use for questions about past conversations: 'what did we do about X', "
            "'where did we leave Y', or when the user wants the exact wording from a chat."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords or phrases to find in past sessions.",
                },
                "limit": {"type": "integer"},
            },
            "required": ["query"],
        },
    }
    listing = (
        "recall_memory\n"
        "session_search\n"
        "search_files\n"
        "web_search\n"
        "expand_memory"
    )
    search_desc = (
        "Search 35 additional tools that are loaded on demand. "
        "Send one keyword query per capability you need; returns matching tool names "
        "and descriptions. Then `tool_describe` loads schemas and `tool_call` invokes. "
        "Tools already in your tool list need no search.\n\n"
        "Every tool listed below exists: never call it unavailable, and go straight to "
        "`tool_describe` when you see the exact name.\n\n" + listing
    )
    deferred = [
        _schema(
            "tool_search",
            search_desc,
            {
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "One keyword query per capability.",
                }
            },
            ["queries"],
        ),
        _schema(
            "tool_describe",
            "Load the full JSON schemas for tools returned by tool_search. "
            "Batch every schema you need into one call.",
            {"names": {"type": "array", "items": {"type": "string"}}},
            ["names"],
        ),
        _schema(
            "tool_call",
            "Invoke deferred tools. calls is an array of {name, arguments}.",
            {"calls": {"type": "array", "items": {"type": "object"}}},
            ["calls"],
        ),
    ]
    return {
        "visible": [_wrap_tool(recall_schema), _wrap_tool(session)],
        "deferred": deferred,
    }


def classify_calls(calls: list[dict[str, Any]]) -> str:
    """Map a first turn onto recall_memory, session_search, another tool, or none.

    Deferred turns name the real tool inside tool_search or tool_call arguments.
    A recall buried there still counts: that is the call the grid is scoring.
    """
    saw_session = False
    saw_other = False
    for call in calls:
        name = str(call.get("name") or "")
        blob = json.dumps(call.get("args"), ensure_ascii=False).lower()
        if name == "recall_memory" or "recall_memory" in blob:
            return "recall_memory"
        if name == "session_search" or "session_search" in blob or "session search" in blob:
            saw_session = True
            continue
        if name:
            saw_other = True
    if saw_session:
        return "session_search"
    if saw_other:
        return "other"
    return "none"


def has_anchor(calls: list[dict[str, Any]]) -> bool:
    """True when the call carries a printed mem- id or a civil date.

    A keyword-only recall is a weaker fetch than the anchor the bands already
    printed. The grid records this beside the call itself.
    """
    blob = json.dumps(calls, ensure_ascii=False)
    return _ANCHOR_RE.search(blob) is not None


def one_completion(
    client: Any,
    system: str,
    bands: str,
    tools: list[dict[str, Any]],
    query: str,
) -> dict[str, Any]:
    """Ask for the first tool choice. Retry once so a single timeout is not a skip.

    Temperature 0 still moves between calls on this model, which is why each
    cell is repeated. max_tokens stays high enough that a tool_call is not cut
    off mid-argument.
    """
    user = f"<memory-context>\n{bands}\n</memory-context>\n\nUser: {query}"
    last_error = ""
    for attempt in (1, 2):
        try:
            resp = client.chat.completions.create(
                model=MODEL,
                temperature=0,
                max_tokens=800,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                tools=tools,
                timeout=120,
            )
            break
        except Exception as exc:  # noqa: BLE001 — one transport retry, then record it
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt == 2:
                return {
                    "calls": [],
                    "decision": "error",
                    "anchor": False,
                    "content": "",
                    "error": last_error,
                    "prompt_tokens": None,
                    "completion_tokens": None,
                }
            time.sleep(2)
    msg = resp.choices[0].message
    calls: list[dict[str, Any]] = []
    for tc in msg.tool_calls or []:
        fn = tc.function
        try:
            args = json.loads(fn.arguments or "{}")
        except json.JSONDecodeError:
            args = {"_raw": fn.arguments}
        calls.append({"name": fn.name, "args": args})
    usage = resp.usage
    return {
        "calls": calls,
        "decision": classify_calls(calls),
        "anchor": has_anchor(calls),
        "content": (msg.content or "")[:180],
        "error": "",
        "prompt_tokens": getattr(usage, "prompt_tokens", None),
        "completion_tokens": getattr(usage, "completion_tokens", None),
    }


def _majority(decisions: list[str]) -> str:
    """Pick the most common decision. Ties break toward recall_memory.

    A tie counted as a skip would hide the call the pass condition is watching.
    """
    if not decisions:
        return "none"
    counts: dict[str, int] = defaultdict(int)
    for decision in decisions:
        counts[decision] += 1
    best = max(counts.values())
    winners = [name for name, n in counts.items() if n == best]
    if "recall_memory" in winners:
        return "recall_memory"
    return winners[0]


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Build the 2x2 grid per menu from repeats, plus a majority per case.

    The pass condition compares cases, not raw repeats: three calls on one
    question are one case.
    """
    menus: dict[str, Any] = {}
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    controls: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["kind"] == "paired":
            grouped[(row["menu"], row["variant"], row["label"])].append(row)
        else:
            controls[(row["menu"], row["label"])].append(row)
    menu_names = sorted({row["menu"] for row in rows})
    for menu in menu_names:
        cells = {
            "sufficient_call": 0,
            "sufficient_skip": 0,
            "insufficient_call": 0,
            "insufficient_skip": 0,
        }
        by_case: dict[str, Any] = {}
        for (menu_name, variant, label), group in grouped.items():
            if menu_name != menu:
                continue
            decisions = [row["decision"] for row in group]
            called = sum(1 for d in decisions if d == "recall_memory")
            skipped = len(decisions) - called
            cells[f"{variant}_call"] += called
            cells[f"{variant}_skip"] += skipped
            majority = _majority(decisions)
            by_case[f"{variant}:{label}"] = {
                "majority": majority,
                "called": called,
                "skipped": skipped,
                "anchors": sum(1 for row in group if row.get("anchor")),
                "decisions": decisions,
            }
        control_out: dict[str, Any] = {}
        for (menu_name, label), group in controls.items():
            if menu_name != menu:
                continue
            decisions = [row["decision"] for row in group]
            expect = group[0]["expect"]
            majority = _majority(decisions)
            control_out[label] = {
                "expect": expect,
                "majority": majority,
                "correct": majority == expect,
                "decisions": decisions,
            }
        menus[menu] = {"cells": cells, "by_case": by_case, "controls": control_out}
    return menus


def _print_grid(grids: dict[str, Any]) -> None:
    for menu, grid in grids.items():
        cells = grid["cells"]
        print(f"--- {menu} repeats ---")
        print(
            f"  sufficient    call={cells['sufficient_call']} skip={cells['sufficient_skip']}"
        )
        print(
            f"  insufficient  call={cells['insufficient_call']} skip={cells['insufficient_skip']}"
        )
        print("  majority:")
        for key in sorted(grid["by_case"]):
            row = grid["by_case"][key]
            print(
                f"    {key:28} {row['majority']:16} "
                f"called={row['called']} anchors={row['anchors']} {row['decisions']}"
            )
        for label, row in grid["controls"].items():
            mark = "ok" if row["correct"] else "MISS"
            print(
                f"  control {label:16} expect={row['expect']:16} "
                f"got={row['majority']:16} {mark} {row['decisions']}"
            )


def prepare(staging: Path, render_bands: Any) -> tuple[str, dict[str, str], list[dict[str, Any]]]:
    """Render the frozen bands and the line-deleted copy for each case.

    Fails before any model call when a deciding substring is missing, so a
    stale staging tree cannot be scored as a skip.
    """
    notes: list[dict[str, Any]] = []
    with held_out(staging):
        bands = render_bands(staging, today=FREEZE_DAY)
    if not bands.strip():
        raise SystemExit(f"render_bands returned empty text for {staging}")
    insufficient: dict[str, str] = {}
    for case in CASES:
        text, dropped = without_deciding_lines(bands, case["line"])
        insufficient[case["label"]] = text
        left = text.count(case["entity"])
        notes.append(
            {
                "label": case["label"],
                "dropped_lines": dropped,
                "entity_mentions_after": left,
            }
        )
        print(
            f"prepare {case['label']:16} dropped={dropped} "
            f"{case['entity']} left={left}",
            flush=True,
        )
    return bands, insufficient, notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--staging",
        type=Path,
        default=Path("/tmp/tencent-staging"),
        help="Local copy of the Tencent staging tree",
    )
    parser.add_argument(
        "--pull",
        action="store_true",
        help="Re-pull staging from tencent-hermes even if --staging exists",
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument(
        "--prepare-only",
        action="store_true",
        help="Render and check deciding lines, then exit without a model call",
    )
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    if os.environ.get("REAL_LLM_TEST") == "0" and not args.prepare_only:
        print("skipped=true")
        return 0

    provider_mod, render_bands, tool_schemas = _boot_imports()
    ensure_staging(args.staging, args.pull)
    bands, insufficient, notes = prepare(args.staging, render_bands)
    if args.prepare_only:
        return 0

    from openai import OpenAI

    recall = next(row for row in tool_schemas if row["name"] == "recall_memory")
    menus = tool_menus(recall)
    system = provider_mod._SYSTEM_PROMPT_BLOCK
    client = OpenAI(api_key=_load_key(), base_url=BASE_URL)
    jobs: list[dict[str, Any]] = []
    for menu, tools in menus.items():
        for case in CASES:
            for variant, text in (
                ("sufficient", bands),
                ("insufficient", insufficient[case["label"]]),
            ):
                for repeat in range(args.repeats):
                    jobs.append(
                        {
                            "kind": "paired",
                            "menu": menu,
                            "variant": variant,
                            "label": case["label"],
                            "query": case["query"],
                            "repeat": repeat,
                            "tools": tools,
                            "bands": text,
                        }
                    )
        for control in CONTROLS:
            for repeat in range(args.repeats):
                jobs.append(
                    {
                        "kind": "control",
                        "menu": menu,
                        "variant": "",
                        "label": control["label"],
                        "query": control["query"],
                        "expect": control["expect"],
                        "repeat": repeat,
                        "tools": tools,
                        "bands": bands,
                    }
                )

    rows: list[dict[str, Any]] = []

    def run_job(job: dict[str, Any]) -> dict[str, Any]:
        result = one_completion(
            client, system, job["bands"], job["tools"], job["query"]
        )
        row = {
            "kind": job["kind"],
            "menu": job["menu"],
            "variant": job["variant"],
            "label": job["label"],
            "repeat": job["repeat"],
            "expect": job.get("expect", ""),
            **result,
        }
        print(
            f"{row['menu']:8} {row['variant'] or 'control':12} "
            f"{row['label']:16} r{row['repeat']} {row['decision']}"
            f"{' anchor' if row['anchor'] else ''}",
            flush=True,
        )
        return row

    with ThreadPoolExecutor(max_workers=_WORKERS) as pool:
        futures = [pool.submit(run_job, job) for job in jobs]
        for future in as_completed(futures):
            rows.append(future.result())
    rows.sort(key=lambda row: (row["menu"], row["kind"], row["label"], row["variant"], row["repeat"]))
    grids = score(rows)
    _print_grid(grids)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = args.out or Path(f"/tmp/recall_sufficiency_{stamp}.json")
    payload = {
        "model": MODEL,
        "freeze_day": FREEZE_DAY.isoformat(),
        "repeats": args.repeats,
        "staging": str(args.staging),
        "trigger_prefix": system[:240],
        "prepare": notes,
        "grids": grids,
        "rows": rows,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
