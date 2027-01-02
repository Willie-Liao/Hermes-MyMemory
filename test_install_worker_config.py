"""Installer pins MyMemory workers from chat config without hanging or leaking keys."""

from __future__ import annotations

import os
import stat
import subprocess
import textwrap
from pathlib import Path

import yaml

INSTALL_SH = Path(__file__).resolve().parent / "scripts" / "install.sh"


def _stub_hermes(bin_dir: Path) -> Path:
    path = bin_dir / "hermes"
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _run_install(home: Path, hermes: Path, extra: list[str]) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    env["HERMES_BIN"] = str(hermes)
    env["MYMEMORY_SKIP_GTE"] = "1"
    env["PATH"] = f"{hermes.parent}:{env.get('PATH', '')}"
    return subprocess.run(
        ["bash", str(INSTALL_SH), "--skip-tests", *extra],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        input="",
    )


def test_install_sh_bash_n() -> None:
    subprocess.run(["bash", "-n", str(INSTALL_SH)], check=True)


def test_install_drops_cursor_tree_and_dated_test_files(tmp_path: Path):
    """A gateway copy must not keep dated harnesses, pytest caches, or old test bytecode.

    rsync will not delete those, and a named list of retired files goes stale.
    The suite .py files stay so a later run-tests.sh can still collect them.
    The guidance probe stays because it is still in the pack.
    """
    home = tmp_path / "hermes"
    plugin = home / "plugins" / "MyMemory"
    dated = plugin / "weekly" / "test_w38_sunday_evening_patch.py"
    dated_pyc = plugin / "weekly" / "__pycache__" / "test_w38_sunday_evening_patch.cpython-313.pyc"
    retired_loop = plugin / "recall" / "test_recall_n_same_day_full_credit.py"
    calendar_test = plugin / "digest" / "test_2026-07-11_once.py"
    underscore_test = plugin / "digest" / "test_phase2_2026_08_15_once.py"
    underscore_pyc = underscore_test.with_suffix(".pyc")
    stray_probe = plugin / "digest" / "probe_recall_mimo.py"
    retired_module = plugin / "digest" / "span_weekly.py"
    release_note = plugin / "RELEASE_NOTES_1.2.6.md"
    calendar = plugin / ".cursor" / "skills" / "real-llm-test" / "assets" / "daily" / "2026-07-11.md"
    leftover_modules = (
        plugin / "weekly" / "ui" / "node_modules" / "node-domexception" / ".history"
        / "test_20210527205957.js"
    )
    leftover_dist = plugin / "weekly" / "ui" / "dist" / "index.html"
    dated.parent.mkdir(parents=True)
    dated.write_text("raise SystemExit('stale week harness')\n", encoding="utf-8")
    dated_pyc.parent.mkdir(parents=True)
    dated_pyc.write_bytes(b"stale")
    living_pyc = plugin / "weekly" / "__pycache__" / "test_weekly_tidy.cpython-313-pytest-9.0.3.pyc"
    living_pyc.write_bytes(b"old-tag")
    pytest_cache = plugin / "weekly" / ".pytest_cache" / "v" / "cache"
    pytest_cache.mkdir(parents=True)
    (pytest_cache / "nodeids").write_text("weekly/test_weekly_tidy.py\n", encoding="utf-8")
    test_home = plugin / ".test-hermes-home" / "memories"
    test_home.mkdir(parents=True)
    (test_home / "staging.md").write_text("stale test home\n", encoding="utf-8")
    retired_loop.parent.mkdir(parents=True, exist_ok=True)
    retired_loop.write_text("raise SystemExit('retired same-day full credit')\n", encoding="utf-8")
    calendar_test.parent.mkdir(parents=True, exist_ok=True)
    calendar_test.write_text("raise SystemExit('stale calendar harness')\n", encoding="utf-8")
    underscore_test.write_text("raise SystemExit('stale underscore-date harness')\n", encoding="utf-8")
    underscore_pyc.write_bytes(b"stale")
    stray_probe.write_text("raise SystemExit('stale probe')\n", encoding="utf-8")
    retired_module.write_text("raise SystemExit('retired module')\n", encoding="utf-8")
    release_note.write_text("# old note\n", encoding="utf-8")
    calendar.parent.mkdir(parents=True)
    calendar.write_text("# stale dated fixture\n", encoding="utf-8")
    leftover_modules.parent.mkdir(parents=True)
    leftover_modules.write_text("throw new Error('stale dated harness')\n", encoding="utf-8")
    leftover_dist.parent.mkdir(parents=True)
    leftover_dist.write_text("<html>stale ui dist</html>\n", encoding="utf-8")
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")

    proc = _run_install(home, hermes, ["--skip-config"])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert not dated.exists()
    assert not dated_pyc.exists()
    assert not living_pyc.exists()
    assert not pytest_cache.exists()
    assert not test_home.exists()
    assert not retired_loop.exists()
    assert not calendar_test.exists()
    assert not underscore_test.exists()
    assert not underscore_pyc.exists()
    assert not stray_probe.exists()
    assert not retired_module.exists()
    assert not release_note.exists()
    assert not calendar.exists()
    assert not leftover_modules.exists()
    assert not (plugin / "weekly" / "ui" / "node_modules").exists()
    assert not leftover_dist.exists()
    assert not (plugin / "weekly" / "ui" / "dist").exists()
    skill = home / "skills" / "memory-health-once" / "SKILL.md"
    assert skill.is_file()
    assert "name: memory-health-once" in skill.read_text(encoding="utf-8")
    assert not (plugin / ".cursor").exists()
    assert (plugin / "weekly" / "test_weekly_tidy.py").is_file()
    assert (plugin / "weekly" / "test_sunday_evening_slice.py").is_file()
    gate = plugin / "recall" / "probe_guidance_gate.py"
    assert gate.is_file()
    assert "def _encode_unique" in gate.read_text(encoding="utf-8")


def test_install_writes_lock_pins(tmp_path: Path):
    """Install must rewrite the gateway pyproject to the Hermes lock before PM reads it.

    MYMEMORY_SKIP_GTE skips wheel install in this suite, but the pin rewrite still
    has to land or the next hermes update can disable MyMemory.
    """
    home = tmp_path / "hermes"
    lock = home / "hermes-agent" / "uv.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[[package]]",
                'name = "openai"',
                'version = "2.54.0"',
                "",
                "[[package]]",
                'name = "tokenizers"',
                'version = "0.23.3"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")
    proc = _run_install(home, hermes, ["--skip-config"])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    specs = (home / "plugins" / "MyMemory" / "pyproject.toml").read_text(encoding="utf-8")
    assert "openai==2.54.0" in specs
    assert "tokenizers==0.23.3" in specs
    assert '"openai"' not in specs
    assert '"tokenizers"' not in specs


def test_worker_from_chat_pins_lanes_and_keeps_chat_model(tmp_path: Path):
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        textwrap.dedent(
            """\
            model:
              default: MiniMax-M3
              provider: minimax-cn
              base_url: https://api.minimax.chat/v1
            plugins:
              enabled: []
              entries:
                MyMemory:
                  weekly:
                    weekly_brief_weixin: keep-me@im.wechat
                  retention:
                    allow_tool_override: false
            """
        ),
        encoding="utf-8",
    )
    (home / ".env").write_text("MINIMAX_CN_API_KEY=secret-not-for-stdout\n", encoding="utf-8")
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")

    proc = _run_install(home, hermes, ["--worker-from-chat"])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "secret-not-for-stdout" not in combined
    assert "--worker-from-chat" in combined or "pinning workers" in combined or "Current chat" in combined

    data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert data["model"]["default"] == "MiniMax-M3"
    assert data["model"]["provider"] == "minimax-cn"
    digest = data["plugins"]["entries"]["MyMemory"]["digest"]
    assert digest["model"] == "MiniMax-M3"
    assert digest["provider"] == "minimax-cn"
    assert digest["worker_llm"]["phase1"]["model"] == "MiniMax-M3"
    weekly = data["plugins"]["entries"]["MyMemory"]["weekly"]
    assert weekly["weekly_brief_weixin"] == "keep-me@im.wechat"
    recall = data["plugins"]["entries"]["MyMemory"]["recall"]
    assert recall["provider"] == "inferway"
    assert recall["model"] == "deepseek/deepseek-v4.1-flash-1017-zdr"
    assert recall["base_url"] == "https://api.inferway.ai/v1"
    assert recall["worker_llm"]["checkpoint"]["model"] == "deepseek/deepseek-v4.1-flash-1017-zdr"
    assert recall["worker_llm"]["checkpoint"]["base_url"] == "https://api.inferway.ai/v1"
    assert (home / "config.yaml.bak-mymemory-install").is_file()


def test_install_keeps_an_existing_recall_model(tmp_path: Path):
    """A declared recall lane must survive --worker-from-chat so MiniMax cannot steal it."""
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        textwrap.dedent(
            """\
            model:
              default: MiniMax-M3
              provider: minimax-cn
              base_url: https://api.minimax.chat/v1
            plugins:
              entries:
                MyMemory:
                  recall:
                    provider: inferway
                    model: deepseek/deepseek-v4.1-flash-1214-zdr
                    worker_llm:
                      checkpoint:
                        provider: inferway
                        model: deepseek/deepseek-v4.1-flash-1214-zdr
            """
        ),
        encoding="utf-8",
    )
    (home / ".env").write_text("MINIMAX_CN_API_KEY=secret-not-for-stdout\n", encoding="utf-8")
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")
    proc = _run_install(home, hermes, ["--worker-from-chat"])
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    recall = data["plugins"]["entries"]["MyMemory"]["recall"]
    assert recall["model"] == "deepseek/deepseek-v4.1-flash-1214-zdr"
    assert data["plugins"]["entries"]["MyMemory"]["digest"]["model"] == "MiniMax-M3"


def test_custom_worker_env_upserts_key_only(tmp_path: Path):
    """Non-TTY custom pin (MYMEMORY_WORKER_*) writes the provider key into .env only."""
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        textwrap.dedent(
            """\
            model:
              default: kimi-k2.6
              provider: kimi-coding
              base_url: https://api.kimi.com/coding/v1
            plugins:
              entries:
                MyMemory:
                  weekly:
                    weekly_brief_weixin: keep-me@im.wechat
            """
        ),
        encoding="utf-8",
    )
    (home / ".env").write_text("OTHER=1\nKIMI_API_KEY=chat-key\n", encoding="utf-8")
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")
    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    env["HERMES_BIN"] = str(hermes)
    env["MYMEMORY_SKIP_GTE"] = "1"
    env["MYMEMORY_WORKER_PROVIDER"] = "minimax-cn"
    env["MYMEMORY_WORKER_MODEL"] = "MiniMax-M2.5"
    env["MYMEMORY_WORKER_BASE_URL"] = "https://api.minimax.chat/v1"
    env["MYMEMORY_WORKER_API_KEY"] = "mm-install-secret"
    proc = subprocess.run(
        ["bash", str(INSTALL_SH), "--skip-tests"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        input="",
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    assert "mm-install-secret" not in combined
    text = (home / ".env").read_text(encoding="utf-8")
    assert "MINIMAX_CN_API_KEY=mm-install-secret" in text
    assert "OTHER=1" in text
    data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert data["model"]["default"] == "kimi-k2.6"
    assert data["plugins"]["entries"]["MyMemory"]["digest"]["model"] == "MiniMax-M2.5"
    assert data["plugins"]["entries"]["MyMemory"]["weekly"]["weekly_brief_weixin"] == "keep-me@im.wechat"


def test_minimax_worker_without_base_url_uses_public_default(tmp_path: Path):
    """A non-TTY MiniMax pin without a base URL must use the public default.

    The documented cloud command sets provider and model only. A fresh Hermes
    chat provider is not minimax-cn, and aborting there blocks install.sh.
    A MINIMAX_CN_BASE_URL left in the process by another test would hide that
    public default, so this case clears it.
    """
    home = tmp_path / "hermes"
    home.mkdir()
    (home / "config.yaml").write_text(
        textwrap.dedent(
            """\
            model:
              default: anthropic/claude-opus-4.6
              provider: auto
              base_url: https://openrouter.ai/api/v1
            """
        ),
        encoding="utf-8",
    )
    (tmp_path / "bin").mkdir(exist_ok=True)
    hermes = _stub_hermes(tmp_path / "bin")
    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    env["HERMES_BIN"] = str(hermes)
    env["MYMEMORY_SKIP_GTE"] = "1"
    env["MYMEMORY_WORKER_PROVIDER"] = "minimax-cn"
    env["MYMEMORY_WORKER_MODEL"] = "MiniMax-M2.5"
    env.pop("MYMEMORY_WORKER_BASE_URL", None)
    env.pop("MINIMAX_CN_BASE_URL", None)
    proc = subprocess.run(
        ["bash", str(INSTALL_SH), "--skip-tests"],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        input="",
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, combined
    data = yaml.safe_load((home / "config.yaml").read_text(encoding="utf-8"))
    assert data["model"]["default"] == "anthropic/claude-opus-4.6"
    digest = data["plugins"]["entries"]["MyMemory"]["digest"]
    assert digest["provider"] == "minimax-cn"
    assert digest["model"] == "MiniMax-M2.5"
    assert digest["base_url"] == "https://api.minimax.chat/v1"
