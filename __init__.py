"""MyMemory: slash on PluginManager, recall still only via memory.provider.

kind must be standalone (and listed in plugins.enabled) so gateway
discover_plugins() actually imports this module. exclusive skip is why
/digest never showed after restart — slash lookup runs before any agent
initialize.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import shutil
import tomllib
import subprocess
import sys
import threading
import time
from pathlib import Path

logger = logging.getLogger("mymemory.runtime")

# The file is the list. distribution() reads metadata only: importing
# tokenizers here would load the GTE stack into the gateway before register().
_REQUIREMENTS_FILE = Path(__file__).resolve().parent / "pyproject.toml"
_LOAD_STARTED = time.perf_counter()
# Tests join this so a background install can be asserted without blocking load.
_DEPS_INSTALL_THREAD: threading.Thread | None = None
# Hermes imports this pack twice under two module names. One align/install at a time.
_DEPS_ALIGN_LOCK = threading.Lock()
_DEPS_START_LOCK = threading.Lock()
_LOCK_NAME_ALIASES = {
    "pyyaml": "pyyaml",
    "yaml": "pyyaml",
    "ruamel.yaml": "ruamel-yaml",
    "ruamel-yaml": "ruamel-yaml",
}


def _canonical_dist_name(name: str) -> str:
    """Compare PyPI and lock names that differ only by case, underscore, or a known alias."""
    key = name.strip().lower().replace("_", "-")
    return _LOCK_NAME_ALIASES.get(key, key)


def _parse_uv_lock_versions(text: str) -> dict[str, str]:
    """Read exact pins from a uv.lock so plugin requirements can follow Hermes, not PyPI latest."""
    versions: dict[str, str] = {}
    current: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("name = "):
            current = line.split("=", 1)[1].strip().strip("\"'")
        elif line.startswith("version = ") and current:
            versions[_canonical_dist_name(current)] = line.split("=", 1)[1].strip().strip(
                "\"'"
            )
            current = None
    return versions


def _parse_resolved_lock(payload: object) -> dict[str, str]:
    """Accept facts.json resolved_lock shapes without treating tools facts as a Python lock."""
    if not isinstance(payload, dict):
        return {}
    resolved = payload.get("resolved_lock", payload)
    versions: dict[str, str] = {}
    if isinstance(resolved, dict):
        packages = resolved.get("packages", resolved)
        if isinstance(packages, dict):
            for name, value in packages.items():
                if isinstance(value, str) and value:
                    versions[_canonical_dist_name(str(name))] = value
                elif isinstance(value, dict) and value.get("version"):
                    versions[_canonical_dist_name(str(name))] = str(value["version"])
        elif isinstance(packages, list):
            for item in packages:
                if isinstance(item, dict) and item.get("name") and item.get("version"):
                    versions[_canonical_dist_name(str(item["name"]))] = str(item["version"])
    return versions


def _hermes_home() -> Path:
    return Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))


def _core_lock_candidates(home: Path) -> list[Path]:
    """Prefer the core Hermes lock so a workspace union that already froze plugin pins is not reused."""
    candidates: list[Path] = []
    env_lock = os.environ.get("HERMES_LOCK_FILE")
    if env_lock:
        candidates.append(Path(env_lock))
    agent_root = os.environ.get("HERMES_AGENT_ROOT")
    if agent_root:
        candidates.append(Path(agent_root) / "uv.lock")
    candidates.extend(
        [
            home / "hermes-agent" / "uv.lock",
            Path("/Applications/Hermes Agent.app/Contents/Resources/agent-payload/hermes-agent/uv.lock"),
            Path("/usr/local/lib/hermes-agent/uv.lock"),
        ]
    )
    return candidates


def _read_lock_file(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if path.suffix == ".json" or path.name == "facts.json":
        try:
            return _parse_resolved_lock(json.loads(text))
        except json.JSONDecodeError:
            return {}
    return _parse_uv_lock_versions(text)


def _current_hermes_version(home: Path) -> str:
    """Need the running app version so a pending update can rewrite pins before PM rebuilds."""
    stamps = [
        Path(
            "/Applications/Hermes Agent.app/Contents/Resources/agent-payload/hermes-agent/install-stamp.json"
        ),
        Path(
            "/Applications/Hermes Agent.app/Contents/Resources/agent-payload/install-stamp.json"
        ),
        home / "hermes-agent" / "install-stamp.json",
    ]
    for stamp in stamps:
        try:
            data = json.loads(stamp.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        version = data.get("displayVersion") or data.get("baseVersion") or data.get("tag")
        if isinstance(version, str) and version.strip():
            return version.strip().lstrip("v")
    return ""


def _version_key(version: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in version.lstrip("v").split("."):
        digits = ""
        for char in chunk:
            if char.isdigit():
                digits += char
            else:
                break
        parts.append(int(digits or 0))
    return tuple(parts)


def _fetch_url(url: str, timeout: float = 3.0) -> str:
    """Keep lock and PyPI lookups off the long path; a failed fetch must not block plugin load."""
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "MyMemory-harmonize"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8")


def _incoming_release_lock(home: Path) -> dict[str, str]:
    """If a newer Hermes release exists, pin to that lock before PM rebuilds the union."""
    current = _current_hermes_version(home)
    if not current:
        return {}
    try:
        latest_payload = json.loads(
            _fetch_url("https://api.github.com/repos/NousResearch/hermes-agent/releases/latest")
        )
    except Exception as exc:
        logger.info("MyMemory could not check the incoming Hermes lock: %s", exc)
        return {}
    tag = str(latest_payload.get("tag_name") or "").strip()
    if not tag or _version_key(tag) <= _version_key(current):
        return {}
    cache = home / "logs" / "mymemory-incoming-uv.lock"
    try:
        text = _fetch_url(f"https://raw.githubusercontent.com/NousResearch/hermes-agent/{tag}/uv.lock")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(text, encoding="utf-8")
        return _parse_uv_lock_versions(text)
    except Exception as exc:
        logger.info("MyMemory could not fetch incoming Hermes lock %s: %s", tag, exc)
        if cache.is_file():
            return _read_lock_file(cache)
        return {}


def hermes_lock_versions(home: Path | None = None) -> dict[str, str]:
    """Resolve the lock MyMemory must follow: incoming release, facts.json, then core uv.lock."""
    home = home or _hermes_home()
    home_lock = home / "hermes-agent" / "uv.lock"
    # Unit tests point HERMES_HOME at a temp dir. Do not leak the developer
    # machine's app lock into those fixtures unless the test wrote a lock.
    if "pytest" in sys.modules and not home_lock.is_file() and not os.environ.get(
        "HERMES_LOCK_FILE"
    ):
        return {}
    incoming = {} if "pytest" in sys.modules else _incoming_release_lock(home)
    if incoming:
        return incoming
    for facts in (home / "facts.json", home / "tools" / "facts.json"):
        versions = _read_lock_file(facts) if facts.is_file() else {}
        if versions.get("openai") or versions.get("tokenizers"):
            return versions
    for candidate in _core_lock_candidates(home):
        if candidate.is_file():
            versions = _read_lock_file(candidate)
            if versions:
                return versions
    return {}


def _plugin_only_release_metadata(name: str) -> list[dict[str, object]]:
    """List plugin-only releases newest first so harmonize can pick the newest lock-compatible pin."""
    payload = json.loads(_fetch_url(f"https://pypi.org/pypi/{name}/json", timeout=8.0))
    releases = payload.get("releases") if isinstance(payload, dict) else None
    info = payload.get("info") if isinstance(payload, dict) else None
    rows: list[dict[str, object]] = []
    if isinstance(releases, dict):
        for version, files in releases.items():
            yanked = False
            requires: list[str] = []
            if isinstance(files, list) and files:
                yanked = any(isinstance(item, dict) and item.get("yanked") for item in files)
            if yanked:
                continue
            rows.append({"version": str(version), "requires_dist": requires})
    latest = ""
    latest_requires: list[str] = []
    if isinstance(info, dict):
        latest = str(info.get("version") or "")
        raw_requires = info.get("requires_dist") or []
        if isinstance(raw_requires, list):
            latest_requires = [str(item) for item in raw_requires]
    rows.sort(key=lambda row: _version_key(str(row["version"])), reverse=True)
    if latest:
        for row in rows:
            if row["version"] == latest:
                row["requires_dist"] = latest_requires
                break
        else:
            rows.insert(0, {"version": latest, "requires_dist": latest_requires})
    # Per-version requires_dist needs the version JSON; fill newest first until one fits.
    filled: list[dict[str, object]] = []
    for row in rows[:25]:
        version = str(row["version"])
        requires = row.get("requires_dist") or []
        if not requires:
            try:
                detail = json.loads(
                    _fetch_url(f"https://pypi.org/pypi/{name}/{version}/json", timeout=8.0)
                )
                raw = (detail.get("info") or {}).get("requires_dist") or []
                requires = [str(item) for item in raw] if isinstance(raw, list) else []
            except Exception:
                requires = []
        filled.append({"version": version, "requires_dist": requires})
    return filled


def _requirement_name_and_spec(raw: str) -> tuple[str, str]:
    spec, _, _marker = raw.partition(";")
    spec = spec.strip()
    name = spec
    for index, char in enumerate(spec):
        if char in "=<>!~[":
            name = spec[:index].strip()
            break
    return name, spec


def _specifier_allows(version: str, specifier: str) -> bool:
    """Check a lock pin against one requires_dist clause without importing packaging."""
    spec = specifier.strip()
    if not spec:
        return True
    for op in ("<=", ">=", "==", "!=", "<", ">"):
        if spec.startswith(op):
            wanted = spec[len(op) :].strip()
            left = _version_key(version)
            right = _version_key(wanted)
            if op == "==":
                return version == wanted or left == right
            if op == "!=":
                return version != wanted and left != right
            if op == ">=":
                return left >= right
            if op == "<=":
                return left <= right
            if op == ">":
                return left > right
            if op == "<":
                return left < right
    return True


def _requires_fit_lock(requires: object, lock: dict[str, str]) -> bool:
    if not isinstance(requires, list):
        return True
    for raw in requires:
        text = str(raw)
        if "extra ==" in text:
            continue
        requirement, _, marker = text.partition(";")
        if marker and "python_version" in marker:
            continue
        name, spec = _requirement_name_and_spec(requirement)
        locked = lock.get(_canonical_dist_name(name))
        if not locked:
            continue
        clauses = [part.strip() for part in spec[len(name) :].split(",") if part.strip()]
        if clauses and not all(_specifier_allows(locked, clause) for clause in clauses):
            return False
    return True


def _newest_plugin_only_pin(name: str, lock: dict[str, str]) -> str | None:
    try:
        releases = _plugin_only_release_metadata(name)
    except Exception as exc:
        logger.info("MyMemory could not resolve plugin-only %s: %s", name, exc)
        return None
    for row in releases:
        version = str(row.get("version") or "")
        if version and _requires_fit_lock(row.get("requires_dist"), lock):
            return version
    return None


def _harmonized_spec(raw: str, lock: dict[str, str]) -> str:
    spec, sep, marker = raw.partition(";")
    name, _parsed = _requirement_name_and_spec(spec)
    if not name:
        return raw
    locked = lock.get(_canonical_dist_name(name))
    if locked:
        pinned = f"{name}=={locked}"
    else:
        newest = _newest_plugin_only_pin(name, lock)
        pinned = f"{name}=={newest}" if newest else spec.strip()
    if sep:
        return f"{pinned};{marker}"
    return pinned


def _replace_dependency_specs(text: str, new_specs: list[str]) -> str:
    """Rewrite only project.dependencies values so comments and the rest of pyproject stay put."""
    data = tomllib.loads(text)
    old_specs = data.get("project", {}).get("dependencies") if isinstance(data, dict) else None
    if not isinstance(old_specs, list):
        return text
    updated = text
    for old, new in zip(old_specs, new_specs):
        if not isinstance(old, str) or old == new:
            continue
        updated = updated.replace(json.dumps(old), json.dumps(new), 1)
        if old in updated and json.dumps(old) not in text:
            updated = updated.replace(f'"{old}"', f'"{new}"', 1)
            updated = updated.replace(f"'{old}'", f'"{new}"', 1)
    return updated


def harmonize_runtime_requirements(req_path: Path | None = None) -> list[str]:
    """Rewrite plugin pins to the Hermes lock before PM or pip reads them.

    A developer checkout with .git stays untouched on gateway boot. The installed
    copy has no .git, which is the file PM actually unions.
    """
    path = req_path or _REQUIREMENTS_FILE
    if (path.parent / ".git").exists() and os.environ.get("MYMEMORY_HARMONIZE_PACK") != "1":
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return []
        deps = data.get("project", {}).get("dependencies") if isinstance(data, dict) else None
        return [str(item) for item in deps] if isinstance(deps, list) else []
    lock = hermes_lock_versions()
    if not lock:
        return []
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    deps = data.get("project", {}).get("dependencies") if isinstance(data, dict) else None
    if not isinstance(deps, list):
        return []
    new_specs = [_harmonized_spec(item, lock) if isinstance(item, str) else str(item) for item in deps]
    rewritten = _replace_dependency_specs(text, new_specs)
    if rewritten != text:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(rewritten, encoding="utf-8")
        os.replace(tmp, path)
    return new_specs


def _reenable_if_disabled(home: Path) -> None:
    """A failed union can leave MyMemory disabled after the pins are already safe again."""
    config_path = home / "config.yaml"
    if not config_path.is_file():
        return
    try:
        import yaml
    except Exception:
        return
    try:
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return
    if not isinstance(data, dict):
        return
    plugins = data.get("plugins")
    if not isinstance(plugins, dict):
        return
    disabled = plugins.get("disabled")
    enabled = plugins.get("enabled")
    if not (isinstance(disabled, list) and any(str(item) == "MyMemory" for item in disabled)):
        return
    plugins["disabled"] = [item for item in disabled if str(item) != "MyMemory"]
    if not isinstance(enabled, list):
        enabled = []
        plugins["enabled"] = enabled
    if not any(str(item) == "MyMemory" for item in enabled):
        enabled.append("MyMemory")
    try:
        config_path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    except OSError as exc:
        logger.error("MyMemory could not re-enable itself in config.yaml: %s", exc)


def _installed_version(name: str) -> str | None:
    try:
        dist = importlib.metadata.distribution(name)
    except importlib.metadata.PackageNotFoundError:
        return None
    version = getattr(dist, "version", None)
    return str(version) if version else ""


def ensure_runtime_deps(*, background: bool = True) -> None:
    """A missing wheel must not spend Hermes's 10s plugin-load deadline.

    The list is pyproject.toml project.dependencies, the same file install.sh
    and the cloud push install, so a second requirements file cannot drift.
    GitHub lock checks, PyPI plugin-only walks, the metadata check, pip
    install, and gateway restart run on a daemon thread so register() still
    happens this process. install.sh still calls harmonize in the foreground.
    Tests pass background=False. Skip under pytest so collection does not
    download wheels.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get(
        "MYMEMORY_SKIP_RUNTIME_DEPS"
    ) == "1":
        return
    req = _REQUIREMENTS_FILE
    if not req.is_file():
        logger.error("MyMemory pyproject.toml missing at %s", req)
        return

    def _align_and_install() -> None:
        """Rewrite pins and install missing wheels off the plugin-load thread."""
        with _DEPS_ALIGN_LOCK:
            try:
                harmonize_runtime_requirements(req)
                _reenable_if_disabled(_hermes_home())
                _check_and_install_runtime_deps(req)
            except Exception:
                if not background:
                    raise
                logger.exception("MyMemory runtime dependency alignment failed")

    if not background:
        _align_and_install()
        return
    global _DEPS_INSTALL_THREAD
    with _DEPS_START_LOCK:
        if _DEPS_INSTALL_THREAD is not None and _DEPS_INSTALL_THREAD.is_alive():
            return
        _DEPS_INSTALL_THREAD = threading.Thread(
            target=_align_and_install,
            name="mymemory-runtime-deps",
            daemon=True,
        )
        _DEPS_INSTALL_THREAD.start()


def _check_and_install_runtime_deps(req: Path) -> None:
    """Compare installed metadata to pyproject pins and install any misses."""
    try:
        text = req.read_text(encoding="utf-8")
    except OSError as exc:
        logger.error("MyMemory pyproject.toml unreadable at %s: %s", req, exc)
        return
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        logger.error("MyMemory pyproject.toml invalid at %s: %s", req, exc)
        return
    deps = data.get("project", {}).get("dependencies") if isinstance(data, dict) else None
    if not isinstance(deps, list):
        logger.error("MyMemory pyproject.toml has no project.dependencies at %s", req)
        return
    started = time.perf_counter()
    wanted: list[tuple[str, str]] = []
    for raw in deps:
        if not isinstance(raw, str):
            continue
        spec, _, marker = raw.partition(";")
        spec = spec.strip()
        marker = marker.strip()
        if not spec:
            continue
        if marker:
            parts = marker.split()
            if (
                len(parts) == 3
                and parts[0] == "sys_platform"
                and parts[1] in {"==", "!="}
            ):
                quoted = parts[2].strip("\"'")
                matches = sys.platform == quoted
                applies = matches if parts[1] == "==" else not matches
                if not applies:
                    continue
            else:
                logger.warning(
                    "MyMemory requirements marker kept (unrecognized): %s",
                    marker,
                )
        name = spec
        for index, ch in enumerate(spec):
            if ch in "=<>!~[":
                name = spec[:index].strip()
                break
        if name:
            wanted.append((name, spec))
    missing_names: list[str] = []
    missing_specs: list[str] = []
    for name, spec in wanted:
        installed = _installed_version(name)
        if installed is None:
            missing_names.append(name)
            missing_specs.append(spec)
            continue
        pinned = ""
        if "==" in spec:
            pinned = spec.split("==", 1)[1].strip()
        if pinned and installed and installed != pinned:
            missing_names.append(name)
            missing_specs.append(spec)
    elapsed_ms = max(0, int((time.perf_counter() - started) * 1000))
    logger.info(
        "%d specs in %dms, missing=%d",
        len(wanted),
        elapsed_ms,
        len(missing_names),
    )
    if not missing_names:
        return
    home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    notice_path = home / "logs" / "mymemory-runtime-deps-notice.json"
    try:
        previous = json.loads(notice_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        previous = None
    if isinstance(previous, dict):
        requested = previous.get("restart_requested_at")
        if isinstance(requested, (int, float)) and not isinstance(requested, bool):
            age = time.time() - float(requested)
            if age < 15 * 60:
                logger.error(
                    "MyMemory still missing %s after a restart requested %.0fs ago; not installing again",
                    ", ".join(missing_names),
                    age,
                )
                return

    def _install_then_restart() -> None:
        """Install off the load thread, then restart so the next process can register.

        A litellm wheel can take longer than Hermes's 10s plugin cap. Running
        here keeps that cost off import.
        """
        logger.info(
            "MyMemory missing: %s. Installing those requirements, then restarting the gateway so the plugin can register.",
            ", ".join(missing_names),
        )
        if importlib.util.find_spec("pip") is not None:
            cmd = [sys.executable, "-m", "pip", "install", *missing_specs]
        else:
            uv = shutil.which("uv")
            if uv is None:
                home_uv = Path.home() / ".local" / "bin" / "uv"
                if home_uv.is_file():
                    uv = str(home_uv)
            if not uv:
                logger.error(
                    "MyMemory requirements not installed: %s has no pip and uv is missing",
                    sys.executable,
                )
                return
            cmd = [
                uv,
                "pip",
                "install",
                "--python",
                sys.executable,
                *missing_specs,
            ]
        try:
            completed = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=1800,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            logger.error("MyMemory requirements install failed: %s", exc)
            return
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "").strip()[-600:]
            logger.error("MyMemory requirements install failed: %s", tail)
            return
        importlib.invalidate_caches()
        still: list[str] = []
        for name in missing_names:
            try:
                importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError:
                still.append(name)
        if still:
            logger.error(
                "MyMemory requirements install finished but still missing %s",
                ", ".join(still),
            )
            return
        missing = missing_names
        notice = {
            "missing": missing,
            "sent": False,
            "restart_requested_at": time.time(),
        }
        try:
            notice_path.parent.mkdir(parents=True, exist_ok=True)
            notice_path.write_text(json.dumps(notice), encoding="utf-8")
        except OSError as exc:
            logger.error("MyMemory could not record the runtime-deps notice: %s", exc)
        try:
            from .weekly.weekly_clock import send_weekly_brief_weixin

            result = send_weekly_brief_weixin(
                "MyMemory was missing: "
                + ", ".join(missing)
                + ". Installed them and restarting the gateway so memory prefetch can register."
            )
        except Exception as exc:
            logger.warning("MyMemory could not send the missing-module notice: %s", exc)
            result = None
        if isinstance(result, dict) and result.get("outcome") == "sent":
            notice["sent"] = True
            try:
                notice_path.write_text(json.dumps(notice), encoding="utf-8")
            except OSError as exc:
                logger.error("MyMemory could not record the sent runtime-deps notice: %s", exc)
        if (
            os.path.isdir("/run/systemd/system")
            and shutil.which("systemctl")
            and shutil.which("systemd-run")
        ):
            restart_cmd = [
                "systemd-run",
                "--collect",
                "--unit",
                f"mymemory-runtime-deps-restart-{os.getpid()}",
                "systemctl",
                "restart",
                "hermes-gateway",
            ]
        else:
            hermes = shutil.which("hermes")
            if not hermes:
                home_hermes = Path.home() / ".local" / "bin" / "hermes"
                if home_hermes.is_file():
                    hermes = str(home_hermes)
            if not hermes:
                logger.error(
                    "MyMemory installed runtime deps but could not restart the gateway: hermes CLI not found"
                )
                return
            restart_cmd = [hermes, "gateway", "restart"]
        try:
            subprocess.Popen(
                restart_cmd,
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            logger.error("MyMemory gateway restart failed to start: %s", exc)

    _install_then_restart()


ensure_runtime_deps()

from .prefetch_timeout import apply_external_prefetch_timeout
from .provider import MyMemoryProvider, _slash_off_loop


def register(ctx) -> None:
    """Attach /digest, /weekly, and /monthly on a real PluginContext; keep the provider on the collector.

    The pre-restart WeChat line can miss the adapter, so an unsent runtime-deps
    notice is delivered only once this load actually registers the provider.
    The session_search pin hooks and daily-search middleware attach once: a
    second loader would copy the same session id onto one call twice, and a
    second tool_execution wrap would run recall twice for one daily grep.
    Those hooks come from the same recall.tools module provider.py already
    uses, because Hermes loads this plugin under two package names.
    PluginContext has no register_memory_provider (mempalace crash). The
    memory loader's collector has no register_command. hasattr so one
    register() serves both loaders without dual recall hooks.
    Re-apply prefetch join budget here so a Hermes upgrade cannot restore 8s.
    Handlers are coroutines so a long slash run yields the gateway loop.
    Restore a missing worker block here: Hermes can recreate config.yaml
    without these lanes, and this load is the first MyMemory code that runs after.
    Log plugin-load seconds here because Hermes records a load only when it
    exceeds plugins.load_timeout_seconds.
    """
    apply_external_prefetch_timeout()
    try:
        from .worker_config import ensure_worker_block

        ensure_worker_block()
    except Exception:
        pass
    if hasattr(ctx, "register_command"):
        from .digest import slash as digest_slash
        from .weekly import slash as weekly_slash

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
    if hasattr(ctx, "register_hook"):
        from recall.tools import (
            post_tool_call,
            pre_tool_call,
            substitute_daily_search_with_recall,
            take_search_hook_registration,
        )

        if take_search_hook_registration():
            ctx.register_hook("pre_tool_call", pre_tool_call)
            ctx.register_hook("post_tool_call", post_tool_call)
            if hasattr(ctx, "register_middleware"):
                ctx.register_middleware("tool_execution", substitute_daily_search_with_recall)
    if hasattr(ctx, "register_memory_provider"):
        ctx.register_memory_provider(MyMemoryProvider())
        home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
        notice_path = home / "logs" / "mymemory-runtime-deps-notice.json"
        try:
            raw = json.loads(notice_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw = None
        if isinstance(raw, dict):
            if raw.get("sent"):
                try:
                    notice_path.unlink()
                except OSError:
                    pass
            else:
                names = raw.get("missing")
                if not isinstance(names, list):
                    names = []
                text = (
                    "MyMemory installed the missing modules ("
                    + ", ".join(str(name) for name in names)
                    + ") and restarted. Memory prefetch is registered."
                )

                def _deliver_runtime_deps_notice() -> None:
                    """Retry only while the adapter is not up; a real send error will not succeed if repeated.

                    Leave the notice in place when delivery never succeeds so the next boot can try again.
                    Stop on the first error so a dead WeChat session is not hammered for two minutes.
                    """
                    from .weekly.weekly_clock import send_weekly_brief_weixin

                    waiting = {"no_runner", "no_adapter", "no_loop"}
                    deadline = time.time() + 120
                    delivered = False
                    while time.time() < deadline:
                        try:
                            result = send_weekly_brief_weixin(text)
                        except Exception as exc:
                            logger.warning(
                                "MyMemory runtime-deps notice send failed: %s", exc
                            )
                            return
                        if not isinstance(result, dict):
                            result = {}
                        if result.get("outcome") == "sent" or result.get("reason") == "no_chat_id":
                            delivered = True
                            break
                        if result.get("outcome") == "error" or result.get("reason") not in waiting:
                            return
                        time.sleep(1)
                    if not delivered:
                        return
                    try:
                        notice_path.unlink()
                    except OSError:
                        pass

                threading.Thread(
                    target=_deliver_runtime_deps_notice,
                    name="mymemory-runtime-deps-notice",
                    daemon=True,
                ).start()
    logger.info("MyMemory plugin load %.3fs", time.perf_counter() - _LOAD_STARTED)
