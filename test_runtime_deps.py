"""Plugin load must install missing pyproject.toml dependencies without importing them.

A Hermes update creates an environment without these packages. Collection
sets PYTEST_CURRENT_TEST so importing MyMemory does not run pip.
A finished install still cannot register inside the load that Hermes already
abandoned, so the success path must restart the gateway from outside it.
distribution() reads metadata only, so tokenizers does not load the GTE stack.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE.parent) not in sys.path:
    sys.path.insert(0, str(_HERE.parent))

import MyMemory  # noqa: E402


_HEAVY_IMPORTS = {
    "tokenizers",
    "yaml",
    "pyyaml",
    "openai",
    "numpy",
    "onnxruntime",
}


def _allow_install(monkeypatch) -> None:
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("MYMEMORY_SKIP_RUNTIME_DEPS", raising=False)


def _applicable_specs() -> list[str]:
    """The marker line that matches this OS, so the other pin is not installed."""
    marked = "pkg-mac" if sys.platform == "darwin" else "pkg-other"
    return ["onnxruntime", "pyyaml", marked]


def _applicable_names() -> list[str]:
    marked = "pkg-mac" if sys.platform == "darwin" else "pkg-other"
    return ["onnxruntime", "pyyaml", marked]


def _deps_toml(*extra: str) -> str:
    """Stand-in pyproject so a test does not install the shipped runtime list."""
    rows = [
        "onnxruntime",
        "pyyaml",
        'pkg-mac; sys_platform == "darwin"',
        'pkg-other; sys_platform != "darwin"',
        *extra,
    ]
    body = ",\n".join(f"    {json.dumps(row)}" for row in rows)
    return f"[project]\ndependencies = [\n{body},\n]\n"


def _point_requirements(monkeypatch, tmp_path, body: str | None = None) -> None:
    path = tmp_path / "pyproject.toml"
    path.write_text(_deps_toml() if body is None else body, encoding="utf-8")
    monkeypatch.setattr(MyMemory, "_REQUIREMENTS_FILE", path)


def _pip_present(monkeypatch) -> None:
    real_spec = MyMemory.importlib.util.find_spec

    def spec_for(name):
        if name == "pip":
            return object()
        return real_spec(name)

    monkeypatch.setattr(MyMemory.importlib.util, "find_spec", spec_for)


def _distribution(monkeypatch, missing: set[str], installed: dict | None = None) -> None:
    """Report requirement names as absent without importing those packages."""

    def distribution(name):
        if installed is not None and installed.get("ok"):
            return object()
        if name in missing:
            raise MyMemory.importlib.metadata.PackageNotFoundError(name)
        return object()

    monkeypatch.setattr(MyMemory.importlib.metadata, "distribution", distribution)


def test_missing_imports_install_requirements_with_pip(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    _distribution(monkeypatch, set(_applicable_names()))
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)

    def fail_popen(*_args, **_kwargs):
        raise AssertionError("gateway restart must not run when modules stay missing")

    monkeypatch.setattr(MyMemory.subprocess, "Popen", fail_popen)
    MyMemory.ensure_runtime_deps(background=False)
    assert calls == [[sys.executable, "-m", "pip", "install", *_applicable_specs()]]


def test_present_imports_do_not_spawn_pip(monkeypatch, tmp_path, caplog):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _distribution(monkeypatch, set())
    real_import = MyMemory.importlib.import_module

    def refuse_runtime_import(name, package=None):
        if name in _HEAVY_IMPORTS:
            raise AssertionError(f"startup must not import {name}")
        return real_import(name, package)

    monkeypatch.setattr(MyMemory.importlib, "import_module", refuse_runtime_import)

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run when runtime imports succeed")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)

    def fail_popen(*_args, **_kwargs):
        raise AssertionError("gateway restart must not run when runtime imports succeed")

    monkeypatch.setattr(MyMemory.subprocess, "Popen", fail_popen)
    with caplog.at_level("INFO", logger="mymemory.runtime"):
        MyMemory.ensure_runtime_deps(background=False)
    assert f"{len(_applicable_names())} specs in " in caplog.text
    assert "missing=0" in caplog.text


def test_only_extra_requirement_line_is_installed(monkeypatch, tmp_path):
    """A dependency added to pyproject.toml is installed when the others are already present."""
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path, _deps_toml("openai"))
    _pip_present(monkeypatch)
    _distribution(monkeypatch, {"openai"})
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)

    def fail_popen(*_args, **_kwargs):
        raise AssertionError("gateway restart must not run when the new line stays missing")

    monkeypatch.setattr(MyMemory.subprocess, "Popen", fail_popen)
    MyMemory.ensure_runtime_deps(background=False)
    assert calls == [[sys.executable, "-m", "pip", "install", "openai"]]


def _notice_path(home: Path) -> Path:
    return home / "logs" / "mymemory-runtime-deps-notice.json"


def test_json5_missing_is_installed_from_real_requirements(monkeypatch, tmp_path):
    """A fresh Hermes env must install the shipped json5 spec, not a stand-in file."""
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _pip_present(monkeypatch)
    installed = {"ok": False}
    _distribution(monkeypatch, {"json5"}, installed)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        installed["ok"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    spawned: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        spawned.append(list(cmd))
        return object()

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        MyMemory.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None
    )
    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", lambda text: {"outcome": "sent"})

    MyMemory.ensure_runtime_deps(background=False)

    assert len(calls) == 1
    cmd = calls[0]
    assert cmd == [sys.executable, "-m", "pip", "install", "json5==0.18.0"]
    assert len(spawned) == 1
    notice = json.loads(_notice_path(tmp_path).read_text(encoding="utf-8"))
    assert notice["missing"] == ["json5"]


def _write_core_lock(home: Path, pins: dict[str, str]) -> Path:
    """Give harmonize a core Hermes lock that does not already include plugin-only pins."""
    lock = home / "hermes-agent" / "uv.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    blocks = ["version = 1", ""]
    for name, version in pins.items():
        blocks.extend(
            [
                "[[package]]",
                f'name = "{name}"',
                f'version = "{version}"',
                "",
            ]
        )
    lock.write_text("\n".join(blocks), encoding="utf-8")
    return lock


def _read_dep_specs(path: Path) -> list[str]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    return [spec for spec in data["project"]["dependencies"] if isinstance(spec, str)]


def test_harmonize_caps_and_raises_shared_lock_pins(monkeypatch, tmp_path):
    """A shared package must follow the Hermes lock, whether MyMemory asked for more or less.

    Unpinned and higher specs make PM disable the plugin. A lower pin leaves MyMemory
    behind the versions Hermes already resolved.
    """
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_core_lock(tmp_path, {"openai": "2.54.0"})
    body = (
        "[project]\n"
        "dependencies = [\n"
        '    "openai",\n'
        '    "openai>=3",\n'
        '    "openai==2.40.0",\n'
        "]\n"
    )
    _point_requirements(monkeypatch, tmp_path, body)
    _distribution(monkeypatch, set())

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run when rewritten pins are already installed")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)
    MyMemory.ensure_runtime_deps(background=False)
    specs = _read_dep_specs(MyMemory._REQUIREMENTS_FILE)
    assert specs == ["openai==2.54.0", "openai==2.54.0", "openai==2.54.0"]


def test_plugin_only_litellm_uses_newest_lock_compatible(monkeypatch, tmp_path):
    """Plugin-only packages should rise to the newest release that still fits the Hermes lock.

    The old boto3==1.43.115 pin is stale; a newer litellm that accepts the live boto3
    must not stay frozen at 1.106.2.
    """
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_core_lock(
        tmp_path,
        {"boto3": "1.44.23", "openai": "2.54.0", "pydantic": "2.14.4"},
    )
    body = '[project]\ndependencies = [\n    "litellm==1.106.2",\n]\n'
    _point_requirements(monkeypatch, tmp_path, body)
    _distribution(monkeypatch, set())

    def fake_metadata(name: str):
        assert name == "litellm"
        return [
            {
                "version": "1.200.0",
                "requires_dist": ["boto3>=9", "openai>=2.20.0", "pydantic>=2.11.0"],
            },
            {
                "version": "1.116.0",
                "requires_dist": [
                    "boto3<2.0,>=1.43.117",
                    "openai<4.0.0,>=2.20.0",
                    "pydantic<3.0.0,>=2.12.0",
                ],
            },
            {
                "version": "1.106.2",
                "requires_dist": ["boto3>=1.43.1,<2.0"],
            },
        ]

    monkeypatch.setattr(
        MyMemory, "_plugin_only_release_metadata", fake_metadata, raising=False
    )

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run when rewritten pins are already installed")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)
    MyMemory.ensure_runtime_deps(background=False)
    assert _read_dep_specs(MyMemory._REQUIREMENTS_FILE) == ["litellm==1.116.0"]


def test_ensure_runtime_deps_reinstalls_on_version_mismatch(monkeypatch, tmp_path):
    """A present package at the wrong version is still a miss, or PM keeps the stale wheel."""
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _write_core_lock(tmp_path, {"openai": "2.54.0"})
    _point_requirements(
        monkeypatch, tmp_path, '[project]\ndependencies = [\n    "openai==2.40.0",\n]\n'
    )
    _pip_present(monkeypatch)

    class _Dist:
        version = "2.40.0"

    calls: list[list[str]] = []
    installed = {"version": "2.40.0"}

    def distribution_after(name):
        if name == "openai":
            dist = _Dist()
            dist.version = installed["version"]
            return dist
        raise MyMemory.importlib.metadata.PackageNotFoundError(name)

    monkeypatch.setattr(MyMemory.importlib.metadata, "distribution", distribution_after)

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        installed["version"] = "2.54.0"
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", lambda *_a, **_k: object())
    monkeypatch.setattr(
        MyMemory.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None
    )
    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", lambda text: {"outcome": "sent"})
    MyMemory.ensure_runtime_deps(background=False)
    assert calls == [[sys.executable, "-m", "pip", "install", "openai==2.54.0"]]


def test_runtime_requirements_are_exact_lock_pins():
    """A fresh clone must already match the Hermes lock, or the first PM union can disable MyMemory."""
    data = tomllib.loads((_HERE / "pyproject.toml").read_text(encoding="utf-8"))
    specs = [spec for spec in data["project"]["dependencies"] if isinstance(spec, str)]
    assert specs == [
        "onnxruntime==1.32.0",
        "tokenizers==0.23.3",
        "numpy==2.5.5",
        "pyyaml==6.0.4",
        "openai==2.54.0",
        "ruamel.yaml==0.18.16",
        "json5==0.18.0",
        "litellm==1.116.0",
    ]
    assert data["project"]["version"] == "1.5.8"


def test_second_background_load_does_not_overlap_harmonize(monkeypatch, tmp_path):
    """Hermes imports MyMemory twice, so two loads must not rewrite pins at once."""
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _distribution(monkeypatch, set())
    started = threading.Event()
    release = threading.Event()
    in_harmonize = 0
    max_in_harmonize = 0
    guard = threading.Lock()

    def slow_harmonize(req_path=None):
        nonlocal in_harmonize, max_in_harmonize
        with guard:
            in_harmonize += 1
            max_in_harmonize = max(max_in_harmonize, in_harmonize)
        started.set()
        assert release.wait(5)
        with guard:
            in_harmonize -= 1
        return []

    monkeypatch.setattr(MyMemory, "harmonize_runtime_requirements", slow_harmonize)

    MyMemory.ensure_runtime_deps(background=True)
    assert started.wait(2)
    MyMemory.ensure_runtime_deps(background=True)
    time.sleep(0.1)
    assert max_in_harmonize == 1
    release.set()
    thread = MyMemory._DEPS_INSTALL_THREAD
    assert thread is not None
    thread.join(5)
    assert not thread.is_alive()


def test_background_load_returns_before_harmonize_network(monkeypatch, tmp_path):
    """GitHub and PyPI pin lookups must not spend Hermes's 10s plugin-load cap.

    install.sh still harmonizes in the foreground. Gateway load has to return
    while that walk is still running, the same way pip already stays off import.
    """
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _distribution(monkeypatch, set())
    started = threading.Event()
    release = threading.Event()

    def slow_harmonize(req_path=None):
        started.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr(MyMemory, "harmonize_runtime_requirements", slow_harmonize)

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run when runtime imports succeed")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)

    began = time.perf_counter()
    MyMemory.ensure_runtime_deps(background=True)
    elapsed = time.perf_counter() - began
    assert elapsed < 0.5
    assert started.wait(2)
    release.set()
    thread = MyMemory._DEPS_INSTALL_THREAD
    assert thread is not None
    assert thread.name == "mymemory-runtime-deps"
    assert thread.daemon is True
    thread.join(5)
    assert not thread.is_alive()


def test_background_install_returns_before_pip_finishes(monkeypatch, tmp_path):
    """Load must return while pip is still running so the 10s plugin cap is not spent."""
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    installed = {"ok": False}
    _distribution(monkeypatch, set(_applicable_names()), installed)
    started = threading.Event()
    release = threading.Event()
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        started.set()
        assert release.wait(5)
        installed["ok"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    spawned: list[list[str]] = []

    def fake_popen(cmd, **_kwargs):
        spawned.append(list(cmd))
        return object()

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(
        MyMemory.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None
    )
    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", lambda _text: {"outcome": "sent"})

    began = time.perf_counter()
    MyMemory.ensure_runtime_deps(background=True)
    elapsed = time.perf_counter() - began
    assert elapsed < 0.5
    assert started.wait(2)
    release.set()
    thread = MyMemory._DEPS_INSTALL_THREAD
    assert thread is not None
    assert thread.name == "mymemory-runtime-deps"
    assert thread.daemon is True
    thread.join(5)
    assert not thread.is_alive()
    assert calls == [[sys.executable, "-m", "pip", "install", *_applicable_specs()]]
    assert spawned == [["/usr/bin/hermes", "gateway", "restart"]]


def test_plugin_import_does_not_import_litellm():
    """Plugin load must not pay litellm's import cost inside the 10s cap."""
    sys.modules.pop("litellm", None)
    import importlib

    importlib.import_module("MyMemory.worker_llm")
    assert "litellm" not in sys.modules


def test_json5_present_is_not_reinstalled(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _distribution(monkeypatch, set())

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run when json5 is already installed")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)
    MyMemory.ensure_runtime_deps(background=False)


def test_missing_imports_restart_gateway_after_install(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    installed = {"ok": False}
    _distribution(monkeypatch, set(_applicable_names()), installed)
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        installed["ok"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    spawned: list[tuple[list[str], dict]] = []

    def fake_popen(cmd, **kwargs):
        spawned.append((list(cmd), kwargs))
        return object()

    sent: list[str] = []

    def fake_send(text):
        sent.append(text)
        return {"outcome": "sent"}

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(MyMemory.shutil, "which", lambda name: "/usr/bin/hermes" if name == "hermes" else None)
    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", fake_send)

    MyMemory.ensure_runtime_deps(background=False)

    assert calls == [[sys.executable, "-m", "pip", "install", *_applicable_specs()]]
    assert len(spawned) == 1
    cmd, kwargs = spawned[0]
    assert cmd == ["/usr/bin/hermes", "gateway", "restart"]
    assert kwargs.get("start_new_session") is True
    names = ", ".join(_applicable_names())
    assert sent == [
        f"MyMemory was missing: {names}. Installed them and restarting the gateway so memory prefetch can register."
    ]
    notice = json.loads(_notice_path(tmp_path).read_text(encoding="utf-8"))
    assert notice["missing"] == _applicable_names()
    assert notice["sent"] is True
    assert isinstance(notice["restart_requested_at"], float)


def test_failed_install_does_not_restart(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    _distribution(monkeypatch, set(_applicable_names()))

    def fake_run(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="no wheel")

    def fail_popen(*_args, **_kwargs):
        raise AssertionError("gateway restart must not run when pip fails")

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fail_popen)
    MyMemory.ensure_runtime_deps(background=False)
    assert not _notice_path(tmp_path).exists()


def test_recent_restart_notice_does_not_install_again(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    notice = _notice_path(tmp_path)
    notice.parent.mkdir(parents=True)
    notice.write_text(
        json.dumps(
            {
                "missing": ["onnxruntime"],
                "sent": False,
                "restart_requested_at": time.time(),
            }
        ),
        encoding="utf-8",
    )
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    _distribution(monkeypatch, {"onnxruntime"})

    def fail_run(*_args, **_kwargs):
        raise AssertionError("pip must not run again inside the restart guard")

    def fail_popen(*_args, **_kwargs):
        raise AssertionError("gateway restart must not loop")

    monkeypatch.setattr(MyMemory.subprocess, "run", fail_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fail_popen)
    MyMemory.ensure_runtime_deps(background=False)


def test_systemd_restart_uses_transient_unit(monkeypatch, tmp_path):
    _allow_install(monkeypatch)
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _point_requirements(monkeypatch, tmp_path)
    _pip_present(monkeypatch)
    installed = {"ok": False}
    _distribution(monkeypatch, set(_applicable_names()), installed)

    def fake_run(cmd, **_kwargs):
        installed["ok"] = True
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    spawned: list[list[str]] = []

    def fake_popen(cmd, **_kwargs):
        spawned.append(list(cmd))
        return object()

    def which(name):
        return {
            "systemctl": "/bin/systemctl",
            "systemd-run": "/bin/systemd-run",
            "hermes": "/usr/bin/hermes",
        }.get(name)

    monkeypatch.setattr(MyMemory.subprocess, "run", fake_run)
    monkeypatch.setattr(MyMemory.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(MyMemory.shutil, "which", which)
    monkeypatch.setattr(MyMemory.os.path, "isdir", lambda path: path == "/run/systemd/system")
    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", lambda _text: {"outcome": "skipped"})

    MyMemory.ensure_runtime_deps(background=False)

    assert spawned == [[
        "systemd-run",
        "--collect",
        "--unit",
        f"mymemory-runtime-deps-restart-{os.getpid()}",
        "systemctl",
        "restart",
        "hermes-gateway",
    ]]
    notice = json.loads(_notice_path(tmp_path).read_text(encoding="utf-8"))
    assert notice["sent"] is False


class _Ctx:
    def __init__(self) -> None:
        self.provider = None

    def register_memory_provider(self, provider) -> None:
        self.provider = provider


class _InlineThread:
    def __init__(self, target=None, name=None, daemon=None) -> None:
        self._target = target

    def start(self) -> None:
        if self._target is not None:
            self._target()


def test_register_sends_unsent_notice_once(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    notice = _notice_path(tmp_path)
    notice.parent.mkdir(parents=True)
    notice.write_text(
        json.dumps({"missing": ["onnxruntime", "tokenizers"], "sent": False}),
        encoding="utf-8",
    )
    sent: list[str] = []

    def fake_send(text):
        sent.append(text)
        return {"outcome": "sent"}

    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", fake_send)
    monkeypatch.setattr(MyMemory.threading, "Thread", _InlineThread)

    MyMemory.register(_Ctx())

    assert sent == [
        "MyMemory installed the missing modules (onnxruntime, tokenizers) and restarted. Memory prefetch is registered."
    ]
    assert not notice.exists()


def test_register_stops_notice_after_send_error(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    notice = _notice_path(tmp_path)
    notice.parent.mkdir(parents=True)
    notice.write_text(
        json.dumps({"missing": ["onnxruntime"], "sent": False}),
        encoding="utf-8",
    )
    calls: list[str] = []

    def fake_send(text):
        calls.append(text)
        return {"outcome": "error", "error": "prepare failed"}

    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", fake_send)
    monkeypatch.setattr(MyMemory.threading, "Thread", _InlineThread)

    MyMemory.register(_Ctx())

    assert calls == [
        "MyMemory installed the missing modules (onnxruntime) and restarted. Memory prefetch is registered."
    ]
    assert notice.is_file()


def test_register_drops_notice_already_sent(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    notice = _notice_path(tmp_path)
    notice.parent.mkdir(parents=True)
    notice.write_text(
        json.dumps({"missing": ["onnxruntime"], "sent": True}),
        encoding="utf-8",
    )

    def fail_send(_text):
        raise AssertionError("already-sent notice must not send again")

    clock = __import__("MyMemory.weekly.weekly_clock", fromlist=["send_weekly_brief_weixin"])
    monkeypatch.setattr(clock, "send_weekly_brief_weixin", fail_send)
    monkeypatch.setattr(MyMemory.threading, "Thread", _InlineThread)

    MyMemory.register(_Ctx())
    assert not notice.exists()
