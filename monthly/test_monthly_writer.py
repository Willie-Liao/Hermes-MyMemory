"""YAML writer round-trip and atomic replace."""

from __future__ import annotations

from monthly_schema import (
    MonthlyPayload,
    MonthlyProgress,
    MonthlyRange,
    MonthlySummaryItem,
    MonthlyUserImage,
    payload_to_dict,
)
from monthly_writer import dump_yaml, load_month, loads, write_month


def _payload() -> MonthlyPayload:
    return MonthlyPayload(
        key="2026-08",
        weeks=("2026-W32",),
        range=MonthlyRange(start="2026-08-01", end="2026-08-31"),
        summary=(MonthlySummaryItem(text="one line", weeks=()),),
        core_progress=(
            MonthlyProgress(
                id="cp-1",
                title="t",
                body="b",
                evidence=("mem-2026-08-12-event-9625547B667B",),
            ),
        ),
    )


def test_monthly_compatibility_round_trips_without_changing_legacy_rows():
    """Keep both card kinds readable when only some rows have structured scope."""
    from monthly_writer import payload_from_dict

    scope = {"task": "Draft a reminder", "audience": "any", "situation": None,
             "intent": "Request action", "constraints": [], "exclusions": ["Personal routine"]}
    raw = payload_to_dict(_payload())
    raw["key_decisions"] = [
        {"id": "decision-one", "text": "Be concise", "why_it_matters": "Avoid ambiguity", "evidence": ["daily-d"], "compatibility": scope},
        {"id": "decision-legacy", "text": "Be factual", "why_it_matters": "Avoid ambiguity", "evidence": ["daily-old"], "exceptions": "Legacy exception"},
    ]
    raw["key_procedures"] = [
        {"id": "procedure-one", "solution": "Name the deadline", "insight": "Clarify timing", "evidence": ["daily-p"], "compatibility": scope},
    ]
    restored = loads(dump_yaml(payload_from_dict(raw)))
    assert restored.key_decisions[0].compatibility == scope
    assert restored.key_procedures[0].compatibility == scope
    assert restored.key_decisions[1].compatibility is None
    assert restored.key_decisions[1].exceptions == "Legacy exception"
    assert "compatibility" not in payload_to_dict(restored)["key_decisions"][1]


def test_yaml_round_trip_byte_identical(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    payload = _payload()
    dumped = dump_yaml(payload)
    restored = loads(dumped)
    assert dump_yaml(restored) == dumped
    assert restored.range.start == "2026-08-01"


def test_write_month_uses_month_status_and_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = write_month(_payload())
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\nmonth: 2026-08\nmonth_status: pending\n---\n")
    loaded = load_month("2026-08")
    assert loaded.summary[0].text == "one line"
    assert isinstance(loaded.summary, tuple)
    assert loaded.range.start == "2026-08-01"
    from monthly_writer import dumps

    assert '"month_key"' in dumps(loaded)


def test_cognition_empty_reason_round_trips(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    payload = _payload()
    payload = MonthlyPayload(
        key=payload.key,
        weeks=payload.weeks,
        range=payload.range,
        summary=payload.summary,
        core_progress=payload.core_progress,
        user_image=MonthlyUserImage(cognition_empty_reason="no information from last month"),
    )
    write_month(payload)
    loaded = load_month("2026-08")
    assert loaded.user_image.cognition_empty_reason == "no information from last month"
    assert loaded.user_image.cognition_change == ()


def test_leftover_comparison_summary_is_ignored():
    from monthly_writer import payload_from_dict

    loaded = payload_from_dict(
        {
            "month_key": "2026-08",
            "comparison_with_last_month": {
                "unchanged": [],
                "changed": [],
                "suggestion": "keep the tone",
                "summary": "old paragraph",
                "empty_reason": "",
            },
        }
    )
    assert loaded.comparison_with_last_month.suggestion == "keep the tone"
    assert "summary" not in payload_to_dict(loaded)["comparison_with_last_month"]


def test_month_file_without_cognition_reason_still_loads():
    dumped = dump_yaml(_payload())
    legacy = "\n".join(line for line in dumped.splitlines() if "cognition_empty_reason" not in line) + "\n"
    restored = loads(legacy)
    assert restored.user_image.cognition_empty_reason == ""
    assert restored.user_image.cognition_change == ()


def test_write_month_atomic_on_serializer_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    path = write_month(_payload())
    original = path.read_text(encoding="utf-8")

    def boom(_payload):
        raise RuntimeError("serialize failed")

    import monthly_writer

    monkeypatch.setattr(monthly_writer, "dump_yaml", boom)
    try:
        monthly_writer.write_month(_payload())
    except RuntimeError:
        pass
    assert path.read_text(encoding="utf-8") == original


def test_pending_sections_round_trip_and_stay_off_when_empty(tmp_path, monkeypatch):
    from dataclasses import replace

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    bare = dump_yaml(_payload())
    assert "pending_sections" not in bare
    assert loads(bare).pending_sections == ()
    marked = replace(_payload(), pending_sections=("user_image", "comparison_with_last_month"))
    text = dump_yaml(marked)
    assert "pending_sections" in text
    restored = loads(text)
    assert restored.pending_sections == ("user_image", "comparison_with_last_month")
    assert dump_yaml(restored) == text


def test_key_order_pinned():
    dumped = dump_yaml(_payload())
    keys = [line.split(":")[0] for line in dumped.splitlines() if line and not line.startswith(" ") and ":" in line]
    assert keys[:6] == [
        "schema_version",
        "cycle",
        "month_key",
        "range",
        "weeks",
        "generated_at",
    ]
    assert "options" not in dumped
    assert "collaboration_steps" not in dumped
