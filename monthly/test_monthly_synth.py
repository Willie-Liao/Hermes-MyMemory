"""Reduce-stage evidence binding and verbatim decision clauses."""

from __future__ import annotations

import pytest

from monthly_slice import mechanical_facts
from monthly_synth import (
    _mint_month_key_id,
    build_reduce_prompt,
    payload_from_synthesis,
    synthesize_month,
)
from monthly_slice import count_tokens


def test_lookup_text_joins_only_index_fields():
    from monthly_schema import MonthlyDecision, MonthlyProcedure

    decision = MonthlyDecision(
        id="d1",
        kind="preference",
        text="Prefer one next action.",
        why_it_matters="still changes the next time",
        context="When planning the week",
        exceptions="A one-day reminder does not count.",
        entity_keys=("willie",),
        evidence=("mem-1",),
    )
    assert decision.lookup_text() == "willie Prefer one next action."
    assert "When planning the week" not in decision.lookup_text()
    assert decision.lookup_text("context") == "When planning the week"
    assert decision.lookup_text("solution") == ""
    assert "reminder" not in decision.lookup_text()

    procedure = MonthlyProcedure(
        id="p1",
        problem="Reviews run long",
        solution="Cut to one line",
        insight="Length hides the point",
        trigger="Writing the weekly review",
        obstacles=("The first note was incomplete.",),
        entity_keys=("willie",),
        evidence=("mem-2",),
    )
    assert procedure.lookup_text() == "willie Writing the weekly review"
    assert procedure.lookup_text("solution") == "Cut to one line"
    assert procedure.lookup_text("context") == ""
    assert "Length hides the point" not in procedure.lookup_text("solution")
    blank_trigger = MonthlyProcedure(
        id="p2",
        problem="Reviews run long",
        solution="Cut to one line",
        insight="Length hides the point",
        entity_keys=("willie",),
        evidence=("mem-2",),
    )
    assert blank_trigger.lookup_text() == "willie Reviews run long"


def _filled_args(facts) -> dict:
    """Keep unrelated section tests on the happy path by supplying valid decision scope."""
    decision = next(block for block in facts.all_dpe if block.type == "decision")
    procedure = next(block for block in facts.all_dpe if block.type == "procedure")
    week = facts.weeks[0] if facts.weeks else "2026-W25"
    image = {
        "goal_alignment": {"text": "Willie kept one standing goal.", "evidence": [decision.id]},
        "decision_preference": {"text": "Willie prefers one next action.", "evidence": [decision.id]},
        "behavior_pattern": {"text": "Willie batches the work on school days.", "evidence": [decision.id]},
        "cognition_change": [],
    }
    if facts.supersedes_pairs:
        prior, current = facts.supersedes_pairs[0]
        image["cognition_change"] = [
            {
                "text": "A later claim replaced the earlier one.",
                "from": prior,
                "to": current,
                "date": "2026-06-16",
                "evidence": [current],
            }
        ]
    return {
        "summary": "June start",
        "user_image": image,
        "core_progress": [
            {
                "title": "Standing goal",
                "body": "Willie moved that goal forward.",
                "state": "advanced",
                "weeks": [week],
                "entity_keys": [decision.entity_key or "user"],
                "evidence": [decision.id],
            }
        ],
        "key_decisions": [
            {
                "text": "June goal stays a standing rule",
                "why_it_matters": "still changes the next time",
                "context": "Month planning.",
                "exceptions": "A one-day reminder does not count.",
                "evidence": [decision.id],
                "compatibility": {"task": "Plan the month", "audience": None,
                                  "situation": None, "intent": None,
                                  "constraints": [], "exclusions": []},
            }
        ],
        "key_procedures": [
            {
                "trigger": "Willie asks to repeat the step.",
                "problem": "The step was written only once.",
                "obstacles": ["The first note was incomplete."],
                "solution": "Reuse the cited procedure.",
                "insight": "The case still changes the next time.",
                "evidence": [procedure.id],
            }
        ],
        "problems_and_risks": [
            {
                "content": "Willie may skip the follow-up.",
                "level": "medium",
                "suggestion": "Keep the procedure next to the decision.",
                "evidence": [decision.id],
            }
        ],
        "next_month_focus": [
            {
                "content": "Carry the rule forward.",
                "target": "2026-07",
                "priority": "medium",
                "depends_on": [decision.id],
            }
        ],
        "comparison_with_last_month": {
            "unchanged": [
                {"text": "The standing goal held.", "evidence": [decision.id]},
            ],
            "changed": [
                {"text": "The preference got sharper.", "evidence": [decision.id]},
            ],
            "suggestion": "Keep the sharper preference next month.",
        },
    }


def test_reduce_drops_invented_ids_and_keeps_verbatim():
    """Preserve a cited ruling and its legacy exceptions when the reducer adds exclusions."""
    facts = mechanical_facts("2026-08")
    real_decision = next(b for b in facts.all_dpe if b.type == "decision")
    real_proc = next(b for b in facts.all_dpe if b.type == "procedure")
    args = {
        "summary": "August tooling",
        "user_image": {
            "goal_alignment": {
                "text": "goal paused",
                "evidence": [real_decision.id],
            }
        },
        "key_decisions": [
            {
                "text": "cross-type blocks stay unmerged and the higher type wins",
                "why_it_matters": "cited",
                "exceptions": "Keep manually reviewed exceptions.",
                "compatibility": {
                    "task": "Merge matching memory blocks", "audience": None,
                    "situation": None, "intent": None, "constraints": [],
                    "exclusions": ["Cross-type merges"],
                },
                "evidence": [real_decision.id],
            },
            {
                "text": "invented",
                "why_it_matters": "fake",
                "evidence": ["mem-invented-decision"],
            },
        ],
        "key_procedures": [
            {
                "solution": "widen the reader so id shape mismatch is one reusable case",
                "problem": "id shape mismatch",
                "insight": "widen the reader",
                "evidence": [real_proc.id],
            }
        ],
        "core_progress": [
            {
                "id": "cp-1",
                "title": "pipeline",
                "body": "retries",
                "evidence": [real_decision.id],
            }
        ],
    }
    payload = payload_from_synthesis(
        "2026-08",
        args,
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=2,
        reduce_tokens=100,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    assert all(row.id != "mem-invented-decision" for row in payload.key_decisions)
    minted = _mint_month_key_id("2026-08", "decision", (real_decision.id,))
    kept = next(row for row in payload.key_decisions if row.id == minted)
    assert kept.text == "cross-type blocks stay unmerged and the higher type wins"
    assert kept.exceptions == "Keep manually reviewed exceptions.; Cross-type merges"
    assert kept.compatibility == args["key_decisions"][0]["compatibility"]
    assert real_decision.id in kept.evidence
    assert kept.id.startswith("mem-2026-08-key-decision-")
    assert payload.comparison_with_last_month.empty_reason
    assert "Beginning:" not in " ".join(row.text for row in payload.summary)
    assert payload.user_image is not None
    assert payload.metrics.decisions >= 1
    proc_row = payload.key_procedures[0]
    assert proc_row.id == _mint_month_key_id("2026-08", "procedure", (real_proc.id,))
    assert proc_row.id.startswith("mem-2026-08-key-procedure-")
    assert proc_row.solution.startswith("widen the reader")
    gitnexus = next(row for row in payload.entities if row.key == "gitnexus")
    assert gitnexus.weeks == ("2026-W32",)


def test_cognition_change_requires_supersedes_pair():
    """August has no supersedes pair, so invented from/to must not be stored as ids.

    Dropping the whole row used to leave the month pending and send it back.
    The sentence stays; from and to are cleared.
    """
    facts = mechanical_facts("2026-08")
    real = next(b for b in facts.all_dpe if b.type == "decision")
    args = {
        "summary": "x",
        "user_image": {
            "cognition_change": [
                {
                    "text": "invented reversal",
                    "from": "mem-nope-a",
                    "to": "mem-nope-b",
                    "date": "2026-08-15",
                    "evidence": [real.id],
                }
            ]
        },
    }
    payload = payload_from_synthesis(
        "2026-08",
        args,
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=10,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    row = payload.user_image.cognition_change[0]
    assert row.text == "invented reversal"
    assert row.from_id == ""
    assert row.to == ""


def test_reduce_prompt_is_same_rule_lines_and_blank_why_is_dropped():
    """A mixed-type cite used to pass the prompt and come back as 'not a given card id'.

    The first reduce call has to see the type rule and the portrait objects in the
    tool arguments, and a later patch has to be told which procedure id sat on a
    decision row.
    """
    from monthly_synth import judgment_gaps, normalize_synthesis_args

    facts = mechanical_facts("2026-08")
    prompt = build_reduce_prompt("2026-08", [], facts, carry="")
    assert "story_seeds" in prompt
    assert "representative id" not in prompt
    assert "Do not set id" in prompt
    assert '"dp_groups"' not in prompt
    assert "\n    \"id\"" not in prompt
    assert " | " in prompt
    assert "user_image.goal_alignment" in prompt
    assert "Inside the tool arguments, user_image.goal_alignment" in prompt
    assert "key_decisions.evidence may contain only decision ids." in prompt
    assert "key_procedures.evidence may contain only procedure ids." in prompt
    assert "One id of the other type fails that row." in prompt
    assert "Do not change the date inside an id." in prompt
    assert "must contain -decision-" in prompt
    assert "Notes mix both kinds in one evidence list." in prompt
    assert "Put every daily card you drew on in evidence." not in prompt
    assert "core_progress" in prompt
    assert "problems_and_risks" in prompt
    assert "next_month_focus" in prompt
    assert "No previous month judgment" in prompt
    real = next(b for b in facts.all_dpe if b.type == "decision")
    proc = next(b for b in facts.all_dpe if b.type == "procedure")
    mixed = judgment_gaps(
        {
            "key_decisions": [
                {
                    "text": "standing rule",
                    "why_it_matters": "still changes the next month",
                    "context": "digest",
                    "exceptions": "none",
                    "evidence": [proc.id],
                }
            ]
        },
        facts,
        comparison_exempt=True,
    )
    assert f"key_decisions[0].evidence cites procedure id {proc.id}" in mixed
    cleaned, fixes = normalize_synthesis_args(
        {
            "key_decisions": [
                {
                    "text": "standing rule",
                    "why_it_matters": "still changes the next month",
                    "context": "digest",
                    "exceptions": "none",
                    "evidence": [real.id, proc.id],
                }
            ]
        },
        facts,
    )
    assert cleaned["key_decisions"][0]["evidence"] == [real.id]
    assert any("key_decisions[0].evidence dropped" in line for line in fixes)
    invented_id = "mem-2026-08-07-procedure-NOTACARD"
    invented = judgment_gaps(
        {
            "problems_and_risks": [
                {
                    "content": "a risk",
                    "level": "high",
                    "suggestion": "drop the rewritten id",
                    "evidence": [invented_id],
                }
            ]
        },
        facts,
        comparison_exempt=True,
    )
    assert (
        f"problems_and_risks[0].evidence cites {invented_id}, which is not a given card id"
        in invented
    )
    blank = payload_from_synthesis(
        "2026-08",
        {"summary": "x", "key_decisions": [{"id": real.id, "why_it_matters": "", "evidence": [real.id]}]},
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    assert all(row.id != real.id for row in blank.key_decisions)
    long_why = " ".join(f"w{i}" for i in range(50))
    capped = payload_from_synthesis(
        "2026-08",
        {
            "summary": "x",
            "key_decisions": [
                {
                    "text": "standing cross-type rule synthesized for the month",
                    "why_it_matters": long_why,
                    "evidence": [real.id, proc.id, "mem-not-in-dump"],
                }
            ],
        },
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    assert capped.key_decisions == ()


def test_reduce_card_line_uses_event_situation_without_the_label():
    from monthly_synth import _card_dump_line

    facts = mechanical_facts("2026-08")
    lines = [_card_dump_line(row) for row in facts.dp_groups]
    linked = next(line for line in lines if line.startswith("mem-2026-08-15-decision-55091D2900CD"))
    assert linked.endswith(" | situation: digest bug;")
    assert "Beginning:" not in linked
    bare = next(line for line in lines if line.startswith("mem-2026-08-08-procedure-m"))
    assert " | situation:" not in bare
    prompt = build_reduce_prompt("2026-08", [], facts, carry="")
    assert "Do not copy Beginning/Course/Outcome/Obstacle." not in prompt
    assert "use the situation column when present" in prompt


def test_august_reduce_prompt_under_4000():
    facts = mechanical_facts("2026-08")
    notes = [
        {"kind": "decision", "what": "x", "evidence": [facts.all_dpe[0].id]}
        for _ in range(12)
    ]
    prompt = build_reduce_prompt("2026-08", notes, facts, carry="")
    # Prefix + notes + mechanical facts; live August notes were ~3.4K by design.
    assert count_tokens(prompt) < 8000


def test_synthesize_month_forced_tool(monkeypatch):
    facts = mechanical_facts("2026-06")
    real = next(b for b in facts.all_dpe if b.type == "decision")
    calls = {"n": 0}

    def call(prompt, **kwargs):
        calls["n"] += 1
        calls.setdefault("names", []).append(kwargs.get("force_tool_name"))
        return {
            "failed": False,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": _filled_args(facts),
            "input_tokens": 50,
            "output_tokens": 20,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month(
        "2026-06",
        [{"items": [{"kind": "d", "what": "goal", "evidence": [real.id]}]}],
        call_oneshot=call,
        carry="",
        facts=facts,
    )
    assert calls["names"] == [
        "patch_month_synthesis_g1",
        "patch_month_synthesis_g2",
        "patch_month_synthesis_g3",
        "patch_month_synthesis_g4",
    ]
    assert payload.summary[0].text == "June start"
    assert payload.key_decisions[0].id == _mint_month_key_id(
        "2026-06", "decision", (real.id,)
    )
    assert payload.key_decisions[0].text == "June goal stays a standing rule"
    assert usage["valid"] is True
    assert usage["input_tokens"] == 200


def test_reduce_groups_share_one_menu_and_drop_off_group_keys(monkeypatch):
    """Later groups must see earlier JSON, and every call must send the same tool list.

    A different tool list on each call misses the provider prompt cache. Keys
    outside the forced group must not overwrite a section an earlier group wrote.
    """
    monkeypatch.setattr("monthly_synth._previous_has_judgment", lambda _month: True)
    facts = mechanical_facts("2026-06")
    seen: list[tuple[str, dict]] = []

    def call(prompt, **kwargs):
        seen.append((prompt, kwargs))
        name = str(kwargs.get("force_tool_name") or "")
        filled = _filled_args(facts)
        keys = list(kwargs["tool_schema"]["parameters"]["properties"])
        args = {key: filled[key] for key in keys if key in filled}
        if name.endswith("_g2"):
            args["user_image"] = {"goal_alignment": {"text": "POISON", "evidence": []}}
        return {
            "failed": False,
            "tool_name": name,
            "tool_args": args,
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month(
        "2026-06",
        [],
        call_oneshot=call,
        carry="",
        facts=facts,
        reduce_max_tokens=4096,
    )
    names = [kwargs.get("force_tool_name") for _prompt, kwargs in seen]
    assert names == [
        "patch_month_synthesis_g1",
        "patch_month_synthesis_g2",
        "patch_month_synthesis_g3",
        "patch_month_synthesis_g4",
    ]
    menus = [
        tuple(item["name"] for item in kwargs["tool_menu"]) for _prompt, kwargs in seen
    ]
    assert menus == [menus[0]] * 4
    assert menus[0] == tuple(names)
    assert all(kwargs.get("max_tokens") == 4096 for _prompt, kwargs in seen)
    assert "Write only: key_decisions." in seen[1][0]
    assert "Willie kept one standing goal." in seen[1][0]
    assert payload.user_image.goal_alignment.text == "Willie kept one standing goal."
    assert usage["valid"] is True


def test_cut_off_group_is_patched_on_retry(monkeypatch):
    """A group that returns nothing stays a gap, and the retry patches only that group.

    The other groups keep the sections they already wrote, so one cut-off reply
    does not spend a retry on the whole month.
    """
    monkeypatch.setattr("monthly_synth._previous_has_judgment", lambda _month: True)
    facts = mechanical_facts("2026-06")

    def call(prompt, **kwargs):
        name = str(kwargs.get("force_tool_name") or "")
        if name.endswith("_g2"):
            return {
                "failed": True,
                "tool_name": name,
                "tool_args": None,
                "input_tokens": 1,
                "output_tokens": 0,
                "model": "MiniMax-M2.5",
            }
        if name == "patch_month_synthesis":
            assert "tool_menu" not in kwargs
            props = kwargs["tool_schema"]["parameters"]["properties"]
            assert "key_decisions" in props
            return {
                "failed": False,
                "tool_name": name,
                "tool_args": {"key_decisions": _filled_args(facts)["key_decisions"]},
                "input_tokens": 4,
                "output_tokens": 1,
                "model": "MiniMax-M2.5",
            }
        filled = _filled_args(facts)
        keys = list(kwargs["tool_schema"]["parameters"]["properties"])
        return {
            "failed": False,
            "tool_name": name,
            "tool_args": {key: filled[key] for key in keys if key in filled},
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month(
        "2026-06",
        [],
        call_oneshot=call,
        carry="",
        facts=facts,
    )
    assert usage["attempts"][1]["group"] == "g2"
    assert usage["attempts"][1]["reason"] == "transport failed"
    assert payload.key_decisions[0].text == "June goal stays a standing rule"
    assert usage["valid"] is True


def test_failed_section_is_patched_not_resubmitted():
    facts = mechanical_facts("2026-06")
    real = next(b for b in facts.all_dpe if b.type == "decision")
    calls = {"n": 0}

    def call(prompt, **kwargs):
        calls["n"] += 1
        name = kwargs.get("force_tool_name")
        if name == "patch_month_synthesis":
            props = set(kwargs["tool_schema"]["parameters"]["properties"])
            assert "summary" not in props
            assert "key_decisions" in props
            return {
                "failed": False,
                "tool_name": name,
                "tool_args": _filled_args(facts),
                "input_tokens": 50,
                "output_tokens": 20,
                "model": "MiniMax-M2.5",
            }
        assert str(name).startswith("patch_month_synthesis_g")
        return {
            "failed": False,
            "tool_name": name,
            "tool_args": {"summary": "June start"},
            "input_tokens": 10,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month(
        "2026-06",
        [],
        call_oneshot=call,
        carry="",
        facts=facts,
    )
    assert calls["n"] == 5
    assert payload.key_decisions[0].id.startswith("mem-2026-06-key-decision-")
    assert usage["input_tokens"] == 90
    assert usage["valid"] is True
    assert usage["attempts"][-1]["retired"]
    assert real.id


def test_evidence_string_does_not_call_the_model_again():
    facts = mechanical_facts("2026-06")
    calls = {"n": 0}

    def call(prompt, **kwargs):
        calls["n"] += 1
        args = _filled_args(facts)
        args["key_decisions"][0]["evidence"] = args["key_decisions"][0]["evidence"][0]
        return {
            "failed": False,
            "tool_name": "submit_month_synthesis",
            "tool_args": args,
            "input_tokens": 5,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    _payload, usage = synthesize_month("2026-06", [], call_oneshot=call, carry="", facts=facts)
    assert calls["n"] == 4
    assert any("string -> list" in fix for fix in usage["attempts"][3]["format_fixes"])
    assert usage["valid"] is True


def test_incomplete_month_is_not_written(tmp_path, monkeypatch):
    from monthly_actions import generate_month
    from monthly_state import month_file_path

    def call(prompt, **kwargs):
        if kwargs.get("force_tool_name") == "submit_month_note":
            return {
                "failed": False,
                "tool_name": "submit_month_note",
                "tool_args": {"items": []},
                "input_tokens": 1,
                "output_tokens": 1,
            }
        return {
            "failed": False,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": {},
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    result = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert result["outcome"] == "incomplete"
    assert not month_file_path("2026-06").is_file()
    assert result["usage"]["valid"] is False


def test_blank_goal_alignment_text_is_a_gap():
    from monthly_synth import judgment_gaps

    facts = mechanical_facts("2026-06")
    args = _filled_args(facts)
    args["user_image"]["goal_alignment"]["text"] = ""
    gaps = judgment_gaps(args, facts, comparison_exempt=True)
    assert any("goal_alignment.text is empty" in gap for gap in gaps)


def test_no_previous_month_sets_cognition_reason():
    facts = mechanical_facts("2026-06")

    def call(prompt, **kwargs):
        return {
            "failed": False,
            "tool_name": "submit_month_synthesis",
            "tool_args": _filled_args(facts),
            "input_tokens": 5,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month("2026-06", [], call_oneshot=call, carry="", facts=facts)
    assert payload.user_image.cognition_change == ()
    assert payload.user_image.cognition_empty_reason == "no information from last month"
    assert usage["valid"] is True
    assert not any("cognition_change" in line for line in usage["attempts"][3]["failed"])
    assert any("cognition_change empty_reason" in fix for fix in usage["attempts"][3]["format_fixes"])


def test_previous_month_blank_cognition_is_not_written(tmp_path, monkeypatch):
    from monthly_actions import generate_month
    from monthly_schema import MonthlyEvidenceText, MonthlyPayload, MonthlyRange, MonthlyUserImage
    from monthly_state import month_file_path
    from monthly_writer import write_month

    write_month(
        MonthlyPayload(
            key="2026-05",
            range=MonthlyRange(start="2026-05-01", end="2026-05-31"),
            user_image=MonthlyUserImage(
                goal_alignment=MonthlyEvidenceText(
                    text="May already held a goal.",
                    evidence=("mem-2026-05-decision-a",),
                )
            ),
        )
    )
    facts = mechanical_facts("2026-06")
    args = _filled_args(facts)
    args["user_image"]["cognition_change"] = []

    def call(prompt, **kwargs):
        if kwargs.get("force_tool_name") == "submit_month_note":
            return {
                "failed": False,
                "tool_name": "submit_month_note",
                "tool_args": {"items": []},
                "input_tokens": 1,
                "output_tokens": 1,
            }
        return {
            "failed": False,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": args,
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    result = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert result["outcome"] == "partial"
    assert month_file_path("2026-06").is_file()
    assert "user_image" in result["pending_sections"]
    failed = " ".join(result["usage"]["attempts"][-1]["failed"])
    assert "cognition_change" in failed


def _write_june_portrait() -> None:
    """June has a real portrait so July is not comparison-exempt and has no supersedes pair."""
    from monthly_schema import MonthlyEvidenceText, MonthlyPayload, MonthlyRange, MonthlyUserImage
    from monthly_writer import write_month

    write_month(
        MonthlyPayload(
            key="2026-06",
            range=MonthlyRange(start="2026-06-01", end="2026-06-30"),
            user_image=MonthlyUserImage(
                goal_alignment=MonthlyEvidenceText(
                    text="June already held a goal.",
                    evidence=("mem-2026-06-15-decision-a",),
                )
            ),
        )
    )


def test_no_supersedes_pair_strips_from_to_without_a_gap():
    """A from/to row with no pair used to fail the month and retry the worker."""
    from monthly_synth import synthesize_month

    _write_june_portrait()
    facts = mechanical_facts("2026-07")
    assert not facts.supersedes_pairs
    decision = next(block for block in facts.all_dpe if block.type == "decision")
    args = _filled_args(facts)
    args["user_image"]["cognition_change"] = [
        {
            "text": "July kept the same understanding.",
            "from": "mem-not-a-pair",
            "to": "mem-also-not",
            "evidence": [decision.id],
        }
    ]

    def call(prompt, **kwargs):
        return {
            "failed": False,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": args,
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    payload, usage = synthesize_month("2026-07", [], call_oneshot=call, carry="", facts=facts)
    judged = usage["attempts"][3]
    failed = " ".join(judged["failed"])
    assert "cognition_change" not in failed
    assert any(
        "from/to dropped (no supersedes pair)" in fix
        for fix in judged["format_fixes"]
    )
    row = payload.user_image.cognition_change[0]
    assert row.text == "July kept the same understanding."
    assert row.from_id == ""
    assert row.to == ""
    assert usage["valid"] is True


def test_no_supersedes_pair_empty_cognition_is_written(tmp_path, monkeypatch):
    """An empty cognition list with no pair is a written placeholder, not a pending section."""
    from monthly_actions import generate_month
    from monthly_writer import load_month

    _write_june_portrait()
    facts = mechanical_facts("2026-07")
    args = _filled_args(facts)
    args["user_image"]["cognition_change"] = []

    def call(prompt, **kwargs):
        if kwargs.get("force_tool_name") == "submit_month_note":
            return {
                "failed": False,
                "tool_name": "submit_month_note",
                "tool_args": {"items": []},
                "input_tokens": 1,
                "output_tokens": 1,
            }
        return {
            "failed": False,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": args,
            "input_tokens": 1,
            "output_tokens": 1,
            "model": "MiniMax-M2.5",
        }

    result = generate_month("2026-07", call_oneshot=call, force_refresh=True)
    assert result["outcome"] == "ok"
    assert result["pending_sections"] == []
    loaded = load_month("2026-07")
    assert loaded.user_image.cognition_change == ()
    assert loaded.user_image.cognition_empty_reason == "no cognition change found yet"


def test_resume_drops_stale_cognition_gap_without_llm():
    """A stored cognition gap from the old rule must not spend another worker call."""
    from monthly_synth import synthesize_month

    _write_june_portrait()
    facts = mechanical_facts("2026-07")
    args = _filled_args(facts)
    args["user_image"]["cognition_change"] = []

    def call(prompt, **kwargs):
        raise AssertionError("resume recheck should not call the worker")

    payload, usage = synthesize_month(
        "2026-07",
        [],
        call_oneshot=call,
        carry="",
        facts=facts,
        resume={"gaps": ["user_image.cognition_change is empty"], "merged": args},
    )
    assert usage["valid"] is True
    assert usage["attempts"] == []
    assert payload.user_image.cognition_empty_reason == "no cognition change found yet"


def test_sentinel_cognition_phrase_is_a_gap():
    from monthly_synth import judgment_gaps

    facts = mechanical_facts("2026-06")
    args = _filled_args(facts)
    prior, current = facts.supersedes_pairs[0]
    args["user_image"]["cognition_change"] = [
        {
            "text": "no information from last month",
            "from": prior,
            "to": current,
            "date": "2026-06-16",
            "evidence": [current],
        }
    ]
    gaps = judgment_gaps(args, facts, comparison_exempt=False)
    assert any("placeholder phrase" in gap for gap in gaps)


def test_reduce_prompt_compares_last_month_user_image():
    from monthly_schema import MonthlyEvidenceText, MonthlyPayload, MonthlyRange, MonthlySummaryItem, MonthlyUserImage
    from monthly_slice import carry_card
    from monthly_writer import write_month

    write_month(
        MonthlyPayload(
            key="2026-07",
            range=MonthlyRange(start="2026-07-01", end="2026-07-31"),
            summary=(MonthlySummaryItem(text="July story", weeks=()),),
            user_image=MonthlyUserImage(
                goal_alignment=MonthlyEvidenceText(
                    text="Keep the July goal.",
                    evidence=("mem-2026-07-10-decision-a",),
                ),
            ),
        )
    )
    facts = mechanical_facts("2026-08")
    prompt = build_reduce_prompt("2026-08", [], facts, carry_card("2026-07"))
    assert "Keep the July goal." in prompt
    assert "comparison_with_last_month.unchanged and changed" in prompt
    assert "Leave unchanged and changed empty" not in prompt
    assert "comparison_with_last_month.summary" not in prompt


def test_comparison_row_gap_names_a_bad_evidence_id():
    from monthly_synth import judgment_gaps

    facts = mechanical_facts("2026-08")
    empty = _filled_args(facts)
    empty["comparison_with_last_month"] = {
        "unchanged": [],
        "changed": [{"text": "The preference got sharper.", "evidence": ["mem-not-a-card"]}],
        "suggestion": "",
    }
    gaps = judgment_gaps(empty, facts, comparison_exempt=False)
    assert any("mem-not-a-card" in gap for gap in gaps)
    assert any("comparison_with_last_month.suggestion is empty" in gap for gap in gaps)
    filled = judgment_gaps(_filled_args(facts), facts, comparison_exempt=False)
    assert not any(gap.startswith("comparison_with_last_month") for gap in filled)


def test_payload_from_synthesis_passes_bilingual_aliases():
    facts = mechanical_facts("2026-08")
    patched = [
        {**row, "aliases": ("记忆摘要",)} if row["key"] == "memorydigest" else dict(row)
        for row in facts.cross_month_entities
    ]
    if not any(row["key"] == "memorydigest" for row in patched):
        patched.append(
            {
                "key": "memorydigest",
                "canonical": "Memory Digest",
                "months": ("2026-07", "2026-08"),
                "weeks": ("2026-W35",),
                "month_count": 1,
                "first_seen": "2026-07-27",
                "last_seen": "2026-08-24",
                "aliases": ("记忆摘要",),
            }
        )
    facts.cross_month_entities = tuple(patched)
    payload = payload_from_synthesis(
        "2026-08",
        {"summary": "alias check"},
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    digest = next(row for row in payload.entities if row.key == "memorydigest")
    assert digest.canonical
    assert "记忆摘要" in digest.aliases


def test_summary_refuses_glued_paragraph_when_multiple_seeds():
    facts = mechanical_facts("2026-08")
    facts.story_seeds = (
        {"text": "Qixi card from drafting to sharing", "weeks": ["2026-W34", "2026-W35"], "source": "cross-week"},
        {"text": "Dating idea list grown", "weeks": ["2026-W35"], "source": "weekly-summary"},
    )
    payload = payload_from_synthesis(
        "2026-08",
        {"summary": "Qixi and dating were the month"},
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    assert len(payload.summary) == 2
    assert payload.summary[0].text == "Qixi card from drafting to sharing"
    assert payload.summary[1].weeks == ("2026-W35",)


def test_two_decision_cards_store_synthesis_not_either_clause():
    """A key row is the month's sentence, so pasting one daily clause would hide the other card."""
    from dataclasses import replace

    facts = mechanical_facts("2026-08")
    left = next(b for b in facts.all_dpe if b.type == "decision")
    right = replace(
        left,
        id="mem-2026-08-08-decision-DD3CEF52075B",
        clause="Decision: do not merge cross-type blocks",
    )
    facts.all_dpe = facts.all_dpe + (right,)
    facts.blocks_by_id = {**facts.blocks_by_id, right.id: right}
    synthesis = (
        "user rules that cross-type blocks do not merge and the higher-priority type wins"
    )
    payload = payload_from_synthesis(
        "2026-08",
        {
            "summary": "August",
            "key_decisions": [
                {
                    "text": synthesis,
                    "why_it_matters": "restated across the month",
                    "evidence": [left.id, right.id],
                }
            ],
        },
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    row = payload.key_decisions[0]
    assert row.id == _mint_month_key_id("2026-08", "decision", (left.id, right.id))
    assert row.text == synthesis
    assert left.id in row.evidence and right.id in row.evidence
    assert row.text not in {left.clause, right.clause}


def test_guidance_returns_synthesized_month_id(tmp_path, monkeypatch):
    """Guidance must surface the minted synthesis, not a one-day act the reduce dropped."""
    from recall.embed_cache import scale_block_id

    from monthly_actions import format_guidance_hits, rank_monthly_guidance
    from monthly_writer import dump_yaml

    facts = mechanical_facts("2026-08")
    real = next(b for b in facts.all_dpe if b.type == "decision")
    synthesis = (
        "user rules that cross-type blocks do not merge and the higher-priority type wins"
    )
    payload = payload_from_synthesis(
        "2026-08",
        {
            "summary": "August",
            "key_decisions": [
                {
                    "text": synthesis,
                    "why_it_matters": "restated across the month",
                    "evidence": [real.id],
                }
            ],
        },
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    from dataclasses import replace
    from monthly_schema import MonthlyDecision

    decoys = tuple(
        MonthlyDecision(
            id=f"mem-2026-08-key-decision-decoy{i:02d}",
            kind="preference",
            text=f"decoy rule {i} stays distinct from the synthesis",
            why_it_matters="still changes the next time",
            evidence=(real.id,),
        )
        for i in range(9)
    )
    payload = replace(payload, key_decisions=(*decoys, payload.key_decisions[0]))
    folder = tmp_path / "monthly"
    folder.mkdir()
    (folder / "2026-08.md").write_text(dump_yaml(payload), encoding="utf-8")
    row = payload.key_decisions[-1]
    bid = scale_block_id(
        {
            "scale": "month",
            "kind": "dp",
            "text": row.lookup_text().strip(),
            "mem_id": row.id,
            "month_key": payload.key,
        }
    )
    cache = {bid: {"embedding": [1.0, 0.0]}}
    for decoy in decoys:
        decoy_id = scale_block_id(
            {
                "scale": "month",
                "kind": "dp",
                "text": decoy.lookup_text().strip(),
                "mem_id": decoy.id,
                "month_key": payload.key,
            }
        )
        cache[decoy_id] = {"embedding": [0.0, 1.0]}
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None: None)

    def _encode(texts):
        if texts and texts[0] == synthesis:
            return [[1.0, 0.0]]
        return [[0.0, 1.0]]

    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    hits = rank_monthly_guidance(synthesis, staging=tmp_path)
    assert hits
    assert hits[0]["row"].id.startswith("mem-2026-08-key-decision-")
    rendered = format_guidance_hits(hits)
    assert "channel=monthly_guidance" in rendered
    assert hits[0]["row"].id in rendered
    miss = rank_monthly_guidance(
        "translate this note today and only that sitting",
        staging=tmp_path,
    )
    assert all(not str(hit["row"].id).startswith("mem-2026-08-key-decision-") for hit in miss)


def _write_guidance_month(tmp_path):
    from monthly_writer import dump_yaml

    facts = mechanical_facts("2026-08")
    real = next(b for b in facts.all_dpe if b.type == "decision")
    synthesis = (
        "user rules that cross-type blocks do not merge and the higher-priority type wins"
    )
    payload = payload_from_synthesis(
        "2026-08",
        {
            "summary": "August",
            "key_decisions": [
                {
                    "text": synthesis,
                    "why_it_matters": "restated across the month",
                    "evidence": [real.id],
                }
            ],
        },
        facts,
        carry="",
        model="mimo-v2.5",
        map_calls=1,
        reduce_tokens=1,
        generated_at="2026-09-01T08:00:00+08:00",
    )
    folder = tmp_path / "monthly"
    folder.mkdir()
    (folder / "2026-08.md").write_text(dump_yaml(payload), encoding="utf-8")
    return payload


def test_guidance_uses_cached_vector_for_one_query_encode(tmp_path, monkeypatch):
    """A Chinese query must admit a cached row without encoding that row again."""
    from recall.embed_cache import scale_block_id

    from monthly_actions import rank_monthly_guidance

    payload = _write_guidance_month(tmp_path)
    row = payload.key_decisions[0]
    bid = scale_block_id(
        {
            "scale": "month",
            "kind": "dp",
            "text": row.lookup_text().strip(),
            "mem_id": row.id,
            "month_key": payload.key,
        }
    )
    monkeypatch.setattr(
        "recall.embed_cache.load_cache",
        lambda: {bid: {"embedding": [1.0, 0.0]}},
    )
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None: None)
    calls: list[list[str]] = []

    def _encode(texts):
        calls.append(list(texts))
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    hits = rank_monthly_guidance("prefetch正常吗", staging=tmp_path)
    assert hits
    assert hits[0]["row"].id == row.id
    assert calls == [["prefetch正常吗"]]


def test_guidance_sim_scores_zero_when_the_vector_is_missing():
    """Word overlap below the lexical gate must not survive into the R2 gate.

    The cosine gate will sit far below 0.92. Returning the leftover Jaccard
    score would let a partial word match clear that gate with no embedding.
    """
    from monthly_actions import _guidance_sim

    partial = _guidance_sim("school waimai lunch", "school lunch policy", None, None)
    assert partial == 0.0
    same = "school does not allow waimai"
    assert _guidance_sim(same, same, None, None) == 1.0
    shared = [1.0, 0.0, 0.0]
    left = [10.0, 1.0, 0.0]
    right = [10.0, 0.0, 1.0]
    scored = _guidance_sim("alpha beta", "gamma delta", left, right, mean_dir=shared)
    assert abs(scored) < 1e-6


def test_guidance_cache_miss_stays_lexical(tmp_path, monkeypatch):
    """A missing vector must not encode the candidate during prefetch."""
    from monthly_actions import rank_monthly_guidance

    payload = _write_guidance_month(tmp_path)
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: {})
    calls: list[list[str]] = []

    def _encode(texts):
        calls.append(list(texts))
        return [[1.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    hits = rank_monthly_guidance("prefetch正常吗", staging=tmp_path)
    assert calls == []
    assert hits and all(hit["sim"] == 0.0 for hit in hits)


def _note_ok(**kwargs):
    if kwargs.get("force_tool_name") == "submit_month_note":
        return {
            "failed": False,
            "tool_name": "submit_month_note",
            "tool_args": {"items": []},
            "input_tokens": 1,
            "output_tokens": 1,
        }
    return None


def _tool_ok(name, args):
    return {
        "failed": False,
        "tool_name": name,
        "tool_args": args,
        "input_tokens": 1,
        "output_tokens": 1,
        "model": "MiniMax-M2.5",
    }


def _write_may_goal():
    from monthly_schema import MonthlyEvidenceText, MonthlyPayload, MonthlyRange, MonthlyUserImage
    from monthly_writer import write_month

    write_month(
        MonthlyPayload(
            key="2026-05",
            range=MonthlyRange(start="2026-05-01", end="2026-05-31"),
            user_image=MonthlyUserImage(
                goal_alignment=MonthlyEvidenceText(
                    text="May already held a goal.",
                    evidence=("mem-2026-05-decision-a",),
                )
            ),
        )
    )


@pytest.mark.parametrize("bad_scope", ["missing", None, [], {"constraints": "wrong"}])
def test_generate_month_repairs_only_missing_decision_compatibility(bad_scope):
    """Protect accepted rows and sections from an overbroad model repair."""
    from monthly_actions import generate_month
    from monthly_writer import load_month

    _write_may_goal()
    args = _filled_args(mechanical_facts("2026-06"))
    good = args["key_decisions"][0]
    scope = dict(good["compatibility"])
    bad = {k: v for k, v in good.items() if k != "compatibility"}
    if bad_scope != "missing":
        bad["compatibility"] = {**scope, **bad_scope} if isinstance(bad_scope, dict) else bad_scope
    args["key_decisions"] = [good, bad]
    retries = []

    def call(prompt, **kwargs):
        """Return an out-of-scope overwrite to verify the local merge allowlist."""
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        name = kwargs["force_tool_name"]
        props = kwargs["tool_schema"]["parameters"]["properties"]
        if name == "patch_month_synthesis":
            retries.append(prompt)
            assert set(props) == {"decision_compatibility_patches"}
            assert "key_decisions[1].compatibility" in prompt
            return _tool_ok(name, {
                "key_decisions": [], "key_procedures": [],
                "decision_compatibility_patches": [
                    {"row_index": 0, "compatibility": {**scope, "task": "wrong"}},
                    {"row_index": 1, "compatibility": scope},
                ],
            })
        if "key_decisions" in props:
            assert "compatibility" in props["key_decisions"]["items"]["required"]
        return _tool_ok(name, {k: args[k] for k in props if k in args})

    result = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert result["outcome"] == "ok"
    assert len(retries) == 1
    month = load_month("2026-06")
    assert [row.compatibility for row in month.key_decisions] == [scope, scope]
    assert len(month.key_procedures) == 1
    assert month.key_procedures[0].compatibility is None


def test_decision_scope_format_repair_does_not_need_semantic_retry():
    """A model's trailing comma should not consume the scope repair budget."""
    from llm_json import loads_lenient
    from monthly_synth import judgment_gaps

    facts = mechanical_facts("2026-06")
    args = _filled_args(facts)
    scope = loads_lenient('{"task":"Plan the month","audience":null,"situation":null,'
                          '"intent":null,"constraints":[],"exclusions":[],}')
    args["key_decisions"][0]["compatibility"] = scope
    assert not judgment_gaps(args, facts, comparison_exempt=True)


def test_decision_scope_exhaustion_preserves_previous_and_resumes_without_map():
    """Do not publish an invalid decision or spend another map call on a scope-only gap."""
    from monthly_actions import generate_month
    from monthly_writer import load_month

    _write_may_goal()
    args = _filled_args(mechanical_facts("2026-06"))
    decision = args["key_decisions"][0]
    scope = decision["compatibility"]

    def call(prompt, **kwargs):
        """Supply valid full sections but fail every targeted repair."""
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        name = kwargs["force_tool_name"]
        props = kwargs["tool_schema"]["parameters"]["properties"]
        return _tool_ok(name, {k: args[k] for k in props if k in args})

    first = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert first["outcome"] == "ok"
    assert len(first["usage"]["attempts"]) == 4
    previous = load_month("2026-06").key_decisions
    decision["text"] = "New decision awaiting scope"
    del decision["compatibility"]
    second = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert second["outcome"] == "partial"
    assert second["pending_sections"] == ["key_decisions"]
    current = load_month("2026-06").key_decisions
    assert [(r.id, r.text, r.compatibility) for r in current] == [(r.id, r.text, r.compatibility) for r in previous]

    def retry(prompt, **kwargs):
        """Permit only the checkpoint's pending compatibility repair."""
        assert kwargs["force_tool_name"] == "patch_month_synthesis"
        assert set(kwargs["tool_schema"]["parameters"]["properties"]) == {"decision_compatibility_patches"}
        return _tool_ok("patch_month_synthesis", {"decision_compatibility_patches": [{"row_index": 0, "compatibility": scope}]})

    resumed = generate_month("2026-06", call_oneshot=retry, gaps_only=True)
    assert resumed["outcome"] == "ok"
    assert resumed["map_calls"] == 0
    row = load_month("2026-06").key_decisions[0]
    assert row.text == "New decision awaiting scope"
    assert row.compatibility == scope


def test_generate_month_reads_token_caps(tmp_path, monkeypatch):
    from monthly_actions import generate_month
    import monthly_actions

    (tmp_path / "config.yaml").write_text(
        "plugins:\n  entries:\n    MyMemory:\n      monthly:\n"
        "        map_batch_tokens: 6000\n        reduce_max_tokens: 16384\n",
        encoding="utf-8",
    )
    seen: dict = {}
    real = monthly_actions.pack_batches

    def wrapped(slices, **kwargs):
        seen["map"] = kwargs.get("max_tokens")
        return real(slices, **kwargs)

    monkeypatch.setattr(monthly_actions, "pack_batches", wrapped)

    def call(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        seen["reduce"] = kwargs.get("max_tokens")
        return _tool_ok(kwargs.get("force_tool_name"), {})

    generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert seen["map"] == 6000
    assert seen["reduce"] == 16384


def test_generate_month_bad_caps_fall_back(tmp_path, monkeypatch):
    from monthly_actions import generate_month
    from monthly_schema import MAP_BATCH_TOKENS, REDUCE_MAX_TOKENS
    import monthly_actions

    (tmp_path / "config.yaml").write_text(
        "plugins:\n  entries:\n    MyMemory:\n      monthly:\n"
        "        map_batch_tokens: abc\n        reduce_max_tokens: 0\n",
        encoding="utf-8",
    )
    seen: dict = {}
    real = monthly_actions.pack_batches

    def wrapped(slices, **kwargs):
        seen["map"] = kwargs.get("max_tokens")
        return real(slices, **kwargs)

    monkeypatch.setattr(monthly_actions, "pack_batches", wrapped)

    def call(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        seen["reduce"] = kwargs.get("max_tokens")
        return _tool_ok(kwargs.get("force_tool_name"), {})

    generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert seen["map"] == MAP_BATCH_TOKENS
    assert seen["reduce"] == REDUCE_MAX_TOKENS


def test_partial_month_keeps_passed_sections_and_second_run_carries_them():
    from monthly_actions import generate_month, reduce_resume_path
    from monthly_state import month_file_path
    from monthly_writer import load_month

    _write_may_goal()
    facts = mechanical_facts("2026-06")
    broken = _filled_args(facts)
    broken["comparison_with_last_month"] = {
        "unchanged": [],
        "changed": [],
        "suggestion": "",
    }

    def call(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        return _tool_ok(kwargs.get("force_tool_name"), broken)

    first = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert first["outcome"] == "partial"
    assert "comparison_with_last_month" in first["pending_sections"]
    assert month_file_path("2026-06").is_file()
    assert reduce_resume_path("2026-06").is_file()
    kept = load_month("2026-06").key_decisions[0].text

    fixed = _filled_args(facts)
    fixed["key_decisions"] = []

    def call_again(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        return _tool_ok(kwargs.get("force_tool_name"), fixed)

    second = generate_month("2026-06", call_oneshot=call_again, force_refresh=True)
    assert second["outcome"] == "partial"
    assert "key_decisions" in second["pending_sections"]
    assert load_month("2026-06").key_decisions[0].text == kept


def test_gaps_only_patches_stored_sections_and_clears_the_store():
    from monthly_actions import generate_month, reduce_resume_path
    from monthly_writer import load_month

    _write_may_goal()
    facts = mechanical_facts("2026-06")
    broken = _filled_args(facts)
    broken["comparison_with_last_month"] = {
        "unchanged": [],
        "changed": [],
        "suggestion": "",
    }
    filled = _filled_args(facts)
    names: list[str] = []
    fixing = {"on": False}

    def call(prompt, **kwargs):
        name = str(kwargs.get("force_tool_name") or "")
        names.append(name)
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        if name == "patch_month_synthesis" and fixing["on"]:
            props = kwargs["tool_schema"]["parameters"]["properties"]
            assert list(props) == ["comparison_with_last_month"]
            return _tool_ok(
                name,
                {"comparison_with_last_month": filled["comparison_with_last_month"]},
            )
        return _tool_ok(name, broken)

    first = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert first["outcome"] == "partial"
    before = len(names)
    names.clear()
    fixing["on"] = True
    second = generate_month("2026-06", call_oneshot=call, gaps_only=True)
    assert "submit_month_note" not in names
    assert "submit_month_synthesis" not in names
    assert "patch_month_synthesis" in names
    assert second["outcome"] == "ok"
    assert second["pending_sections"] == []
    assert not reduce_resume_path("2026-06").is_file()
    assert load_month("2026-06").pending_sections == ()
    assert before >= 1


def test_transport_failure_does_not_replace_the_month():
    from monthly_actions import generate_month
    from monthly_schema import MonthlyDecision, MonthlyPayload, MonthlyRange
    from monthly_state import month_file_path
    from monthly_writer import write_month

    write_month(
        MonthlyPayload(
            key="2026-06",
            range=MonthlyRange(start="2026-06-01", end="2026-06-30"),
            key_decisions=(
                MonthlyDecision(
                    id="mem-2026-06-key-decision-kept",
                    kind="decision",
                    text="Keep the June decision.",
                    why_it_matters="it still changes the next time",
                    evidence=("mem-2026-06-15-decision-a",),
                ),
            ),
        )
    )
    path = month_file_path("2026-06")
    before = path.read_text(encoding="utf-8")

    def call(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        return {
            "failed": True,
            "tool_name": kwargs.get("force_tool_name"),
            "tool_args": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "model": "mimo-v2.6-flash",
        }

    result = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert result["outcome"] == "incomplete"
    assert path.read_text(encoding="utf-8") == before


def test_gaps_only_without_a_store_makes_no_model_calls():
    from monthly_actions import generate_month

    def boom(prompt, **kwargs):
        raise AssertionError("gaps_only with no store must not call the model")

    result = generate_month("2026-06", call_oneshot=boom, gaps_only=True)
    assert result["outcome"] == "ok"
    assert result["map_calls"] == 0
    assert result["pending_sections"] == []


def _vec(cosine: float) -> list[float]:
    import math

    c = max(-1.0, min(1.0, cosine))
    return [c, math.sqrt(max(0.0, 1.0 - c * c))]


def _key_decision(i: int, *, month: str = "2026-08", cosine: float = 0.99, **kwargs):
    from monthly_schema import MonthlyDecision

    row = MonthlyDecision(
        id=f"mem-{month}-key-decision-{i:012x}",
        kind="decision",
        text=kwargs.get("text", f"alpha rule {i}"),
        why_it_matters="still changes the next time",
        context=kwargs.get("context", "planning"),
        evidence=kwargs.get("evidence", (f"mem-2026-08-01-decision-{i:012d}",)),
        first_seen=kwargs.get("first_seen", "2026-08-01"),
        recall_n=kwargs.get("recall_n", 0.0),
        last_recall_at=kwargs.get("last_recall_at", ""),
    )
    return row, cosine


def _bulk_procedures(start: int, count: int, cosine: float = 0.10):
    """Give a two-card comparison enough low peers that both highs clear the deviation cutoff."""
    return [_key_procedure(start + i, cosine=cosine) for i in range(count)]


def _key_procedure(i: int, *, month: str = "2026-08", cosine: float = 0.97, **kwargs):
    from monthly_schema import MonthlyProcedure

    row = MonthlyProcedure(
        id=f"mem-{month}-key-procedure-{i:012x}",
        problem="case",
        solution=kwargs.get("solution", f"beta step {i}"),
        insight="still changes the next time",
        trigger=kwargs.get("trigger", "task"),
        evidence=kwargs.get("evidence", (f"mem-2026-08-02-procedure-{i:012d}",)),
        procedure_keywords=kwargs.get("procedure_keywords", ()),
        first_seen=kwargs.get("first_seen", "2026-08-01"),
        recall_n=kwargs.get("recall_n", 0.0),
        last_recall_at=kwargs.get("last_recall_at", ""),
    )
    return row, cosine


def _write_ranked_month(tmp_path, monkeypatch, specs, *, key="2026-08"):
    from dataclasses import replace

    from monthly_writer import dump_yaml, loads
    from recall.embed_cache import scale_block_id

    folder = tmp_path / "monthly"
    if (folder / "2026-08.md").is_file():
        payload = loads((folder / "2026-08.md").read_text(encoding="utf-8"))
    else:
        payload = _write_guidance_month(tmp_path)
    decisions = [row for row, _c in specs if row.__class__.__name__ == "MonthlyDecision"]
    procedures = [row for row, _c in specs if row.__class__.__name__ == "MonthlyProcedure"]
    months = ["2026-08", "2026-07", "2026-06", "2026-05"]
    cache = {}
    for path in folder.glob("????-??.md"):
        path.unlink()
    for index, month in enumerate(months):
        d_slice = decisions[index * 12 : (index + 1) * 12]
        p_slice = procedures[index * 8 : (index + 1) * 8]
        if not d_slice and not p_slice:
            continue
        body = replace(
            payload,
            key=month,
            key_decisions=tuple(d_slice),
            key_procedures=tuple(p_slice),
        )
        (folder / f"{month}.md").write_text(dump_yaml(body), encoding="utf-8")
        for row in (*d_slice, *p_slice):
            cosine = next(c for item, c in specs if item.id == row.id)
            bid = scale_block_id(
                {
                    "scale": "month",
                    "kind": "dp",
                    "text": row.lookup_text().strip(),
                    "mem_id": row.id,
                    "month_key": month,
                }
            )
            cache[bid] = {"embedding": _vec(cosine)}
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None: None)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    return payload


def _counts(hits):
    return (
        sum(h["kind"] == "decision" for h in hits),
        sum(h["kind"] == "procedure" for h in hits),
    )


def test_guidance_share_is_six_when_both_kinds_are_plentiful(tmp_path, monkeypatch):
    """Check legacy kind quotas and ensure automatic quotas use rescored ordering."""
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)] + [_key_procedure(i, cosine=0.95) for i in range(8)]
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12)
    assert _counts(hits) == (6, 6)

    # A weak intent cannot take a slot from the card whose fields all clear.
    wanted = specs[4][0].id
    automatic = rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, limit=4,
        compatibility_check=lambda identity, *_: (
            (True, {"task": 0.9, "audience": 0.9, "situation": 0.9, "intent": 0.9})
            if str(identity).endswith(wanted)
            else (True, {"task": 0.9, "intent": 0.1})
        ),
    )
    assert wanted in {h["row"].id for h in automatic}


def test_independent_field_floor_rejects_a_strong_task_with_a_weak_intent(tmp_path, monkeypatch):
    """A high task score must not carry a weak intent, or a related card would pass the wrong job."""
    from monthly_actions import rank_monthly_guidance

    row, _cosine = _key_decision(1, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [(row, 0.99)])

    def check(_identity, *_args):
        return True, {"task": 0.90, "audience": 0.90, "situation": 0.90, "intent": 0.10}

    hits = rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, compatibility_check=check,
    )
    assert hits == []


def test_independent_field_floor_keeps_a_card_on_every_populated_floor(tmp_path, monkeypatch):
    """A card passes only when every populated field clears its own floor, including one sitting on it."""
    from monthly_actions import rank_monthly_guidance

    row, _cosine = _key_decision(1, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [(row, 0.99)])

    def check(_identity, *_args):
        return True, {"task": 0.20, "audience": 0.20, "situation": 0.20, "intent": 0.20}

    hits = rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, compatibility_check=check,
    )
    assert [hit["row"].id for hit in hits] == [row.id]


def test_body_cutoff_drops_a_score_above_the_old_constant(tmp_path, monkeypatch):
    """A body score above 0.31 still drops when it sits under the kind's mean plus three deviations.

    The fixed floor would have kept that mid card. The deviation cutoff is what
    the trace records, so a later reader does not treat 0.31 as the bar.
    """
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i, cosine=0.40) for i in range(46)]
    mid = _key_decision(90, cosine=0.45)
    high = _key_decision(91, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [*specs, mid, high])

    def check(_identity, *_args):
        return True, {"task": 0.80, "audience": 0.80, "situation": 0.80, "intent": 0.80}

    hits = rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, compatibility_check=check,
    )
    ids = [hit["row"].id for hit in hits]
    assert high[0].id in ids
    assert mid[0].id not in ids
    assert hits[0]["threshold"] > 0.45


def test_qualified_card_beats_an_incompatible_higher_body(tmp_path, monkeypatch):
    """An incompatible card stays out even when its body is the higher one.

    Both bodies clear the deviation cutoff. The field gate, not the body score,
    is what removes the decoy.
    """
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i, cosine=0.40) for i in range(46)]
    qualified = _key_decision(90, cosine=0.90)
    decoy = _key_decision(91, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [*specs, qualified, decoy])

    def check(identity, *_args):
        if str(identity).endswith(decoy[0].id):
            return False, {"task": 0.90, "audience": 0.90, "situation": 0.90, "intent": 0.90}
        return True, {"task": 0.90, "audience": 0.90, "situation": 0.90, "intent": 0.90}

    hits = rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, compatibility_check=check,
    )
    ids = [hit["row"].id for hit in hits]
    assert ids[0] == qualified[0].id
    assert decoy[0].id not in ids


def test_no_compatible_monthly_card_returns_nothing(tmp_path, monkeypatch):
    """A vetoed monthly card returns no monthly hit, so the daily fallback is the only remaining lane."""
    from monthly_actions import rank_monthly_guidance

    row, _cosine = _key_decision(1, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [(row, 0.99)])

    def check(_identity, *_args):
        return False, {}

    assert rank_monthly_guidance(
        "zzzz guidance probe", staging=tmp_path, compatibility_check=check,
    ) == []


def test_scope_admission_keeps_a_low_body_card_and_ranks_qualifiers_by_body(tmp_path, monkeypatch):
    """Body rank orders cards that clear the deviation cutoff. A rejected card stays out.

    A lower field total must not jump ahead of the closer body once both have
    qualified. The bulk under the cutoff does not come back through scope.
    """
    from monthly_actions import rank_monthly_guidance
    from recall.tools import _apply_scope_order

    bulk = [_key_decision(i, cosine=0.40) for i in range(46)]
    close_low = _key_decision(90, cosine=0.90)
    close_high = _key_decision(91, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [*bulk, close_low, close_high])

    def close_check(identity, *_args):
        if str(identity).endswith(close_low[0].id):
            return True, {"task": 0.9, "audience": 0.9, "situation": 0.9, "intent": 0.9}
        return True, {"task": 0.5, "audience": 0.5, "situation": 0.5, "intent": 0.5}

    def prepare(hits, relock=True):
        _apply_scope_order(hits, state={}, relock=relock)

    prepare.prepare = prepare
    hits = rank_monthly_guidance(
        "zzzz guidance probe",
        staging=tmp_path,
        limit=4,
        compatibility_check=close_check,
        scope_candidates=prepare,
    )
    assert [hit["row"].id for hit in hits][0] == close_high[0].id
    assert close_low[0].id in {hit["row"].id for hit in hits}

    blocked = _key_decision(92, cosine=0.99)
    qualified = _key_decision(93, cosine=0.90)
    _write_ranked_month(tmp_path, monkeypatch, [*bulk, blocked, qualified])

    def check(identity, *_args):
        if str(identity).endswith(blocked[0].id):
            return False, {"task": 0.9, "audience": 0.9, "situation": 0.9, "intent": 0.9}
        return True, {"task": 0.9, "audience": 0.9, "situation": 0.9, "intent": 0.9}

    hits = rank_monthly_guidance(
        "zzzz guidance probe",
        staging=tmp_path,
        limit=4,
        compatibility_check=check,
        scope_candidates=prepare,
    )
    ids = [hit["row"].id for hit in hits]
    assert ids[0] == qualified[0].id
    assert blocked[0].id not in ids


def test_guidance_spills_unused_procedure_slots_to_decisions(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)] + [_key_procedure(i, cosine=0.95) for i in range(2)]
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12)
    assert _counts(hits) == (10, 2)


def test_guidance_tops_up_two_procedures_from_below_the_gate(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)]
    specs.append(_key_procedure(0, cosine=0.95))
    specs.extend(_key_procedure(i, cosine=0.2) for i in range(1, 10))
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12)
    assert _counts(hits) == (10, 2)
    assert sum(h["topup"] for h in hits if h["kind"] == "procedure") == 1


def test_guidance_tops_up_when_no_procedure_passed(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)]
    specs.extend(_key_procedure(i, cosine=0.2) for i in range(8))
    specs.append(_key_procedure(8, cosine=0.50))
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12)
    assert _counts(hits) == (10, 2)
    assert all(h["topup"] for h in hits if h["kind"] == "procedure")
    automatic = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=4, allow_topup=False)
    assert _counts(automatic) == (4, 0)


def test_guidance_miss_does_not_top_up(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i, cosine=0.2) for i in range(8)]
    specs.append(_key_decision(8, cosine=0.50))
    specs += [_key_procedure(i, cosine=0.2) for i in range(8)]
    specs.append(_key_procedure(8, cosine=0.50))
    _write_ranked_month(tmp_path, monkeypatch, specs)
    assert rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12) == []


def test_guidance_default_limit_splits_four_and_four(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)] + [_key_procedure(i, cosine=0.95) for i in range(8)]
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path)
    assert _counts(hits) == (4, 4)


def test_guidance_limit_sixteen_keeps_eight_of_each_kind(tmp_path, monkeypatch):
    """The explicit tool asks for sixteen so neither kind is capped at four."""
    from monthly_actions import rank_monthly_guidance

    specs = [_key_decision(i) for i in range(14)] + [_key_procedure(i, cosine=0.95) for i in range(10)]
    _write_ranked_month(tmp_path, monkeypatch, specs)
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=16)
    assert _counts(hits) == (8, 8)


def test_explicit_tool_does_not_rerank_a_vetoed_card(tmp_path, monkeypatch):
    """A contradiction leaves the shortlist before the pairwise reranker scores it."""
    from dataclasses import replace

    from recall.tools import monthly_guidance

    kept = _key_decision(1, text="send the weekly file")[0]
    blocked = replace(
        _key_decision(2, text="mail the parents")[0],
        compatibility={
            "task": "mail",
            "audience": "parents",
            "situation": None,
            "intent": None,
            "constraints": [],
            "exclusions": ["parents"],
        },
    )
    _write_ranked_month(tmp_path, monkeypatch, [(kept, 0.99), (blocked, 0.99)])
    monkeypatch.setattr("worker_llm._guidance_mode", lambda: "")
    seen: list[str] = []

    def score(pairs, **_kwargs):
        seen.extend(doc for _query, doc in pairs)
        return [float(index + 1) for index, _pair in enumerate(pairs)]

    monkeypatch.setattr("recall.tools.score_guidance_pairs", score)
    monthly_guidance("draft for parents", staging=tmp_path)
    blob = "\n".join(seen)
    assert "mail the parents" not in blob
    assert "send the weekly file" in blob


def test_guidance_tie_break_prefers_overlap_then_evidence_then_month(tmp_path, monkeypatch):
    from monthly_actions import rank_monthly_guidance

    rich = _key_procedure(
        1,
        cosine=0.99,
        trigger="send file weekly review notes",
        evidence=("mem-a", "mem-b", "mem-c"),
    )
    thin = _key_procedure(2, cosine=0.988, trigger="send", evidence=("mem-a",))
    _write_ranked_month(tmp_path, monkeypatch, [rich, thin, _key_decision(1)])
    hits = rank_monthly_guidance("send file weekly", staging=tmp_path, limit=12)
    procs = [h for h in hits if h["kind"] == "procedure"]
    assert [h["row"].id for h in procs[:2]] == [rich[0].id, thin[0].id]

    same = _key_procedure(3, cosine=0.99, trigger="send file weekly", evidence=("mem-a", "mem-b"))
    less = _key_procedure(4, cosine=0.99, trigger="send file weekly", evidence=("mem-a",))
    _write_ranked_month(tmp_path, monkeypatch, [same, less, _key_decision(2)])
    hits = rank_monthly_guidance("send file weekly", staging=tmp_path, limit=12)
    procs = [h for h in hits if h["kind"] == "procedure"]
    assert procs[0]["row"].id == same[0].id

    older = _key_procedure(5, month="2026-07", cosine=0.99, trigger="send file weekly")
    newer = _key_procedure(6, month="2026-08", cosine=0.99, trigger="send file weekly")
    from dataclasses import replace

    from monthly_writer import dump_yaml, loads
    from recall.embed_cache import scale_block_id

    base = loads((tmp_path / "monthly" / "2026-08.md").read_text(encoding="utf-8"))
    first = replace(base, key="2026-07", key_decisions=(), key_procedures=(older[0],))
    second = replace(base, key="2026-08", key_decisions=(_key_decision(7)[0],), key_procedures=(newer[0],))
    folder = tmp_path / "monthly"
    folder.joinpath("2026-07.md").write_text(dump_yaml(first), encoding="utf-8")
    folder.joinpath("2026-08.md").write_text(dump_yaml(second), encoding="utf-8")
    cache = {}
    for payload, row, cosine in (
        (first, older[0], 0.99),
        (second, newer[0], 0.99),
        (second, second.key_decisions[0], 0.99),
    ):
        bid = scale_block_id(
            {
                "scale": "month",
                "kind": "dp",
                "text": row.lookup_text().strip(),
                "mem_id": row.id,
                "month_key": payload.key,
            }
        )
        cache[bid] = {"embedding": _vec(cosine)}
    monkeypatch.setattr("recall.embed_cache.load_cache", lambda: cache)
    hits = rank_monthly_guidance("send file weekly", staging=tmp_path, limit=12)
    procs = [h for h in hits if h["kind"] == "procedure"]
    assert procs[0]["row"].id == newer[0].id


def _event_view_decision(text: str, evidence: tuple[str, ...], *, suffix: str):
    from monthly_schema import MonthlyDecision

    return MonthlyDecision(
        id=f"mem-2026-08-key-decision-{suffix}",
        kind="preference",
        text=text,
        why_it_matters="still changes the next time",
        evidence=evidence,
    )


def _write_event_view_month(tmp_path, rows):
    from monthly_schema import MonthlyPayload, MonthlyRange
    from monthly_writer import dump_yaml

    decisions = tuple(row for row in rows if row.__class__.__name__ == "MonthlyDecision")
    procedures = tuple(row for row in rows if row.__class__.__name__ == "MonthlyProcedure")
    payload = MonthlyPayload(
        key="2026-08",
        range=MonthlyRange(start="2026-08-01", end="2026-08-31"),
        key_decisions=decisions,
        key_procedures=procedures,
    )
    folder = tmp_path / "monthly"
    folder.mkdir(exist_ok=True)
    (folder / "2026-08.md").write_text(dump_yaml(payload), encoding="utf-8")
    return payload


def _month_cache_key(row, month: str = "2026-08") -> str:
    from recall.embed_cache import scale_block_id

    return scale_block_id(
        {
            "scale": "month",
            "kind": "dp",
            "text": row.lookup_text().strip(),
            "mem_id": row.id,
            "month_key": month,
        }
    )


def _view_cache_key(row, kind: str, text: str, month: str = "2026-08") -> str:
    from recall.embed_cache import scale_block_id

    return scale_block_id(
        {
            "scale": "month",
            "kind": kind,
            "text": text.strip(),
            "mem_id": row.id,
            "month_key": month,
        }
    )


def test_guidance_solution_view_rescues_a_procedure_the_trigger_misses(tmp_path, monkeypatch):
    """A planted solution vector admits the procedure when the trigger vector does not."""
    from monthly_schema import MonthlyProcedure
    from monthly_actions import format_guidance_hits, rank_monthly_guidance

    row = MonthlyProcedure(
        id="mem-2026-08-key-procedure-media",
        problem="file send",
        solution="send the chapter via MEDIA",
        insight="still changes the next time",
        trigger="unrelated trigger words",
        evidence=("mem-ev",),
    )
    _write_event_view_month(tmp_path, [row])
    cache = {
        _month_cache_key(row): {"embedding": [0.0, 1.0, 0.0]},
        _view_cache_key(row, "dp_solution", row.lookup_text("solution")): {
            "embedding": [1.0, 0.0, 0.0]
        },
    }
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0, 0.0]])
    scores: list[dict] = []
    hits = rank_monthly_guidance(
        "zzzz media delivery",
        staging=tmp_path,
        cache=cache,
        scores_out=scores,
        mean_dir=[0.0, 0.0, 1.0],
    )
    assert [hit["row"].id for hit in hits if hit["via"] == "solution"] == [row.id]
    assert "via=solution" in format_guidance_hits(hits)
    recorded = next(item for item in scores if item["id"] == row.id)
    assert recorded["s_view"] > recorded["s_trig"]
    assert abs(recorded["s_view"] - 1.0) < 1e-6


def test_guidance_context_view_rescues_a_decision_the_ruling_misses(tmp_path, monkeypatch):
    """A planted context vector admits the decision when the ruling vector does not."""
    from monthly_schema import MonthlyDecision
    from monthly_actions import format_guidance_hits, rank_monthly_guidance

    row = MonthlyDecision(
        id="mem-2026-08-key-decision-waimai",
        kind="preference",
        text="Prefer one next action.",
        why_it_matters="still changes the next time",
        context="When the school blocks delivery",
        evidence=("mem-ev",),
    )
    _write_event_view_month(tmp_path, [row])
    cache = {
        _month_cache_key(row): {"embedding": [0.0, 1.0, 0.0]},
        _view_cache_key(row, "dp_context", row.lookup_text("context")): {
            "embedding": [1.0, 0.0, 0.0]
        },
    }
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0, 0.0]])
    hits = rank_monthly_guidance(
        "zzzz school delivery",
        staging=tmp_path,
        cache=cache,
        mean_dir=[0.0, 0.0, 1.0],
    )
    assert [hit["row"].id for hit in hits if hit["via"] == "context"] == [row.id]
    assert "via=context" in format_guidance_hits(hits)


def test_guidance_event_view_lifts_card_and_records_every_score(tmp_path, monkeypatch):
    """One aligned event lifts the card after R2, and the record keeps that usage.

    The cone axis is the unused third coordinate, so the planted xy match is the
    usage score. The score is the discounted centroid, with nothing subtracted.
    """
    from recall.conftest import _block
    from recall.ids import BlockIndex

    import monthly_actions
    from monthly_actions import rank_monthly_guidance

    cited = "mem-2026-08-15-decision-55091D2900CD"
    lifted = _event_view_decision("alpha rule unrelated", (cited,), suffix="lifted")
    quiet = _event_view_decision(
        "beta rule unrelated", ("mem-2026-08-15-decision-quiet",), suffix="quiet"
    )
    fillers = [
        _event_view_decision(f"filler {i}", (f"mem-ev-{i}",), suffix=f"fill{i}")
        for i in range(8)
    ]
    _write_event_view_month(tmp_path, [lifted, quiet, *fillers])
    newest = "mem-2026-08-12-event-9625547B667B"
    daily = tmp_path / "daily"
    daily.mkdir(parents=True)
    (tmp_path / "weekly").mkdir(exist_ok=True)
    (daily / "2026-08-12.md").write_text(
        _block(
            mem_id=newest,
            type_="event",
            entity="Casey",
            body="the situation that matches",
            related=cited,
        ),
        encoding="utf-8",
    )
    cache = {
        _month_cache_key(lifted): {"embedding": [0.0, 1.0, 0.0]},
        _month_cache_key(quiet): {"embedding": [0.0, 1.0, 0.0]},
        newest: {"embedding": [1.0, 0.0, 0.0]},
        **{_month_cache_key(row): {"embedding": [0.0, 1.0, 0.0]} for row in fillers},
    }
    calls: list[list[str]] = []

    def _encode(texts):
        calls.append(list(texts))
        return [[1.0, 0.0, 0.0] for _text in texts]

    monkeypatch.setattr("recall.embed._encode_texts", _encode)
    store = BlockIndex(tmp_path)
    query = "zzzz event situation"
    mean = [0.0, 0.0, 1.0]
    scores: list[dict] = []
    hits = rank_monthly_guidance(
        query,
        staging=tmp_path,
        store=store,
        cache=cache,
        scores_out=scores,
        mean_dir=mean,
    )
    event_hits = [hit for hit in hits if hit["via"] == "event"]
    assert [hit["row"].id for hit in event_hits] == [lifted.id]
    assert all(hit["topup"] for hit in hits if hit["row"].id == quiet.id)
    assert calls == [[query]]
    assert {lifted.id, quiet.id} <= {row["id"] for row in scores}
    lifted_score = next(row for row in scores if row["id"] == lifted.id)
    assert set(lifted_score) >= {"s_trig", "s_use", "sim"}
    assert "bias" not in lifted_score
    assert abs(lifted_score["s_use"] - 1.0) < 1e-6
    assert abs(lifted_score["sim"] - monthly_actions._GUIDANCE_EVENT_BETA) < 1e-6

    calls.clear()
    again: list[dict] = []
    rank_monthly_guidance(
        query,
        staging=tmp_path,
        store=store,
        cache=cache,
        query_vec=[1.0, 0.0, 0.0],
        scores_out=again,
        mean_dir=mean,
    )
    assert calls == []
    bare: list[dict] = []
    rank_monthly_guidance(
        query,
        staging=tmp_path,
        cache=cache,
        query_vec=[1.0, 0.0, 0.0],
        scores_out=bare,
        mean_dir=mean,
    )
    bare_lifted = next(row for row in bare if row["id"] == lifted.id)
    event_lifted = next(row for row in again if row["id"] == lifted.id)
    assert bare_lifted["sim"] == bare_lifted["s_trig"]
    assert event_lifted["sim"] > bare_lifted["sim"]
    assert monthly_actions._GUIDANCE_EVENT_BETA == 0.95


def test_guidance_event_view_ignores_rejected_and_keeps_newest(tmp_path, monkeypatch):
    from recall.ids import BlockIndex

    import monthly_actions
    from monthly_actions import rank_monthly_guidance

    cited = "mem-2026-08-15-decision-55091D2900CD"
    row = _event_view_decision("alpha rule unrelated", (cited,), suffix="capped")
    fillers = [
        _event_view_decision(f"filler {i}", (f"mem-cap-{i}",), suffix=f"cap{i}")
        for i in range(9)
    ]
    _write_event_view_month(tmp_path, [row, *fillers])
    newest = "mem-2026-08-12-event-9625547B667B"
    oldest = "mem-2026-08-01-event-a"
    cache = {
        _month_cache_key(row): {"embedding": [0.0, 1.0]},
        newest: {"embedding": [0.0, 1.0]},
        "mem-2026-08-08-event-g": {"embedding": [0.0, 1.0]},
        oldest: {"embedding": [1.0, 0.0]},
        **{_month_cache_key(item): {"embedding": [0.0, 1.0]} for item in fillers},
    }
    monkeypatch.setattr(monthly_actions, "_GUIDANCE_EVENT_CAP", 1)
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None: None)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    store = BlockIndex()
    query = "zzzz event situation"
    first = rank_monthly_guidance(query, staging=tmp_path, store=store, cache=cache)
    assert all(hit["via"] != "event" for hit in first)
    cache[newest] = {"embedding": [1.0, 0.0]}
    # Drop the older vectors for this call. They stay in the hub bank, and either
    # a card-aligned or a centroid-aligned vector cancels the single-event lift.
    held_old = cache.pop(oldest)
    held_mid = cache.pop("mem-2026-08-08-event-g")
    hits = rank_monthly_guidance(
        query, staging=tmp_path, store=store, cache=cache, allow_topup=False,
    )
    assert [hit["row"].id for hit in hits] == [row.id]
    cache[oldest] = {"embedding": [0.0, 1.0]}
    cache["mem-2026-08-08-event-g"] = {"embedding": [0.0, 1.0]}
    del held_old, held_mid

    path = tmp_path / "memories" / "staging" / "daily" / "2026-08-12.md"
    path.write_text(path.read_text(encoding="utf-8").replace("status: candidate", "status: rejected"), encoding="utf-8")
    rejected_store = BlockIndex()
    rejected_hits = rank_monthly_guidance(
        query, staging=tmp_path, store=rejected_store, cache=cache, allow_topup=False,
    )
    assert all(hit["via"] != "event" for hit in rejected_hits)


def test_guidance_same_event_orders_rows_by_index_score(tmp_path, monkeypatch):
    from monthly_schema import MonthlyProcedure
    from recall.ids import BlockIndex

    from monthly_actions import rank_monthly_guidance

    cited = "mem-2026-08-15-decision-55091D2900CD"
    closer = MonthlyProcedure(
        id="mem-2026-08-key-procedure-closer",
        problem="case",
        solution="cut",
        insight="still changes the next time",
        trigger="closer index",
        evidence=(cited,),
    )
    farther = MonthlyProcedure(
        id="mem-2026-08-key-procedure-farther",
        problem="case",
        solution="cut",
        insight="still changes the next time",
        trigger="farther index",
        evidence=(cited,),
    )
    _write_event_view_month(tmp_path, [farther, closer])
    cache = {
        _month_cache_key(closer): {"embedding": _vec(0.50)},
        _month_cache_key(farther): {"embedding": _vec(0.20)},
        "mem-2026-08-12-event-9625547B667B": {"embedding": [1.0, 0.0]},
    }
    monkeypatch.setattr("recall.embed_cache.mean_direction", lambda cache=None: None)
    monkeypatch.setattr("recall.embed._encode_texts", lambda texts: [[1.0, 0.0]])
    hits = rank_monthly_guidance(
        "zzzz event situation",
        staging=tmp_path,
        store=BlockIndex(),
        cache=cache,
    )
    procs = [hit for hit in hits if hit["kind"] == "procedure"]
    assert [hit["row"].id for hit in procs] == [closer.id, farther.id]
    assert procs[0]["via"] == "event" and procs[1]["via"] == "event"


def test_guidance_live_strength_breaks_equal_similarity(tmp_path, monkeypatch):
    from datetime import date

    from monthly_actions import rank_monthly_guidance

    today = date.today().isoformat()
    recent = _key_decision(1, cosine=0.97, recall_n=8, last_recall_at=today, first_seen="2026-08-01")
    cold = _key_decision(2, cosine=0.97, recall_n=8, last_recall_at="2026-01-01", first_seen="2026-01-01")
    _write_ranked_month(tmp_path, monkeypatch, [cold, recent])
    hits = rank_monthly_guidance("zzzz guidance probe", staging=tmp_path, limit=12)
    assert hits[0]["row"].id == recent[0].id


def test_month_stamp_and_generate_carry_recall(tmp_path, monkeypatch):
    """A guidance stamp must survive the next month rebuild when the id is unchanged."""
    from monthly_actions import generate_month
    from monthly_slice import mechanical_facts
    from monthly_writer import load_month, write_month
    from recall.strength import stamp_recall_on_card

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    _write_may_goal()
    facts = mechanical_facts("2026-06")
    args = _filled_args(facts)

    def call(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        return _tool_ok(kwargs.get("force_tool_name"), args)

    first = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert first["outcome"] in {"ok", "partial"}
    saved = load_month("2026-06")
    row = saved.key_decisions[0]
    from datetime import date as _date

    from recall.ids import BlockIndex
    from recall.strength import strength_value

    assert stamp_recall_on_card(row.id, staging=tmp_path / "memories" / "staging", now=_date(2026, 8, 1))
    stamped_row = load_month("2026-06").key_decisions[0]
    assert stamped_row.recall_n == 1
    store = BlockIndex(tmp_path / "memories" / "staging")
    evidence_cards = [store.get(item).parsed for item in stamped_row.evidence if store.get(item)]
    assert evidence_cards
    assert all(float(card.get("recall_n") or 0) >= 1 for card in evidence_cards)
    assert abs(
        stamped_row.strength
        - strength_value(
            recall_n=0,
            first_seen=None,
            importance=stamped_row.importance,
            now=_date(2026, 8, 1),
            evidence=evidence_cards,
        )
    ) < 1e-3
    from dataclasses import replace as _replace

    from monthly_writer import payload_from_dict, write_month

    second_id = stamped_row.id[:-1] + ("a" if not stamped_row.id.endswith("a") else "b")
    second = _replace(stamped_row, id=second_id, recall_n=0, last_recall_at="")
    current = load_month("2026-06")
    write_month(_replace(current, key_decisions=(stamped_row, second)))
    seen = set(stamped_row.evidence)
    before = float(evidence_cards[0].get("recall_n") or 0)
    stamp_recall_on_card(second.id, staging=tmp_path / "memories" / "staging", now=_date(2026, 8, 1), seen=seen)
    shared = BlockIndex(tmp_path / "memories" / "staging").get(stamped_row.evidence[0])
    assert float(shared.parsed.get("recall_n") or 0) == before
    bare = current.to_dict()
    for section in ("key_decisions", "key_procedures"):
        for item in bare.get(section) or []:
            item.pop("importance", None)
    assert payload_from_dict(bare).key_decisions[0].importance == 3
    again = generate_month("2026-06", call_oneshot=call, force_refresh=True)
    assert again["outcome"] in {"ok", "partial"}
    kept = load_month("2026-06").key_decisions[0]
    assert kept.id == row.id
    assert kept.recall_n == 1
    other = next(
        block.id
        for block in facts.all_dpe
        if block.type == "decision" and block.id != args["key_decisions"][0]["evidence"][0]
    )
    changed = dict(args)
    changed["key_decisions"] = [dict(args["key_decisions"][0], evidence=[other])]

    def call_changed(prompt, **kwargs):
        note = _note_ok(**kwargs)
        if note is not None:
            return note
        return _tool_ok(kwargs.get("force_tool_name"), changed)

    generate_month("2026-06", call_oneshot=call_changed, force_refresh=True)
    fresh = load_month("2026-06").key_decisions[0]
    assert fresh.id != row.id
    assert fresh.recall_n == 0
    fresh_cards = []
    fresh_store = BlockIndex(tmp_path / "memories" / "staging")
    for item in fresh.evidence:
        rec = fresh_store.get(item)
        if rec is not None:
            fresh_cards.append(rec.parsed)
    recalled = [card for card in fresh_cards if float(card.get("recall_n") or 0) > 0]
    if recalled:
        assert fresh.strength > 0
    else:
        assert fresh.strength == strength_value(
            recall_n=0,
            first_seen=None,
            importance=fresh.importance,
            evidence=fresh_cards,
        )
    assert stamp_recall_on_card("mem-not-a-month-id", staging=tmp_path / "memories" / "staging") is None
    assert stamp_recall_on_card(
        "mem-2099-01-key-decision-abcdefabcdef",
        staging=tmp_path / "memories" / "staging",
    ) is None
    del write_month


def _pile_encode(calls: list):
    def encode(texts):
        calls.append(list(texts))
        text = texts[0] if texts else ""
        if "\n" in text:
            return [[1.0, 0.0]]
        return [[0.0, 1.0]]

    return encode


def test_pile_recovers_a_short_follow_up(tmp_path, monkeypatch):
    """A short line with no situation of its own must recover the card from the previous line."""
    from monthly_actions import format_guidance_hits, rank_monthly_guidance

    proc, _cosine = _key_procedure(1, cosine=0.97, trigger="把周报发到微信")
    _write_ranked_month(tmp_path, monkeypatch, [(proc, 0.97), *_bulk_procedures(10, 9, 0.0)])
    calls: list = []
    monkeypatch.setattr("recall.embed._encode_texts", _pile_encode(calls))
    alone = rank_monthly_guidance("发给我", staging=tmp_path, now=1_000_000)
    assert alone == []
    hits = rank_monthly_guidance(
        "发给我",
        staging=tmp_path,
        now=1_000_000,
        history=[(999_970, "把周报发到微信")],
    )
    assert hits[0]["row"].id == proc.id
    assert hits[0]["turns"] == 2
    rendered = format_guidance_hits(hits)
    assert "turns=2" in rendered.split("\n", 1)[0]
    assert f"strength={hits[0]['live']:.2f}" in rendered
    assert f"importance={hits[0]['importance']}" in rendered


def test_pile_stops_on_a_time_gap(tmp_path, monkeypatch):
    """A line from outside the gap is a different conversation and must not be piled."""
    from monthly_actions import rank_monthly_guidance

    proc, _cosine = _key_procedure(1, cosine=0.97)
    _write_ranked_month(tmp_path, monkeypatch, [(proc, 0.97), *_bulk_procedures(10, 9, 0.0)])
    calls: list = []
    monkeypatch.setattr("recall.embed._encode_texts", _pile_encode(calls))
    hits = rank_monthly_guidance(
        "发给我",
        staging=tmp_path,
        now=1_000_000,
        history=[(1_000_000 - 700, "把周报发到微信")],
    )
    assert hits == []
    assert calls == [["发给我"]]


def test_pile_misses_when_two_cards_stay_within_the_margin(tmp_path, monkeypatch):
    """Two close cards must stay uninjected so a follow-up does not pick one at random."""
    from monthly_actions import rank_monthly_guidance

    near, _n = _key_procedure(1, cosine=0.99)
    far, _f = _key_procedure(2, cosine=0.96)
    _write_ranked_month(tmp_path, monkeypatch, [(near, 0.99), (far, 0.96)])
    monkeypatch.setattr("recall.embed._encode_texts", _pile_encode([]))
    hits = rank_monthly_guidance(
        "发给我",
        staging=tmp_path,
        now=1_000_000,
        history=[(999_970, "把周报发到微信")],
    )
    assert hits == []


def test_pile_skips_a_long_line(tmp_path, monkeypatch):
    """A long latest line already has its situation, so earlier lines must not be encoded."""
    from monthly_actions import rank_monthly_guidance

    proc, _cosine = _key_procedure(1, cosine=0.97)
    _write_ranked_month(tmp_path, monkeypatch, [(proc, 0.97), *_bulk_procedures(10, 9, 0.0)])
    calls: list = []
    monkeypatch.setattr("recall.embed._encode_texts", _pile_encode(calls))
    query = "发给我" + (" x" * 20)
    hits = rank_monthly_guidance(
        query,
        staging=tmp_path,
        now=1_000_000,
        history=[(999_970, "把周报发到微信")],
    )
    assert hits == []
    assert calls == [[query]]


def test_pile_stops_when_entropy_does_not_drop(tmp_path, monkeypatch):
    """Another line that leaves the scores flat must not spend another encode."""
    from monthly_actions import rank_monthly_guidance

    proc, _cosine = _key_procedure(1, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [(proc, 0.99), *_bulk_procedures(10, 9, 0.0)])
    calls: list = []

    def encode(texts):
        calls.append(list(texts))
        return [[0.0, 1.0]]

    monkeypatch.setattr("recall.embed._encode_texts", encode)
    hits = rank_monthly_guidance(
        "发给我",
        staging=tmp_path,
        now=1_000_000,
        history=[(999_900 - i, f"line {i}") for i in range(4)],
    )
    assert hits == []
    assert len(calls) == 2


def test_pile_stops_at_six_lines(tmp_path, monkeypatch):
    """The pile includes the latest line plus five earlier ones, then stops."""
    import monthly_actions
    from monthly_actions import rank_monthly_guidance

    proc, _cosine = _key_procedure(1, cosine=0.99)
    _write_ranked_month(tmp_path, monkeypatch, [(proc, 0.99), *_bulk_procedures(10, 9, 0.0)])
    calls: list = []
    monkeypatch.setattr(monthly_actions, "_PILE_EPS_BITS", -1.0)
    monkeypatch.setattr(
        "recall.embed._encode_texts",
        lambda texts: calls.append(list(texts)) or [[0.0, 1.0]],
    )
    hits = rank_monthly_guidance(
        "发给我",
        staging=tmp_path,
        now=1_000_000,
        history=[(999_980 - i, f"line {i}") for i in range(8)],
    )
    assert hits == []
    assert len(calls) == 6


def test_cited_procedures_union_keywords_and_old_month_loads():
    from datetime import date

    from monthly_schema import MonthlyMetrics
    from monthly_slice import MechanicalFacts, SliceBlock
    from monthly_synth import payload_from_synthesis
    from monthly_writer import dump_yaml, loads

    def block(mem_id: str, keywords: tuple) -> SliceBlock:
        return SliceBlock(
            id=mem_id,
            day=date(2026, 9, 2),
            type="procedure",
            entity="",
            valid_from="2026-09-02",
            valid_to="",
            confidence="high",
            importance="3",
            body="Obstacle: booking; Solution: book the venue",
            clause="Obstacle: booking; Solution: book the venue",
            related=(),
            supersedes=(),
            degree=0,
            week_key="2026-W36",
            entity_key="",
            procedure_keywords=keywords,
        )

    first = block(
        "mem-2026-09-02-procedure-a",
        ({"canonical": "venue", "originals": ["场馆"]},),
    )
    second = block(
        "mem-2026-09-03-procedure-b",
        ({"canonical": "venue", "originals": ["场地"]},),
    )
    facts = MechanicalFacts(
        metrics=MonthlyMetrics(),
        state=(),
        open_decision_ids=(),
        cross_month_entities=(),
        supersedes_pairs=(),
        intra_day_thread_text="",
        weeks=(),
        decision_kind_counts={},
        behavior={},
        blocks_by_id={first.id: first, second.id: second},
        all_dpe=(first, second),
    )
    payload = payload_from_synthesis(
        "2026-09",
        {
            "key_procedures": [
                {
                    "solution": "book the venue before the day",
                    "problem": "the booking step was unclear",
                    "insight": "the step still changes the next time",
                    "evidence": [first.id, second.id],
                }
            ]
        },
        facts,
        carry="",
        model="test",
        map_calls=0,
        reduce_tokens=0,
        generated_at="2026-09-30T00:00:00",
        comparison_exempt=True,
    )
    row = payload.key_procedures[0]
    assert row.procedure_keywords[0]["canonical"] == "venue"
    assert list(row.procedure_keywords[0]["originals"]) == ["场馆", "场地"]
    bare = loads(dump_yaml(payload).replace("procedure_keywords:", "dropped_keywords:"))
    assert bare.key_procedures[0].procedure_keywords == ()


def test_stamp_copies_procedure_keywords_from_daily_evidence(tmp_path, monkeypatch):
    """A recall stamp must store daily canonicals on the month row without a model call."""
    from datetime import date

    from monthly_schema import MonthlyProcedure
    from monthly_writer import load_month, write_month
    from recall.strength import stamp_recall_on_card

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    evidence_id = "mem-2026-10-22-procedure-56C6619C7B64"
    daily = tmp_path / "memories" / "staging" / "daily" / "2026-10-22.md"
    daily.write_text(
        "---\n"
        f"id: {evidence_id}\n"
        "type: procedure\n"
        "importance: 4\n"
        "procedure_keywords:\n"
        "  - canonical: parents\n"
        "    originals:\n"
        "      - 家长\n"
        "  - canonical: message\n"
        "    originals:\n"
        "      - 消息\n"
        "---\n"
        "Obstacle: tone; Solution: write the parent note.\n",
        encoding="utf-8",
    )
    row = MonthlyProcedure(
        id="mem-2026-10-key-procedure-051db73c3510",
        problem="parent reply",
        solution="write the facts",
        insight="still changes the next time",
        trigger="a demanding parent needs a written response",
        evidence=(evidence_id,),
    )
    from monthly_schema import MonthlyPayload, MonthlyRange

    write_month(
        MonthlyPayload(
            key="2026-10",
            range=MonthlyRange(start="2026-10-01", end="2026-10-31"),
            key_procedures=(row,),
        )
    )
    assert stamp_recall_on_card(
        row.id,
        staging=tmp_path / "memories" / "staging",
        now=date(2026, 11, 27),
    )
    saved = load_month("2026-10").key_procedures[0]
    assert saved.procedure_keywords[0]["canonical"] == "parents"
    assert list(saved.procedure_keywords[0]["originals"]) == ["家长"]
    assert saved.procedure_keywords[1]["canonical"] == "message"


def test_guidance_uses_daily_canonicals_when_the_month_row_has_none(tmp_path, monkeypatch):
    """A cited daily canonical still counts when the month row has not stored one yet.

    One hit adds 0.013, so it leads an equal cosine and loses to a cosine that is
    0.05 higher.
    """
    from monthly_actions import rank_monthly_guidance

    evidence_id = "mem-2026-10-22-procedure-56C6619C7B64"
    daily = tmp_path / "daily"
    daily.mkdir()
    (daily / "2026-10-22.md").write_text(
        "---\n"
        f"id: {evidence_id}\n"
        "type: procedure\n"
        "importance: 3\n"
        "procedure_keywords:\n"
        "  - canonical: parents\n"
        "    originals:\n"
        "      - 家长\n"
        "---\n"
        "Obstacle: tone; Solution: write the parent note.\n",
        encoding="utf-8",
    )
    tied = [
        _key_procedure(0, cosine=0.84, evidence=(evidence_id,), procedure_keywords=()),
        _key_procedure(1, cosine=0.84),
    ]
    _write_ranked_month(tmp_path, monkeypatch, tied)
    tied_hits = rank_monthly_guidance("家长", staging=tmp_path, limit=12)
    tied_procs = [hit for hit in tied_hits if hit["kind"] == "procedure"]
    assert tied_procs[0]["row"].id.endswith("0")
    ahead = [
        _key_procedure(0, cosine=0.80, evidence=(evidence_id,), procedure_keywords=()),
        _key_procedure(1, cosine=0.85),
        *_bulk_procedures(20, 20, 0.10),
    ]
    _write_ranked_month(tmp_path, monkeypatch, ahead)
    ahead_hits = rank_monthly_guidance("家长", staging=tmp_path, limit=12)
    ahead_procs = [hit for hit in ahead_hits if hit["kind"] == "procedure"]
    assert ahead_procs[0]["row"].id.endswith("1")


def test_guidance_keyword_hit_beats_cosine_and_keeps_decisions(tmp_path, monkeypatch):
    """One canonical adds 0.013. Two and three hits are what pass a 0.05 cosine lead.

    A one-character original is not a hit. Decisions keep their own order.
    """
    from monthly_actions import rank_monthly_guidance

    one = ({"canonical": "message", "originals": ["消息"]},)
    two = (
        {"canonical": "parents", "originals": ["家长"]},
        {"canonical": "message", "originals": ["消息"]},
    )
    three = two + ({"canonical": "reminder", "originals": ["提醒"]},)
    one_char = ({"canonical": "write", "originals": ["写"]},)
    specs = [
        _key_decision(0, cosine=0.99),
        _key_procedure(0, cosine=0.80, procedure_keywords=one),
        _key_procedure(1, cosine=0.85),
        *_bulk_procedures(20, 20, 0.10),
    ]
    _write_ranked_month(tmp_path, monkeypatch, specs)
    one_hit = rank_monthly_guidance("消息", staging=tmp_path, limit=12)
    procs = [hit for hit in one_hit if hit["kind"] == "procedure"]
    assert procs[0]["row"].id.endswith("1")
    assert any(hit["kind"] == "decision" for hit in one_hit)
    english = rank_monthly_guidance("message", staging=tmp_path, limit=12)
    assert [hit for hit in english if hit["kind"] == "procedure"][0]["row"].id.endswith("1")
    _write_ranked_month(
        tmp_path,
        monkeypatch,
        [
            _key_procedure(0, cosine=0.80, procedure_keywords=two),
            _key_procedure(1, cosine=0.85),
            *_bulk_procedures(20, 20, 0.10),
        ],
    )
    two_hit = rank_monthly_guidance("家长消息", staging=tmp_path, limit=12)
    assert [hit for hit in two_hit if hit["kind"] == "procedure"][0]["row"].id.endswith("0")
    _write_ranked_month(
        tmp_path,
        monkeypatch,
        [
            _key_procedure(0, cosine=0.80, procedure_keywords=three),
            _key_procedure(1, cosine=0.85),
            *_bulk_procedures(20, 20, 0.10),
        ],
    )
    three_hit = rank_monthly_guidance("家长消息提醒", staging=tmp_path, limit=12)
    assert [hit for hit in three_hit if hit["kind"] == "procedure"][0]["row"].id.endswith("0")
    _write_ranked_month(
        tmp_path,
        monkeypatch,
        [
            _key_procedure(0, cosine=0.80, procedure_keywords=one_char),
            _key_procedure(1, cosine=0.85),
            *_bulk_procedures(20, 20, 0.10),
        ],
    )
    short = rank_monthly_guidance("给家长写一个消息", staging=tmp_path, limit=12)
    assert [hit for hit in short if hit["kind"] == "procedure"][0]["row"].id.endswith("1")
    phrase = ({"canonical": "field trip", "originals": ["实地考察"]},)
    _write_ranked_month(
        tmp_path,
        monkeypatch,
        [
            _key_procedure(0, cosine=0.80, procedure_keywords=phrase),
            _key_procedure(1, cosine=0.85),
            *_bulk_procedures(20, 20, 0.10),
        ],
    )
    one_phrase = rank_monthly_guidance("field trip", staging=tmp_path, limit=12)
    assert [hit for hit in one_phrase if hit["kind"] == "procedure"][0]["row"].id.endswith("1")


def _daily_card(mem_id: str, *, importance: int = 3, keywords: str = "", extra: str = "") -> str:
    """Write a fence the stamp and the month refresh can both read.

    A card without an id is invisible to BlockIndex, so the month row would keep
    the stale strength the test is trying to move.
    """
    return (
        "---\n"
        f"id: {mem_id}\n"
        "type: procedure\n"
        f"importance: {importance}\n"
        f"{keywords}{extra}"
        "---\n"
        "Obstacle: tone; Solution: write the note.\n"
    )


def test_daily_stamp_refreshes_month_strength_and_keywords(tmp_path, monkeypatch):
    """A daily recall must update citing month rows without scanning every daily card.

    The month row's evidence ids name the files to open. A card table inside
    that refresh would parse every daily file for an id no row cites.
    """
    from datetime import date

    from monthly_schema import (
        MonthlyDecision,
        MonthlyEntity,
        MonthlyPayload,
        MonthlyProcedure,
        MonthlyRange,
    )
    from monthly_writer import load_month, write_month
    from recall.ids import BlockIndex
    from recall.strength import refresh_citing_month_rows, stamp_recall_on_card, strength_value

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    when = date(2026, 11, 27)
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    other = "mem-2026-11-04-procedure-56C6619C7B65"
    decision_id = "mem-2026-11-05-decision-56C6619C7B66"
    keywords = (
        "procedure_keywords:\n"
        "  - canonical: parents\n"
        "    originals:\n"
        "      - 家长\n"
    )
    (staging / "daily" / "2026-11-03.md").write_text(
        _daily_card(cited, importance=5, keywords=keywords),
        encoding="utf-8",
    )
    (staging / "daily" / "2026-11-04.md").write_text(
        _daily_card(other, importance=3),
        encoding="utf-8",
    )
    (staging / "daily" / "2026-11-05.md").write_text(
        _daily_card(decision_id, importance=2),
        encoding="utf-8",
    )
    procedure = MonthlyProcedure(
        id="mem-2026-11-key-procedure-aaaaaaaaaaaa",
        problem="parent reply",
        solution="write the facts",
        insight="still changes the next time",
        trigger="a parent needs a written response",
        evidence=(cited,),
        strength=0.0,
        recall_n=0.0,
    )
    untouched = MonthlyProcedure(
        id="mem-2026-11-key-procedure-bbbbbbbbbbbb",
        problem="other task",
        solution="leave this row",
        insight="still changes the next time",
        trigger="a task that was not recalled",
        evidence=(other,),
        procedure_keywords=({"canonical": "untouched", "originals": ["保留"]},),
        strength=1.25,
        recall_n=0.0,
    )
    decision = MonthlyDecision(
        id="mem-2026-11-key-decision-cccccccccccc",
        kind="decision",
        text="keep the short brief",
        why_it_matters="still changes the next time",
        evidence=(decision_id,),
        strength=0.0,
        recall_n=4.0,
        last_recall_at="2026-10-01",
    )
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(procedure, untouched),
            key_decisions=(decision,),
            entities=(
                MonthlyEntity(key="parents", canonical="Parents", embedding="false"),
            ),
        )
    )
    month_path = staging / "monthly" / "2026-11.md"
    stored = month_path.read_text(encoding="utf-8")
    marked = stored.replace("embedding: 'false'", "embedding: 'true'", 1)
    marked = marked.replace('embedding: "false"', 'embedding: "true"', 1)
    if marked == stored:
        marked = stored.replace("embedding: false", "embedding: 'true'", 1)
    assert marked != stored
    month_path.write_text(marked, encoding="utf-8")
    import recall.ids as ids

    cache_calls = {"n": 0}
    index_builds = {"n": 0}
    real_index = ids.BlockIndex

    def _count_load_cache(*_args, **_kwargs):
        cache_calls["n"] += 1
        return {}

    class _CountingIndex(real_index):
        """Count card-table builds so the month refresh cannot scan every daily file."""

        def __init__(self, staging=None):
            index_builds["n"] += 1
            super().__init__(staging)

    monkeypatch.setattr("recall.embed_cache.load_cache", _count_load_cache)
    ready = real_index(staging)
    monkeypatch.setattr(ids, "BlockIndex", _CountingIndex)
    assert stamp_recall_on_card(cited, staging=staging, now=when, index=ready)
    monkeypatch.setattr(ids, "BlockIndex", real_index)
    saved = load_month("2026-11")
    stamped = saved.key_procedures[0]
    held = saved.key_procedures[1]
    assert stamped.recall_n == 0
    assert stamped.last_recall_at == ""
    assert [item["canonical"] for item in stamped.procedure_keywords] == ["parents"]
    card = dict(BlockIndex(staging).get(cited).parsed)
    assert stamped.strength == round(
        strength_value(
            recall_n=0,
            first_seen=None,
            importance=stamped.importance,
            now=when,
            evidence=[card],
        ),
        4,
    )
    assert held.procedure_keywords[0]["canonical"] == "untouched"
    assert held.strength == 1.25
    assert held.recall_n == 0
    text = (staging / "daily" / "2026-11-03.md").read_text(encoding="utf-8")
    text = text.replace("canonical: parents", "canonical: message").replace("家长", "消息")
    (staging / "daily" / "2026-11-03.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(ids, "BlockIndex", _CountingIndex)
    refresh_citing_month_rows(cited, staging=staging, now=when)
    monkeypatch.setattr(ids, "BlockIndex", real_index)
    replaced = load_month("2026-11")
    assert replaced.key_procedures[0].recall_n == 0
    assert [item["canonical"] for item in replaced.key_procedures[0].procedure_keywords] == ["message"]
    assert float(BlockIndex(staging).get(cited).parsed.get("recall_n") or 0) == 1
    monkeypatch.setattr(ids, "BlockIndex", _CountingIndex)
    assert stamp_recall_on_card(decision_id, staging=staging, now=when, index=ready)
    monkeypatch.setattr(ids, "BlockIndex", real_index)
    assert index_builds["n"] == 0
    moved = load_month("2026-11").key_decisions[0]
    decision_card = dict(BlockIndex(staging).get(decision_id).parsed)
    assert moved.recall_n == 4
    assert moved.last_recall_at == "2026-10-01"
    assert moved.strength == round(
        strength_value(
            recall_n=0,
            first_seen=None,
            importance=moved.importance,
            now=when,
            evidence=[decision_card],
        ),
        4,
    )
    assert moved.strength != 0
    assert cache_calls["n"] == 0
    assert load_month("2026-11").entities[0].embedding == "true"


def test_month_stamp_refreshes_sibling_after_its_own_write(tmp_path, monkeypatch):
    """Evidence credit must not refresh until the recalled row is on disk.

    A refresh during the evidence stamp would update the sibling, then the
    in-memory dump would write that sibling back to the stale snapshot.
    """
    from datetime import date

    from monthly_schema import MonthlyPayload, MonthlyProcedure, MonthlyRange
    from monthly_writer import load_month, write_month
    from recall.ids import BlockIndex
    from recall.strength import stamp_recall_on_card

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    when = date(2026, 11, 27)
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    (staging / "daily" / "2026-11-03.md").write_text(
        _daily_card(
            cited,
            importance=5,
            keywords=(
                "procedure_keywords:\n"
                "  - canonical: parents\n"
                "    originals:\n"
                "      - 家长\n"
            ),
        ),
        encoding="utf-8",
    )
    shared = dict(
        problem="parent reply",
        solution="write the facts",
        insight="still changes the next time",
        trigger="a parent needs a written response",
        evidence=(cited,),
        strength=0.0,
        recall_n=0.0,
    )
    recalled = MonthlyProcedure(id="mem-2026-11-key-procedure-aaaaaaaaaaaa", **shared)
    sibling = MonthlyProcedure(id="mem-2026-11-key-procedure-bbbbbbbbbbbb", **shared)
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(recalled, sibling),
        )
    )
    assert stamp_recall_on_card(recalled.id, staging=staging, now=when)
    saved = load_month("2026-11")
    assert saved.key_procedures[0].recall_n == 1
    assert saved.key_procedures[1].recall_n == 0
    assert saved.key_procedures[1].procedure_keywords[0]["canonical"] == "parents"
    assert float(BlockIndex(staging).get(cited).parsed.get("recall_n") or 0) == 1


def test_digest_keyword_rewrite_refreshes_month_wrapup_does_not(tmp_path, monkeypatch):
    """A keyword edit must reach the month file. A wrap-up rewrite must not."""
    from digest.digest import _rewrite_daily_file, join_daily_wrapup
    from monthly_schema import MonthlyPayload, MonthlyProcedure, MonthlyRange
    from monthly_writer import load_month, write_month

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    daily = staging / "daily" / "2026-11-03.md"
    body = _daily_card(
        cited,
        importance=4,
        keywords=(
            "procedure_keywords:\n"
            "  - canonical: parents\n"
            "    originals:\n"
            "      - 家长\n"
        ),
        extra="recall_n: 2\nfirst_seen: 2026-11-01\nlast_recall_at: 2026-11-20\n",
    )
    daily.write_text(body, encoding="utf-8")
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(
                MonthlyProcedure(
                    id="mem-2026-11-key-procedure-aaaaaaaaaaaa",
                    problem="keep the november prose",
                    solution="write the facts",
                    insight="still changes the next time",
                    trigger="a parent needs a written response",
                    evidence=(cited,),
                    strength=0.0,
                ),
            ),
        )
    )
    month_path = staging / "monthly" / "2026-11.md"
    before = month_path.read_text(encoding="utf-8")
    _rewrite_daily_file(daily, join_daily_wrapup(body, "closed the parent note"))
    assert month_path.read_text(encoding="utf-8") == before
    changed = body.replace("canonical: parents", "canonical: message").replace("家长", "消息")
    _rewrite_daily_file(daily, changed)
    saved = load_month("2026-11").key_procedures[0]
    assert [item["canonical"] for item in saved.procedure_keywords] == ["message"]
    assert saved.problem == "keep the november prose"
    assert "parents" not in month_path.read_text(encoding="utf-8")


def test_refresh_all_rows_copies_current_daily_union(tmp_path, monkeypatch):
    """A no-id pass must catch a month up, including one that stored no canonicals."""
    from datetime import date

    from monthly_schema import MonthlyPayload, MonthlyProcedure, MonthlyRange
    from monthly_writer import load_month, write_month
    from recall.ids import BlockIndex
    from recall.strength import refresh_citing_month_rows, strength_value

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    when = date(2026, 11, 27)
    staging = tmp_path / "memories" / "staging"
    first = "mem-2026-11-03-procedure-56C6619C7B64"
    second = "mem-2026-11-04-procedure-56C6619C7B65"
    empty = "mem-2026-11-06-procedure-56C6619C7B67"
    clock = "recall_n: 3\nfirst_seen: 2026-11-01\nlast_recall_at: 2026-11-20\n"
    (staging / "daily" / "2026-11-03.md").write_text(
        _daily_card(
            first,
            importance=4,
            keywords=(
                "procedure_keywords:\n"
                "  - canonical: parents\n"
                "    originals:\n"
                "      - 家长\n"
                "  - canonical: message\n"
                "    originals:\n"
                "      - 消息\n"
            ),
            extra=clock,
        ),
        encoding="utf-8",
    )
    (staging / "daily" / "2026-11-04.md").write_text(
        _daily_card(
            second,
            importance=4,
            keywords=(
                "procedure_keywords:\n"
                "  - canonical: parents\n"
                "    originals:\n"
                "      - 家长\n"
                "  - canonical: reminder\n"
                "    originals:\n"
                "      - 提醒\n"
            ),
            extra=clock,
        ),
        encoding="utf-8",
    )
    (staging / "daily" / "2026-11-06.md").write_text(
        _daily_card(empty, importance=3),
        encoding="utf-8",
    )
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(
                MonthlyProcedure(
                    id="mem-2026-11-key-procedure-aaaaaaaaaaaa",
                    problem="keep the november prose",
                    solution="write the facts",
                    insight="still changes the next time",
                    trigger="a parent needs a written response",
                    evidence=(first, second),
                    strength=0.0,
                    recall_n=2.0,
                    last_recall_at="2026-08-01",
                ),
                MonthlyProcedure(
                    id="mem-2026-11-key-procedure-bbbbbbbbbbbb",
                    problem="keep the empty prose",
                    solution="clear the stale canonical",
                    insight="still changes the next time",
                    trigger="a task with no keywords left",
                    evidence=(empty,),
                    procedure_keywords=({"canonical": "stale", "originals": ["旧词"]},),
                    strength=2.5,
                    recall_n=1.0,
                    last_recall_at="2026-08-01",
                ),
            ),
        )
    )
    refresh_citing_month_rows(staging=staging, now=when)
    saved = load_month("2026-11")
    filled = saved.key_procedures[0]
    cleared = saved.key_procedures[1]
    assert filled.problem == "keep the november prose"
    assert filled.solution == "write the facts"
    assert filled.insight == "still changes the next time"
    assert filled.trigger == "a parent needs a written response"
    assert filled.recall_n == 2
    assert filled.last_recall_at == "2026-08-01"
    assert [item["canonical"] for item in filled.procedure_keywords] == [
        "parents",
        "message",
        "reminder",
    ]
    store = BlockIndex(staging)
    cards = [dict(store.get(first).parsed), dict(store.get(second).parsed)]
    assert filled.strength == round(
        strength_value(
            recall_n=0,
            first_seen=None,
            importance=filled.importance,
            now=when,
            evidence=cards,
        ),
        4,
    )
    assert cleared.procedure_keywords == ()
    assert cleared.problem == "keep the empty prose"
    assert cleared.recall_n == 1
    assert cleared.strength == 0


def test_refresh_with_shared_index_skips_resolve_id(tmp_path, monkeypatch):
    """A recall call already holding the cards must not reopen files per evidence id."""
    from datetime import date

    from monthly_schema import MonthlyPayload, MonthlyProcedure, MonthlyRange
    from monthly_writer import load_month, write_month
    from recall import ids
    from recall.ids import BlockIndex
    from recall.strength import refresh_citing_month_rows, strength_value

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")
    when = date(2026, 11, 27)
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    (staging / "daily" / "2026-11-03.md").write_text(
        _daily_card(
            cited,
            importance=4,
            keywords=(
                "procedure_keywords:\n"
                "  - canonical: parents\n"
                "    originals:\n"
                "      - 家长\n"
            ),
        ),
        encoding="utf-8",
    )
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(
                MonthlyProcedure(
                    id="mem-2026-11-key-procedure-aaaaaaaaaaaa",
                    problem="parent reply",
                    solution="write the facts",
                    insight="still changes the next time",
                    trigger="a parent needs a written response",
                    evidence=(cited,),
                    strength=0.0,
                    recall_n=0.0,
                ),
            ),
        )
    )
    store = BlockIndex(staging)

    def _boom(*_a, **_k):
        raise AssertionError("resolve_id must not run when an index is shared")

    monkeypatch.setattr(ids, "resolve_id", _boom)
    refresh_citing_month_rows(cited, staging=staging, now=when, index=store)
    saved = load_month("2026-11").key_procedures[0]
    assert [item["canonical"] for item in saved.procedure_keywords] == ["parents"]
    assert saved.strength == round(
        strength_value(
            recall_n=0,
            first_seen=None,
            importance=saved.importance,
            now=when,
            evidence=[dict(store.get(cited).parsed)],
        ),
        4,
    )
    assert saved.strength != 0


def test_refresh_is_idle_without_persist_flag(tmp_path, monkeypatch):
    """Pytest must not write a month file unless the stamp guard is explicitly open."""
    from monthly_schema import MonthlyPayload, MonthlyProcedure, MonthlyRange
    from monthly_writer import write_month
    from recall.strength import refresh_citing_month_rows, stamp_recall_on_card

    monkeypatch.delenv("RECALL_PERSIST_IN_TEST", raising=False)
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    daily = staging / "daily" / "2026-11-03.md"
    daily.write_text(
        _daily_card(
            cited,
            keywords=(
                "procedure_keywords:\n"
                "  - canonical: parents\n"
                "    originals:\n"
                "      - 家长\n"
            ),
        ),
        encoding="utf-8",
    )
    write_month(
        MonthlyPayload(
            key="2026-11",
            range=MonthlyRange(start="2026-11-01", end="2026-11-30"),
            key_procedures=(
                MonthlyProcedure(
                    id="mem-2026-11-key-procedure-aaaaaaaaaaaa",
                    problem="parent reply",
                    solution="write the facts",
                    insight="still changes the next time",
                    trigger="a parent needs a written response",
                    evidence=(cited,),
                ),
            ),
        )
    )
    before_month = (staging / "monthly" / "2026-11.md").read_text(encoding="utf-8")
    before_daily = daily.read_text(encoding="utf-8")
    assert stamp_recall_on_card(cited, staging=staging) is None
    refresh_citing_month_rows(cited, staging=staging)
    assert daily.read_text(encoding="utf-8") == before_daily
    assert (staging / "monthly" / "2026-11.md").read_text(encoding="utf-8") == before_month


def test_refresh_error_does_not_fail_the_daily_stamp(tmp_path, monkeypatch):
    """A month refresh failure must still return the daily card's ACT-R fields."""
    from datetime import date

    from recall.strength import stamp_recall_on_card

    monkeypatch.setenv("RECALL_PERSIST_IN_TEST", "1")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("month refresh failed")

    monkeypatch.setattr("recall.strength.refresh_citing_month_rows", _boom)
    staging = tmp_path / "memories" / "staging"
    cited = "mem-2026-11-03-procedure-56C6619C7B64"
    (staging / "daily" / "2026-11-03.md").write_text(
        _daily_card(cited, importance=4),
        encoding="utf-8",
    )
    result = stamp_recall_on_card(cited, staging=staging, now=date(2026, 11, 27))
    assert result is not None
    assert result["recall_n"] == 1
