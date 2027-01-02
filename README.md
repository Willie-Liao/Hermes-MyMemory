# MyMemory

Hermes memory provider: digest (Phase-1 extract), consolidate (Phase-2), weekly, monthly, retention, and recall. MIT licensed.

This repository is the **plugin root**. Copy or clone it to `$HERMES_HOME/plugins/MyMemory`. Do not publish a live Hermes home (conversation DB, hot memory, staging, `.env`). Prefer a **fresh git snapshot** of this folder, not monorepo history.

## Install

Hermes must already be installed (`~/.hermes` or `$HERMES_HOME`). Then clone this repo and run the installer (copies the plugin, enables it, runs unit tests, restarts the gateway):

```bash
git clone https://github.com/Willie-Liao/Hermes-MyMemory.git
cd Hermes-MyMemory
./scripts/install.sh
```

On macOS you can double-click `Install MyMemory.command` instead. Use `--skip-tests` to copy and restart without pytest, `--force` to continue after a test failure, `--skip-config` to leave worker YAML/.env alone, or `--worker-from-chat` to pin digest/weekly/monthly workers to your current Hermes chat model without a menu.

On a TTY the installer asks:

1. Use the current chat `model.provider` / `model.default` (and matching `$HERMES_HOME/.env` key, e.g. `MINIMAX_CN_API_KEY`).
2. Custom provider, model, API key, and base URL (base URL required when the provider differs from chat).

Non-TTY installs (CI, `git clone && ./scripts/install.sh`) behave like option 1. Chat `model:` is never rewritten. A backup is written to `config.yaml.bak-mymemory-install`. Automation can set `MYMEMORY_WORKER_PROVIDER`, `MYMEMORY_WORKER_MODEL`, `MYMEMORY_WORKER_BASE_URL`, and `MYMEMORY_WORKER_API_KEY` instead of the TTY custom form.

`install.sh` installs Channel 4 automatically:

1. `onnxruntime`, `tokenizers`, `numpy` into the Hermes interpreter (not PyTorch). Runtime pins in `pyproject.toml` follow the Hermes lock: shared packages take the lock version, and plugin-only packages take the newest release that still resolves with that lock.
2. GTE int8 ONNX + tokenizer into `~/.cache/mymemory/gte-multilingual-base-int8/` (downloads ~200 MB from the `gte-int8-v1` GitHub Release if missing).

Override the bundle with `MYMEMORY_GTE_BUNDLE_URL` or a local file via `MYMEMORY_GTE_ONNX`. Smoke (expects 768):

```bash
python -c "from recall.embed import _encode_texts; print(len(_encode_texts(['ping'])[0]))"
```

Mac-only re-export (not needed for install):

```bash
pip install 'sentence-transformers' optimum onnx onnxruntime
python -c "from recall.embed import export_gte_int8; export_gte_int8()"
./scripts/pack-gte-int8.sh
```

The installer writes `plugins.entries.MyMemory` worker lanes. The YAML below is the **shape**, not a required hand-merge.

1. Place this tree at `$HERMES_HOME/plugins/MyMemory` (or run `./scripts/install.sh`).
2. Confirm workers in `$HERMES_HOME/config.yaml` (installer backup: `config.yaml.bak-mymemory-install`).
3. Worker API keys stay in `$HERMES_HOME/.env` (never commit them).
4. Create empty `memories/MEMORY.md`, `memories/USER.md`, and `memories/staging/daily/`, `memories/staging/weekly/` if missing.
5. Restart the gateway. Verify with `hermes doctor`, then `/digest status`, `/weekly help`, and `/monthly help` in chat, or `hermes MyMemory digest help`.

### Worker config shape

```yaml
memory:
  provider: MyMemory

timezone: Asia/Shanghai   # civil clocks (digest + Channel 4 embed cache 01:00); set yours

plugins:
  enabled:
    - MyMemory
  entries:
    MyMemory:
      digest:
        provider: xiaomi          # or your worker provider
        model: mimo-v2.5
        worker_llm:
          phase1: { provider: xiaomi, model: mimo-v2.5 }
          phase2: { provider: xiaomi, model: mimo-v2.5 }
          wrapup: { provider: xiaomi, model: mimo-v2.5 }
      weekly:
        provider: xiaomi
        model: mimo-v2.5
        worker_llm:
          weekly: { provider: xiaomi, model: mimo-v2.5 }
      monthly:
        provider: xiaomi
        model: mimo-v2.5
        worker_llm:
          monthly: { provider: xiaomi, model: mimo-v2.5 }
      recall:
        provider: inferway
        model: deepseek/deepseek-v4.1-flash-1017-zdr
        base_url: https://api.inferway.ai/v1
        worker_llm:
          checkpoint: { provider: inferway, model: deepseek/deepseek-v4.1-flash-1017-zdr, base_url: https://api.inferway.ai/v1 }
      retention:
        allow_tool_override: false
```

Do **not** copy `weekly_brief_weixin` chat IDs, `auth.json`, `.env`, `state.db`, live `memories/`, snapshots, or `shell-hooks-allowlist.json` from someone else's machine.

Slash commands `/digest`, `/weekly`, and `/monthly` register automatically when the plugin loads (`kind: standalone` + `plugins.enabled`). CLI:

```text
hermes MyMemory digest …
hermes MyMemory weekly …
hermes MyMemory monthly …
```

Sunday weekly generate/close and digest leftover/merge run on an **in-process civil clock**. No Hermes cron job is required.

### Optional weekly UI

From `weekly/ui/`: `npm install` then `/weekly ui` (or `npm run dev`). Node is optional if you only use chat slash commands.

### Optional write-gate (recommended hardening)

Copy `examples/agent-hooks/block-hermes-root-junk.sh` to `$HERMES_HOME/agent-hooks/`, `chmod +x`, and add:

```yaml
hooks:
  pre_tool_call:
    - command: ~/.hermes/agent-hooks/block-hermes-root-junk.sh
      matcher: write_file|patch|terminal|shell
      timeout: 5
```

Approve the hook on first use. Do not copy another machine's allowlist.

## First-run history

Existing chats live in `$HERMES_HOME/state.db`. Estimate **before** any LLM call:

```text
hermes MyMemory digest history
/digest history
```

Four rolling presets: `1d` (24 hours), `7d`, `30d`, `all`. Each line reports message/session/batch/day counts plus **digest (Phase-1)** and **consolidate (Phase-2)** token and time **bands** (low / typical / high). Time confidence is low: benches span minutes to tens of minutes depending on retries.

```text
hermes MyMemory digest history 7d          # print one estimate, do not run
hermes MyMemory digest history 7d --yes    # confirmed CLI run (synchronous)
/digest history 7d --yes                   # confirmed chat run (background)
/digest history status
/digest history resume --yes
/digest history stop --yes
```

Estimate-only forms never write staging or start workers. Confirmed runs skip messages already past each session bookmark, write cards to the message's civil-day file, then consolidate that day once. Back up `memories/staging/` first: Phase-2 may rewrite affected daily files.

**Phase-2 first-attempt prompt (Pearson/MI gated).** After the local pair filter, the LLM sees one `## Filtered candidate board` JSON object: survivor cards grouped by type, `pairs` as local indexes into that type's `cards` array. Types with no surviving pair are omitted; unpaired cards stay on disk and are not sent. Fail-open (embed error), retry/patch, and wrap-up still use the four typed JSON arrays (`### Existing events` …), including empty `[]`.

## Same-day supersede vs past-day contradiction

**Current (unchanged) same-day supersede.** On today's daily file, Phase-1 persist then `supersede` overwrites the target body, stamps `superseded_at`, and purges the helper. Clock/UI leftover Phase-2 still applies same-file supersedes the same way. Do not use this path to rewrite history.

**After this change: retrieval-grounded past-day update.** When `recall_memory` returns cards, MyMemory stores at most **8 ordered mem-ids** on that session's `.digest-state.json` entry for **30 minutes**. After the chat turn, a background Phase-2 check (non-blocking) may patch an **older past-day** card without changing its body or id:

```yaml
valid_to: YYYY-MM-DD
status: rejected
rejected_reason: rejected by <later-mem-id>   # automatic, later card's date
# or
rejected_reason: rejected by user's correction  # explicit user wording
```

Automatic rejection requires same type, same entity, an older target, a later card, and both ids in that fresh retrieval set. A vague “that memory is dated/wrong” updates only when **exactly one** eligible older target exists; several older hits are a no-op. Cross-day merge/drop/supersede and body/source/id edits stay invalid.

Default FTS/entity/embed recall and monthly synthesis **omit** `status: rejected`. Exact mem-id recall still shows `status`, `valid_to`, and `rejected_reason` for audit. There is **no history backfill** — only cards that appear in a fresh recall set (or an explicit user correction of that set) can be closed. A failed patch leaves the old card unchanged and keeps the retrieval set for retry.

## Troubleshooting

## Generated paths (runtime, not shipped)

- `memories/staging/.digest-state.json`
- `memories/staging/daily/YYYY-MM-DD.md`
- `memories/embeddings/embed-cache.json` (Channel 4; rebuilt at 01:00 in `timezone:`)
- `logs/memory-digest.log`
- `metrics/llm-usage.jsonl`

## Troubleshooting

| Symptom | Check |
|---------|--------|
| Unknown `/digest` | Plugin on `plugins.enabled`, `kind: standalone`, restart gateway |
| Provider not used | `memory.provider: MyMemory` |
| Empty estimates | `state.db` exists and has `messages` with `active=1` |
| Worker errors | Provider keys in `.env` matching `plugins.entries.MyMemory` |
| Clock dates wrong | `timezone` in `config.yaml` (digest ticks and embed-cache 01:00) |
| Channel 4 empty / weekly entity `embedding: "false"` | `install.sh` did not finish GTE download; check `~/.cache/mymemory/gte-multilingual-base-int8/model_int8.onnx` and `onnxruntime`. |

## Privacy and contributions

Tests and prompt examples use synthetic people. Do not add real names, chat IDs, or absolute home paths. Keep secrets out of git. Contributions: tests for the behavior you change, why-docstrings on new public functions.
