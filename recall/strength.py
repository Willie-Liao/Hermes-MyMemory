"""ACT-R base-level strength so recency is a power law, not a decay cron.

Exponential MemoryBank decay would drop repeatedly used June cards; Anderson &
Schooler need-probability is t^{-d}. Neighbor credit is positive-sum but capped
so one hot entity cannot inflate a 40-member clique.
"""

from __future__ import annotations

import math
import os
import queue
import re
import threading
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

D = 0.5
W0 = 1.0
W1 = 0.5
ALPHA_NEIGHBOR = 0.25
NEIGHBOR_CREDIT_CAP = 1.0
STRENGTH_MIN = 0.0
STRENGTH_MAX = 10.0
THETA_INJECT = 1.0
THETA_ARCHIVE = 0.5
ARCHIVE_AGE_DAYS = 180

OPTIONAL_FIELDS = (
    "strength",
    "recall_n",
    "last_recall_at",
    "first_seen",
    "last_direct_recall_at",
    "direct_recall_day_n",
)
_MONTH_KEY_ID = re.compile(
    r"^mem-(\d{4}-\d{2})-key-(decision|procedure)-[0-9a-f]+$"
)


def _as_date(value: Any, default: date | None = None) -> date | None:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    text = str(value or "").strip()
    if not text:
        return default
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return default


def base_level(
    recall_n: float,
    first_seen: date | str | None,
    *,
    last_recall_at: date | str | None = None,
    now: date | None = None,
) -> float:
    """Decay from the last recall, with earlier uses spread across the card's life.

    A single clock from first_seen keeps a card strong months after it stopped
    being used. Petrov's hybrid keeps the exact t^{-d} of the latest recall and
    approximates the older ones from first_seen, so no recall-date list is stored.
    Dividing by (1-d) matches the previous one-clock formula when last_recall_at
    is missing, so archive thresholds do not move for cards that were never stamped.
    """
    n = max(float(recall_n or 0.0), 0.0)
    if n <= 0:
        return 0.0
    today = now or date.today()
    born = _as_date(first_seen, today) or today
    recent_on = _as_date(last_recall_at, None) or born
    t1 = max((today - recent_on).days, 0.5)
    tn = max((today - born).days, t1)
    recent = min(n, 1.0) * (t1 ** -D)
    older_n = max(n - 1.0, 0.0)
    if older_n == 0.0 or tn == t1:
        older = older_n * (t1 ** -D)
    else:
        older = older_n * ((tn ** (1.0 - D)) - (t1 ** (1.0 - D))) / ((1.0 - D) * (tn - t1))
    total = recent + older
    if total <= 0.0:
        return 0.0
    return math.log(total / (1.0 - D))


def strength_value(
    *,
    recall_n: float,
    first_seen: date | str | None,
    importance: int = 3,
    now: date | None = None,
    last_recall_at: date | str | None = None,
    evidence: Sequence[Mapping[str, Any]] = (),
) -> float:
    """Use evidence cards so a month rewrite cannot wipe strength that still lives on those days.

    An empty evidence list keeps the caller's own counter. Python round is not
    used for importance; the caller passes floor(mean + 0.5).
    """
    if evidence:
        levels = []
        for card in evidence:
            n = float(card.get("recall_n") or 0.0)
            if n <= 0:
                continue
            levels.append(
                base_level(
                    n,
                    card.get("first_seen") or card.get("valid_from"),
                    last_recall_at=card.get("last_recall_at"),
                    now=now,
                )
            )
        b = max(levels) if levels else 0.0
    else:
        b = base_level(
            recall_n,
            first_seen,
            last_recall_at=last_recall_at,
            now=now,
        )
    raw = W0 * b + W1 * (int(importance) - 3)
    return max(STRENGTH_MIN, min(STRENGTH_MAX, raw))


def neighbor_credits(
    neighbors: Mapping[str, float] | Iterable[tuple[str, float]],
) -> dict[str, float]:
    """Depth-1 UTR credit: n_k += α c_ik, total ≤ 1.0, proportional if over cap."""
    if isinstance(neighbors, Mapping):
        items = [(k, float(v)) for k, v in neighbors.items()]
    else:
        items = [(k, float(v)) for k, v in neighbors]
    raw = [(k, ALPHA_NEIGHBOR * w) for k, w in items if w > 0]
    total = sum(c for _, c in raw)
    if total <= 0:
        return {}
    scale = 1.0 if total <= NEIGHBOR_CREDIT_CAP else NEIGHBOR_CREDIT_CAP / total
    return {k: c * scale for k, c in raw}


def _same_day_direct_credit(parsed: Mapping[str, Any], today: date) -> float:
    """Halve each later direct hit on the same local day so loops cannot farm strength.

    Neighbor credit must not use this path: a shown card is not a retrieval the
    user asked for, and last_recall_at alone cannot tell those two events apart.
    """
    last_direct = _as_date(parsed.get("last_direct_recall_at"), None)
    day_n = int(parsed.get("direct_recall_day_n") or 0)
    if last_direct != today:
        last_recall = _as_date(parsed.get("last_recall_at"), None)
        if last_direct is None and last_recall == today:
            day_n = max(day_n, 1)
        else:
            day_n = 0
    return 0.5 ** day_n


def apply_recall(
    parsed: dict[str, Any],
    *,
    now: date | None = None,
    neighbor_weights: Mapping[str, float] | None = None,
    credit: float = 1.0,
) -> dict[str, Any]:
    """Add recall credit. A full hit moves last_recall_at; a shown neighbor does not.

    Treating a sidebar mention as a recall today would reset decay for a card
    the user did not ask for. credit below 1 only raises recall_n.
    Direct hits on the same calendar day add 1.0, then 0.5, 0.25, ...
    """
    today = now or date.today()
    added = float(credit)
    direct = added >= 1.0
    if direct:
        added = _same_day_direct_credit(parsed, today)
        last_direct = _as_date(parsed.get("last_direct_recall_at"), None)
        day_n = int(parsed.get("direct_recall_day_n") or 0)
        if last_direct != today:
            last_recall = _as_date(parsed.get("last_recall_at"), None)
            if last_direct is None and last_recall == today:
                day_n = max(day_n, 1)
            else:
                day_n = 0
        parsed["direct_recall_day_n"] = day_n + 1
        parsed["last_direct_recall_at"] = today.isoformat()
    n = float(parsed.get("recall_n") or 0) + added
    first = parsed.get("first_seen") or parsed.get("valid_from") or today.isoformat()
    parsed["recall_n"] = n
    parsed["first_seen"] = str(first)[:10]
    if direct:
        parsed["last_recall_at"] = today.isoformat()
    imp = int(parsed.get("importance") or 3)
    parsed["strength"] = round(
        strength_value(
            recall_n=n,
            first_seen=parsed["first_seen"],
            last_recall_at=parsed.get("last_recall_at"),
            importance=imp,
            now=today,
        ),
        4,
    )
    return neighbor_credits(neighbor_weights or {})


def _fmt_field(value: Any) -> Any:
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _upsert_optional_frontmatter(fm: str, parsed: Mapping[str, Any]) -> str:
    """Keep the existing card body and fence; only add or replace ACT-R keys."""
    keep = []
    skip = {f"{k}:" for k in OPTIONAL_FIELDS}
    for line in fm.splitlines():
        if any(line.startswith(prefix) for prefix in skip):
            continue
        keep.append(line)
    for key in OPTIONAL_FIELDS:
        if key not in parsed:
            continue
        keep.append(f"{key}: {_fmt_field(parsed[key])}")
    return "\n".join(keep)


def _month_file(staging: Path | None, month_key: str) -> Path:
    """Resolve the month file under the caller's staging, not the process home.

    stamp runs from tests and from prefetch with an explicit root. month_file_path
    always follows HERMES_HOME, which would write the live month during a unit test.
    """
    if staging is not None:
        return Path(staging) / "monthly" / f"{month_key}.md"
    from monthly_state import month_file_path

    return month_file_path(month_key)


def _staging_root(staging: Path | None) -> Path:
    """Use the caller's staging root so a test refresh cannot write the live month."""
    if staging is not None:
        return Path(staging)
    from monthly_state import monthly_staging_dir

    return monthly_staging_dir().parent


def _keyword_signature(value: Any) -> tuple:
    """Compare keyword rows without caring about list versus tuple from YAML."""
    if not isinstance(value, (list, tuple)):
        return ()
    rows = []
    for item in value:
        if not isinstance(item, dict):
            continue
        canonical = str(item.get("canonical") or "").strip()
        originals = item.get("originals") or ()
        if isinstance(originals, str):
            originals = [originals]
        rows.append(
            (
                canonical,
                tuple(str(surface).strip() for surface in originals if str(surface).strip()),
            )
        )
    return tuple(rows)


def _fill_row_from_cards(
    row: dict[str, Any],
    cards: list[dict[str, Any]],
    *,
    procedure: bool,
    now: date | None,
) -> bool:
    """Copy evidence strength and keywords onto one month row without touching its recall counter.

    A daily edit must not look like the month row itself was recalled.
    """
    before_strength = row.get("strength")
    before_importance = row.get("importance")
    before_keywords = _keyword_signature(row.get("procedure_keywords")) if procedure else ()
    if cards:
        importance = math.floor(
            sum(int(card.get("importance") or 3) for card in cards) / len(cards) + 0.5
        )
    else:
        importance = 3
    row["importance"] = importance
    row["strength"] = round(
        strength_value(
            recall_n=0.0,
            first_seen=None,
            importance=importance,
            now=now,
            evidence=cards,
        ),
        4,
    )
    if procedure:
        try:
            from digest.digest_tools import union_procedure_keywords
        except ImportError:
            from digest_tools import union_procedure_keywords
        fresh = union_procedure_keywords(*(card.get("procedure_keywords") for card in cards))
        if fresh:
            row["procedure_keywords"] = fresh
        else:
            row.pop("procedure_keywords", None)
    if row.get("strength") != before_strength or row.get("importance") != before_importance:
        return True
    if procedure and _keyword_signature(row.get("procedure_keywords")) != before_keywords:
        return True
    return False


def refresh_citing_month_rows(
    daily_id: str | None = None,
    *,
    staging: Path | None = None,
    now: date | None = None,
    index: Any = None,
) -> None:
    """Follow month evidence ids so a stamp does not scan every daily card.

    A card table built before the text check parsed every daily file for an
    id that no month row cites. Fail-open: one bad month file does not abort
    the daily write. This does not add recall credit. Omit daily_id to
    refresh every row. Prose and the stored embedding stay as written.
    A caller already holding a BlockIndex passes ``index`` so each evidence id
    is a dict lookup on the just-stamped cards, not a resolve_id file open.
    Pipeline-written evidence ids are exact, so the typo snap is not needed.
    """
    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("RECALL_PERSIST_IN_TEST"):
        return
    wanted = str(daily_id or "").strip()
    root = _staging_root(staging)
    monthly = root / "monthly"
    if not monthly.is_dir():
        return
    try:
        from io import StringIO

        from ruamel.yaml import YAML

        from memory_staging import _split_week_doc_frontmatter

        from .ids import resolve_id
    except ImportError:
        return
    engine = YAML()
    engine.preserve_quotes = True
    engine.allow_unicode = True
    for path in sorted(monthly.glob("????-??.md")):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        if wanted and wanted not in text:
            continue
        try:
            fm, body = _split_week_doc_frontmatter(text)
            if fm is not None:
                if not body or not text.endswith(body):
                    continue
                header = text[: len(text) - len(body)]
            else:
                header = ""
                body = text
            data = engine.load(StringIO(body))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        changed = False
        for section, procedure in (("key_decisions", False), ("key_procedures", True)):
            for row in data.get(section) or []:
                if not isinstance(row, dict):
                    continue
                evidence_ids = [
                    str(item).strip()
                    for item in (row.get("evidence") or [])
                    if str(item).strip()
                ]
                if wanted and wanted not in evidence_ids:
                    continue
                cards = []
                for evidence_id in evidence_ids:
                    if index is not None:
                        rec = index.get(evidence_id)
                    else:
                        rec = resolve_id(evidence_id, staging=root)
                    if rec is not None:
                        cards.append(dict(rec.parsed))
                if _fill_row_from_cards(row, cards, procedure=procedure, now=now):
                    changed = True
        if not changed:
            continue
        try:
            buf = StringIO()
            engine.dump(data, buf)
            dumped = buf.getvalue()
            if dumped and not dumped.endswith("\n"):
                dumped += "\n"
            path.write_text(header + dumped, encoding="utf-8")
        except Exception:
            continue


def _stamp_month_row(
    month_key: str,
    kind: str,
    mem_id: str,
    *,
    staging: Path | None,
    now: date | None,
    credit: float,
    seen: set[str] | None = None,
    index: Any = None,
) -> dict[str, Any] | None:
    """Credit this month row in the file so the stamp cannot rebuild every entity.

    A full month rebuild re-checked embedding for the whole month before the row
    was found. The daily cards keep the same credit, and this row's stored
    strength is recomputed from those cards. Procedure canonicals are copied
    from those cards. A missing evidence card is skipped.
    """
    from .ids import BlockIndex

    path = _month_file(staging, month_key)
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
        from io import StringIO

        from ruamel.yaml import YAML

        from memory_staging import _split_week_doc_frontmatter

        fm, body = _split_week_doc_frontmatter(text)
        if fm is not None:
            if not body or not text.endswith(body):
                return None
            header = text[: len(text) - len(body)]
        else:
            header = ""
            body = text
        engine = YAML()
        engine.preserve_quotes = True
        engine.allow_unicode = True
        data = engine.load(StringIO(body))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    section = "key_decisions" if kind == "decision" else "key_procedures"
    target = None
    for row in data.get(section) or []:
        if isinstance(row, dict) and str(row.get("id") or "") == mem_id:
            target = row
            break
    if target is None:
        return None
    store = index if index is not None else BlockIndex(path.parent.parent)
    evidence_ids = [str(item).strip() for item in (target.get("evidence") or []) if str(item).strip()]
    for evidence_id in evidence_ids:
        stamp_recall_on_card(
            evidence_id,
            staging=staging,
            now=now,
            credit=1.0,
            index=store,
            seen=seen,
            skip_month_refresh=True,
        )
    cards = []
    for evidence_id in evidence_ids:
        rec = store.get(evidence_id)
        if rec is not None:
            cards.append(dict(rec.parsed))
    apply_recall(target, now=now, credit=credit)
    if cards:
        importance = math.floor(
            sum(int(card.get("importance") or 3) for card in cards) / len(cards) + 0.5
        )
    else:
        importance = 3
    target["importance"] = importance
    target["strength"] = round(
        strength_value(
            recall_n=0.0,
            first_seen=None,
            importance=importance,
            now=now,
            evidence=cards,
        ),
        4,
    )
    if kind == "procedure" and cards:
        try:
            from digest.digest_tools import union_procedure_keywords
        except ImportError:
            from digest_tools import union_procedure_keywords
        fresh = union_procedure_keywords(
            *(card.get("procedure_keywords") for card in cards)
        )
        if fresh:
            target["procedure_keywords"] = fresh
    try:
        from io import StringIO

        buf = StringIO()
        engine.dump(data, buf)
        dumped = buf.getvalue()
        if dumped and not dumped.endswith("\n"):
            dumped += "\n"
        path.write_text(header + dumped, encoding="utf-8")
    except Exception:
        return None
    for evidence_id in evidence_ids:
        try:
            refresh_citing_month_rows(evidence_id, staging=staging, now=now, index=store)
        except Exception:
            continue
    return {key: target.get(key) for key in (*OPTIONAL_FIELDS, "importance")}


def stamp_recall_on_card(
    block_id: str,
    *,
    staging: Path | None = None,
    now: date | None = None,
    credit: float = 1.0,
    index: Any = None,
    seen: set[str] | None = None,
    skip_month_refresh: bool = False,
) -> dict[str, Any] | None:
    """Persist apply_recall onto the daily card or the monthly key row.

    Chat recall used to leave staging unchanged; pytest-only apply_recall never
    flushed. Fail-open: missing card or IO error returns None and does not raise.
    Credit is added to the card file, not a recall-time index snapshot, so two
    overlapping lookups cannot both write recall_n=1. index still finds the path
    without rescanning daily/*.md for every id in one job.
    seen skips a daily id already credited in this turn, so two monthly rows
    that cite the same card add 1, not 2.
    skip_month_refresh is set while a month row is crediting its own evidence,
    so the citing refresh runs once after that row is written instead of
    against a half-updated file. The citing refresh reuses the same index, so
    month evidence strength reads the stamped cards without reopening files.
    """
    from .ids import BlockIndex, _FRONTMATTER_RE

    if os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("RECALL_PERSIST_IN_TEST"):
        return None

    mem_id = str(block_id or "").strip()
    month_hit = _MONTH_KEY_ID.match(mem_id)
    if month_hit:
        return _stamp_month_row(
            month_hit.group(1),
            month_hit.group(2),
            mem_id,
            staging=staging,
            now=now,
            credit=credit,
            seen=seen,
            index=index,
        )
    if seen is not None and mem_id in seen:
        return None

    store = index if index is not None else BlockIndex(staging)
    rec = store.get(mem_id)
    if rec is None or not rec.path.is_file():
        return None
    try:
        text = rec.path.read_text(encoding="utf-8")
    except OSError:
        return None
    parts: list[str] = []
    last = 0
    wrote = False
    parsed: dict[str, Any] | None = None
    for match in _FRONTMATTER_RE.finditer(text):
        parts.append(text[last : match.start()])
        try:
            fm_obj = yaml.safe_load(match.group(1))
        except yaml.YAMLError:
            fm_obj = None
        if isinstance(fm_obj, dict) and str(fm_obj.get("id") or "").strip() == rec.block_id:
            parsed = dict(fm_obj)
            apply_recall(parsed, now=now, credit=credit)
            rec.parsed.update({key: parsed.get(key) for key in OPTIONAL_FIELDS})
            new_fm = _upsert_optional_frontmatter(match.group(1), parsed)
            parts.append(f"---\n{new_fm}\n---\n{match.group(2)}")
            wrote = True
        else:
            parts.append(match.group(0))
        last = match.end()
    parts.append(text[last:])
    if not wrote or parsed is None:
        return None
    try:
        rec.path.write_text("".join(parts), encoding="utf-8")
    except OSError:
        return None
    if seen is not None:
        seen.add(mem_id)
    if not skip_month_refresh:
        try:
            refresh_citing_month_rows(mem_id, staging=staging, now=now, index=store)
        except Exception:
            return {key: parsed.get(key) for key in OPTIONAL_FIELDS}
    return {key: parsed.get(key) for key in OPTIONAL_FIELDS}


def should_drop_from_prefetch(parsed: Mapping[str, Any]) -> bool:
    """L1 forget reads live decay so a snapshot from the stamp day cannot keep a cold card in Band B."""
    if "recall_n" not in parsed and "strength" not in parsed:
        return False
    try:
        live = strength_value(
            recall_n=float(parsed.get("recall_n") or 0),
            first_seen=parsed.get("first_seen") or parsed.get("valid_from"),
            last_recall_at=parsed.get("last_recall_at"),
            importance=int(parsed.get("importance") or 3),
        )
    except (TypeError, ValueError):
        return False
    return live < THETA_INJECT


def should_archive_body(parsed: Mapping[str, Any], *, now: date | None = None) -> bool:
    """L2 forget uses live decay so a stale snapshot cannot keep an unused card.

    The stored strength is whatever it was on the last stamp. Reading it here
    would skip archive for a card whose last recall is long past.
    """
    item_type = str(parsed.get("type") or "").strip()
    if item_type == "decision":
        return False
    try:
        importance = int(parsed.get("importance") or 3)
    except (TypeError, ValueError):
        importance = 3
    if importance > 3:
        return False
    today = now or date.today()
    try:
        strength = strength_value(
            recall_n=float(parsed.get("recall_n") or 0),
            first_seen=parsed.get("first_seen") or parsed.get("valid_from"),
            last_recall_at=parsed.get("last_recall_at"),
            importance=importance,
            now=today,
        )
    except (TypeError, ValueError):
        return False
    if strength >= THETA_ARCHIVE:
        return False
    seen = _as_date(parsed.get("first_seen") or parsed.get("valid_from"), None)
    if seen is None:
        return False
    return (today - seen).days > ARCHIVE_AGE_DAYS


class _StampJob:
    """Carry stamp-queue metadata with the callable so finish/fail can name the job.

    A bare callable cannot record kind or card ids after the chat tool has already
    returned. The worker needs those fields on the same object it dequeues.
    """

    def __init__(
        self,
        run: Callable[[], Any],
        *,
        kind: str,
        card_ids: Sequence[str] | None = None,
        trace_id: str | None = None,
        session_id: str | None = None,
        job_id: str | None = None,
    ) -> None:
        self.run = run
        self.kind = str(kind or "stamp")
        self.card_ids = [str(mid) for mid in (card_ids or []) if str(mid).strip()]
        self.trace_id = str(trace_id).strip() if trace_id else ""
        self.session_id = str(session_id).strip() if session_id else ""
        self.job_id = str(job_id or uuid.uuid4().hex)


_STAMP_QUEUE: queue.Queue[_StampJob] = queue.Queue()
_STAMP_WORKER: threading.Thread | None = None
_STAMP_WORKER_LOCK = threading.Lock()


def _record_stamp_queue_event(
    job: _StampJob,
    event: str,
    *,
    card_ids: Sequence[str] | None = None,
    error_type: str | None = None,
) -> None:
    """Append one stamp-queue ledger row without changing FIFO stamp order.

    handle_tool writes the recall row before these jobs run, so enqueue/start/
    finish/fail must be separate fail-open rows joined by job_id. A disk error
    here must not skip the stamp or kill the daemon worker.
    """
    try:
        from worker_llm import record_worker_usage

        retrieval: dict[str, Any] = {
            "event": event,
            "job_id": job.job_id,
            "kind": job.kind,
            "card_ids": [str(mid) for mid in (card_ids if card_ids is not None else job.card_ids)],
        }
        if job.trace_id:
            retrieval["trace_id"] = job.trace_id
        if job.session_id:
            retrieval["session_id"] = job.session_id
        if error_type:
            retrieval["error_type"] = error_type
        record_worker_usage(
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "plugin": "memory-stamp",
                "purpose": "stamp_queue",
                "retrieval": retrieval,
                "api_calls": 0,
                "cost_usd": 0.0,
                "total_tokens": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "model": "",
            }
        )
    except Exception:
        pass


def enqueue_stamp_job(
    job: Callable[[], Any] | _StampJob,
    *,
    kind: str = "stamp",
    card_ids: Sequence[str] | None = None,
    trace_id: str | None = None,
    session_id: str | None = None,
) -> None:
    """Serialize daily-card stamp writes so two writers cannot rewrite the same file.

    Chat recall used to stamp on the request thread, and guidance used a private
    daemon. A later recall stamp and a neighbor stamp could then read-modify-write
    the same daily frontmatter. The enqueue ledger row is written before put so a
    crash after return still shows the job was accepted.
    """
    wrapped = job if isinstance(job, _StampJob) else _StampJob(
        job,
        kind=kind,
        card_ids=card_ids,
        trace_id=trace_id,
        session_id=session_id,
    )
    _record_stamp_queue_event(wrapped, "enqueue")
    _ensure_stamp_worker()
    _STAMP_QUEUE.put(wrapped)


def drain_stamp_queue() -> None:
    """Wait until queued stamp jobs finish so tests can read recall_n after recall returns."""
    _STAMP_QUEUE.join()


def _ensure_stamp_worker() -> None:
    """Keep one daemon worker so FIFO order survives overlapping recall and guidance stamps."""
    global _STAMP_WORKER
    with _STAMP_WORKER_LOCK:
        if _STAMP_WORKER is not None and _STAMP_WORKER.is_alive():
            return
        _STAMP_WORKER = threading.Thread(
            target=_stamp_worker, daemon=True, name="mymemory-stamp"
        )
        _STAMP_WORKER.start()


def _stamp_worker() -> None:
    """Run queued stamp jobs in enqueue order and log fail without stopping the daemon.

    Swallowing the exception still keeps later jobs moving. The fail row records
    only the exception type so a card body cannot leak onto the usage ledger.
    """
    while True:
        job = _STAMP_QUEUE.get()
        try:
            _record_stamp_queue_event(job, "start")
            result = job.run()
            finish_ids = (
                [str(mid) for mid in result]
                if isinstance(result, (list, tuple))
                else list(job.card_ids)
            )
            _record_stamp_queue_event(job, "finish", card_ids=finish_ids)
        except Exception as exc:
            _record_stamp_queue_event(job, "fail", error_type=type(exc).__name__)
        finally:
            _STAMP_QUEUE.task_done()
