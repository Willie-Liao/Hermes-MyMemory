# test_digest_bridge_cli.py
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from io import StringIO
from pathlib import Path

import pytest

BRIDGE = Path(__file__).with_name("bridge_cli.py")


def _run_bridge(payload: str, bridge: Path = BRIDGE) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(bridge)],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
    )


def _load_bridge_module():
    spec = importlib.util.spec_from_file_location("memory_digest_bridge_cli", BRIDGE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_bridge_adds_hermes_agent_to_sys_path(tmp_path, monkeypatch):
    """Loading digest bridge with HERMES_HOME set must put hermes-agent on sys.path."""
    hermes_home = tmp_path / "hermes_home"
    agent_root = hermes_home / "hermes-agent"
    gateway_pkg = agent_root / "gateway"
    gateway_pkg.mkdir(parents=True)
    (gateway_pkg / "__init__.py").write_text(
        'STUB_MARKER = "digest-bridge-path-test"\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    sys.modules.pop("gateway", None)
    sys.path[:] = [p for p in sys.path if Path(p).name != "hermes-agent"]

    _load_bridge_module()

    import gateway  # noqa: PLC0415 — must resolve via bridge bootstrap

    assert gateway.STUB_MARKER == "digest-bridge-path-test"
    assert str(agent_root) in sys.path

    sys.modules.pop("gateway", None)
    if str(agent_root) in sys.path:
        sys.path.remove(str(agent_root))


def test_bridge_keeps_running_hermes_ahead_of_leftover_checkout(tmp_path, monkeypatch):
    """A leftover home checkout must not jump in front of the Hermes tree already imported."""
    hermes_home = tmp_path / "hermes_home"
    agent_root = hermes_home / "hermes-agent"
    gateway_pkg = agent_root / "gateway"
    gateway_pkg.mkdir(parents=True)
    (gateway_pkg / "__init__.py").write_text(
        'STUB_MARKER = "leftover-should-not-win"\n',
        encoding="utf-8",
    )
    running = tmp_path / "running-hermes"
    running.mkdir()
    (running / "gateway").mkdir()
    (running / "gateway" / "__init__.py").write_text(
        'STUB_MARKER = "running-hermes"\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    sys.modules.pop("gateway", None)
    sys.path[:] = [p for p in sys.path if Path(p).name != "hermes-agent"]
    sys.path.insert(0, str(running))

    _load_bridge_module()

    import gateway  # noqa: PLC0415 — running tree must stay first

    assert gateway.STUB_MARKER == "running-hermes"
    assert str(agent_root) in sys.path
    assert sys.path.index(str(running)) < sys.path.index(str(agent_root))

    sys.modules.pop("gateway", None)
    for path_str in (str(agent_root), str(running)):
        if path_str in sys.path:
            sys.path.remove(path_str)


def test_bridge_unknown_op():
    proc = _run_bridge(json.dumps({"op": "nope", "args": {}}))
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "unknown" in payload.get("error", "").casefold()


@pytest.mark.parametrize("raw", ["null", "[]", '"x"'])
def test_bridge_non_object_json_returns_error_envelope(raw):
    proc = _run_bridge(raw)

    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "object" in payload.get("error", "").casefold()


def test_bridge_dispatches_request_weekly_reorganise(monkeypatch, capsys):
    bridge = _load_bridge_module()
    captured: dict = {}

    class FakeRun:
        @staticmethod
        def request_weekly_reorganise(*, date_str=None, session_key=None, force=True, **_k):
            captured.update(
                {
                    "date_str": date_str,
                    "session_key": session_key,
                    "force": force,
                }
            )
            return {"outcome": "rewritten", "date": date_str, "path": "/tmp/x.md"}

    monkeypatch.setattr(bridge, "_load_digest_run", lambda: FakeRun)
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "op": "request_weekly_reorganise",
                    "args": {
                        "date_str": "2026-07-20",
                        "session_key": "s1",
                        "force": True,
                    },
                }
            )
        ),
    )

    assert bridge.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["result"]["outcome"] == "rewritten"
    assert captured == {
        "date_str": "2026-07-20",
        "session_key": "s1",
        "force": True,
    }


def test_bridge_dispatches_request_resummarise(monkeypatch, capsys):
    bridge = _load_bridge_module()
    captured: dict = {}

    class FakeRun:
        @staticmethod
        def request_weekly_reorganise(*, date_str=None, session_key=None, force=True, **_k):
            captured.update(
                {
                    "date_str": date_str,
                    "session_key": session_key,
                    "force": force,
                }
            )
            return {"outcome": "rewritten", "date": date_str, "path": "/tmp/x.md"}

    monkeypatch.setattr(bridge, "_load_digest_run", lambda: FakeRun)
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "op": "request_resummarise",
                    "args": {
                        "session_key": "weekly-ui",
                        "session_id": "weekly-ui",
                        "date_str": "2026-07-20",
                        "force": True,
                    },
                }
            )
        ),
    )

    assert bridge.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["result"]["outcome"] == "rewritten"
    assert captured == {
        "date_str": "2026-07-20",
        "session_key": None,
        "force": True,
    }


def test_bridge_rejects_validate_weekly_spans(monkeypatch, capsys):
    """Span-watch ladder retired; Weekly UI must not dispatch validate_weekly_spans."""
    bridge = _load_bridge_module()
    monkeypatch.setattr(bridge, "_load_digest_run", lambda: object())
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "op": "validate_weekly_spans",
                    "args": {"week_key": "2026-W29"},
                }
            )
        ),
    )

    assert bridge.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert "unknown op" in payload["error"]


def test_bridge_dispatch_failure_returns_error_envelope(monkeypatch, capsys):
    bridge = _load_bridge_module()

    class FailingRun:
        @staticmethod
        def request_weekly_reorganise(**_k):
            raise RuntimeError("dispatch failed")

    monkeypatch.setattr(bridge, "_load_digest_run", lambda: FailingRun)
    monkeypatch.setattr(
        sys,
        "stdin",
        StringIO(
            json.dumps(
                {
                    "op": "request_weekly_reorganise",
                    "args": {"date_str": "2026-07-20", "force": True},
                }
            )
        ),
    )

    assert bridge.main() == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == {"ok": False, "error": "dispatch failed"}


def test_bridge_serve_handles_two_ndjson_requests_without_exit():
    """--serve must answer two lines and stay alive until stdin closes.

    One-shot spawn-and-wait is what made UI Reorganise wait for Phase-2 to finish.
    """
    proc = subprocess.Popen(
        [sys.executable, str(BRIDGE), "--serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    try:
        proc.stdin.write(json.dumps({"op": "nope", "args": {}}) + "\n")
        proc.stdin.write(json.dumps({"op": "nope2", "args": {}}) + "\n")
        proc.stdin.flush()
        first = proc.stdout.readline()
        second = proc.stdout.readline()
        assert proc.poll() is None
        a = json.loads(first)
        b = json.loads(second)
        assert a["ok"] is False
        assert "unknown" in str(a.get("error", "")).casefold()
        assert b["ok"] is False
        assert "unknown" in str(b.get("error", "")).casefold()
        proc.stdin.close()
        proc.wait(timeout=15)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
