"""Channel 4 paraphrase rerank with a lazy int8 ONNX GTE — never load PyTorch in Hermes.

FTS5 wins identifier-dense queries; this path only runs after a miss so BM25
cannot be reranked away. Weights live in ~/.cache/mymemory (or MYMEMORY_GTE_ONNX),
not git. Export once on a Mac (Optimum QInt8); the cloud process uses onnxruntime
only. Peak-RAM spike of fp32 GTE would OOM the ~1.6 GB Hermes box.

Mac export (not CI)::

    pip install 'sentence-transformers' optimum onnx onnxruntime
    python -c "from recall.embed import export_gte_int8; export_gte_int8()"

from the MyMemory plugin directory. Fail-open: missing file / ORT / encode error
returns [] so recall_memory falls through to channel=miss.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Sequence

from . import embed_cache
from .ids import (
    BlockRecord,
    classify_daily_id,
    classify_weekly_id,
    iso_week,
    one_line,
    staging_root,
)

MISS_LOG = ".fts-miss.jsonl"
GATE_RATE = 0.20
DEFAULT_MODEL = "Alibaba-NLP/gte-multilingual-base"
UPGRADE_MODEL = "BAAI/bge-m3"
FORBIDDEN_MODEL = "BAAI/bge-small-zh-v1.5"
CANDIDATE_CAP = 48
CACHE_MIN_ENTRIES = 10
ENCODE_BATCH = 8
COSINE_FLOOR = 0.30
COSINE_GAP = 0.02
EMBED_SHORTLIST = 20
EMBED_KEEP = 10
MAX_LENGTH = 512

_SESSION: Any = None
_TOKENIZER: Any = None


def log_fts_miss(query: str, hit: bool, staging: Path | None = None) -> None:
    """Append one live Channel-3 outcome so the 20% gate is measured, not guessed."""
    root = staging_root(staging)
    path = root / MISS_LOG
    try:
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"q": query, "hit": bool(hit)}) + "\n")
    except OSError:
        return


def miss_rate(staging: Path | None = None) -> float:
    root = staging_root(staging)
    path = root / MISS_LOG
    if not path.is_file():
        return 0.0
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    if not rows:
        return 0.0
    misses = sum(1 for r in rows if not r.get("hit"))
    return misses / len(rows)


def embed_enabled(staging: Path | None = None) -> bool:
    """Channel 4 stays off below the gate so lexical wins cannot be reranked away.

    Mem_Eval sets MYMEMORY_EMBED_FORCE=1 so isolated per-question staging cannot
    wait for a 20% FTS-miss history that never accumulates across instances.
    """
    if (os.environ.get("MYMEMORY_EMBED_FORCE") or "").strip() == "1":
        return True
    return miss_rate(staging) > GATE_RATE


def _cache_dir() -> Path:
    env = (os.environ.get("MYMEMORY_GTE_ONNX") or "").strip()
    if env:
        path = Path(env)
        return path.parent if path.suffix == ".onnx" else path
    return Path.home() / ".cache" / "mymemory" / "gte-multilingual-base-int8"


def _onnx_file() -> Path | None:
    env = (os.environ.get("MYMEMORY_GTE_ONNX") or "").strip()
    if env:
        path = Path(env)
        if path.is_file() and path.suffix == ".onnx":
            return path
        for name in ("model_int8.onnx", "model.onnx"):
            cand = path / name if path.is_dir() else path
            if cand.is_file():
                return cand
        if path.is_dir():
            found = sorted(path.glob("*.onnx"))
            if found:
                return found[0]
        return None
    cache = _cache_dir()
    for name in ("model_int8.onnx", "model.onnx"):
        cand = cache / name
        if cand.is_file():
            return cand
    if cache.is_dir():
        found = sorted(cache.glob("*.onnx"))
        if found:
            return found[0]
    return None


def _drop_session() -> None:
    global _SESSION, _TOKENIZER
    _SESSION = None
    _TOKENIZER = None


def _ort_session():
    """Lazy InferenceSession so plugin import does not pay 300 MB RSS."""
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    onnx_path = _onnx_file()
    if onnx_path is None:
        return None
    try:
        import onnxruntime as ort
    except ImportError:
        return None
    try:
        _SESSION = ort.InferenceSession(
            str(onnx_path), providers=["CPUExecutionProvider"]
        )
    except Exception:
        return None
    return _SESSION


def _tokenizer():
    global _TOKENIZER
    if _TOKENIZER is not None:
        return _TOKENIZER
    cache = _cache_dir()
    tok_path = cache / "tokenizer.json"
    if not tok_path.is_file():
        onnx = _onnx_file()
        if onnx is not None:
            tok_path = onnx.parent / "tokenizer.json"
    if not tok_path.is_file():
        return None
    try:
        from tokenizers import Tokenizer
    except ImportError:
        return None
    try:
        tok = Tokenizer.from_file(str(tok_path))
        tok.enable_truncation(max_length=MAX_LENGTH)
        tok.no_padding()
    except Exception:
        return None
    _TOKENIZER = tok
    return _TOKENIZER


def _mean_pool(hidden: Any, mask: Any) -> Any:
    import numpy as np

    weights = mask.astype("float32")[:, :, None]
    summed = (hidden * weights).sum(axis=1)
    counts = weights.sum(axis=1).clip(min=1e-9)
    return summed / counts


def _unit_direction(mean_dir: Sequence[float] | None) -> list[float] | None:
    """Unit cone axis, or None when the caller did not supply one.

    A non-unit mean would scale the subtracted component and leave a leftover
    of the shared direction in the residual.
    """
    if not mean_dir:
        return None
    coords = [float(value) for value in mean_dir]
    norm = sum(value * value for value in coords) ** 0.5
    if norm == 0.0:
        return None
    return [value / norm for value in coords]


def _l2_normalize(rows: Any, mean_dir: Sequence[float] | None = None) -> Any:
    """Renormalise rows, after dropping the shared cone when ``mean_dir`` is set.

    Encoding still calls this with no axis, so cached vectors stay raw. Guidance
    passes the axis here so later dots are not dominated by the model mean.
    """
    import numpy as np

    arr = np.asarray(rows, dtype="float32")
    hat = _unit_direction(mean_dir)
    if hat is not None and arr.ndim == 2 and arr.shape[1] == len(hat):
        axis = np.asarray(hat, dtype="float32")
        arr = arr - (arr @ axis)[:, None] * axis
    norms = np.linalg.norm(arr, axis=1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    return arr / norms


def _encode_chunk(batch: list[str]) -> list[list[float]]:
    session = _ort_session()
    tok = _tokenizer()
    if session is None or tok is None or not batch:
        return []
    try:
        import numpy as np

        encoded = tok.encode_batch(batch)
        seq = max((len(e.ids) for e in encoded), default=1)
        seq = min(max(seq, 1), MAX_LENGTH)
        rows_ids = []
        rows_mask = []
        for e in encoded:
            ids = list(e.ids)[:seq]
            mask = list(e.attention_mask)[:seq]
            pad = seq - len(ids)
            rows_ids.append(ids + [0] * pad)
            rows_mask.append(mask + [0] * pad)
        input_ids = np.array(rows_ids, dtype=np.int64)
        attention_mask = np.array(rows_mask, dtype=np.int64)
        feeds: dict[str, Any] = {}
        for inp in session.get_inputs():
            name = inp.name
            if "mask" in name.lower():
                feeds[name] = attention_mask
            elif "type" in name.lower():
                feeds[name] = np.zeros_like(input_ids)
            else:
                feeds[name] = input_ids
        outputs = session.run(None, feeds)
        hidden = outputs[0]
        if hidden.ndim == 3:
            pooled = _mean_pool(hidden, attention_mask)
        else:
            pooled = hidden
        pooled = _l2_normalize(np.asarray(pooled, dtype="float32"))
        return [[float(x) for x in row] for row in pooled]
    except Exception:
        return []


def _encode_texts(texts: Sequence[str]) -> list[list[float]]:
    """ORT forward in small batches so a 1.6 GB Hermes box cannot OOM a 256-card dump."""
    batch = [str(t or "") for t in texts]
    if not batch:
        return []
    out: list[list[float]] = []
    for i in range(0, len(batch), ENCODE_BATCH):
        chunk = _encode_chunk(batch[i : i + ENCODE_BATCH])
        if len(chunk) != len(batch[i : i + ENCODE_BATCH]):
            return []
        out.extend(chunk)
    return out


def _passage_text(rec: BlockRecord) -> str:
    bits = [
        str(rec.item_type or "").strip(),
        str(rec.entity or "").strip(),
        str(rec.body or "").strip(),
    ]
    return " ".join(b for b in bits if b)


def _project_off(vec: Sequence[float], mean_dir: Sequence[float] | None) -> list[float]:
    """Drop the component along ``mean_dir`` when the widths match.

    A width mismatch leaves the vector unchanged so a stale axis cannot zero
    every score.
    """
    coords = [float(value) for value in vec]
    hat = _unit_direction(mean_dir)
    if hat is None or len(coords) != len(hat):
        return coords
    dot = sum(coords[i] * hat[i] for i in range(len(hat)))
    return [coords[i] - dot * hat[i] for i in range(len(hat))]


def _cosine(
    a: Sequence[float],
    b: Sequence[float],
    *,
    mean_dir: Sequence[float] | None = None,
) -> float:
    """Cosine after an optional cone projection so shared model bias is not a match.

    ``mean_dir`` defaults to off. Rerank and scale-row scoring keep raw cosine
    until a caller opts in.
    """
    if mean_dir is not None:
        a = _project_off(a, mean_dir)
        b = _project_off(b, mean_dir)
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = sum(float(a[i]) * float(b[i]) for i in range(n))
    na = sum(float(a[i]) * float(a[i]) for i in range(n)) ** 0.5
    nb = sum(float(b[i]) * float(b[i]) for i in range(n)) ** 0.5
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def rerank_embed(
    query: str,
    records: Sequence[BlockRecord] | None = None,
    k: int = 8,
    *_a,
    shortlist: bool = False,
    **_k,
) -> list | str:
    """Cosine-rerank from the 01:00 cache so a guidance miss does not re-encode the pool.

    A global top-k can miss this pool, and encoding those cards again blows the
    prefetch timeout even though embed-cache.json already holds the vectors.
    Live encoding remains only when the pool itself has fewer than CACHE_MIN_ENTRIES
    cached hits. COSINE_FLOOR is a prefilter. Gap-based pruning keeps rank separation
    unless ``shortlist`` is set, because BGE needs neighbouring cosine scores that
    gap pruning would otherwise collapse to rank 1.
    """
    q = str(query or "").strip()
    live = list(records or [])
    if _k.get("live") is not None and not live:
        live = list(_k["live"] or [])
    if _k.get("shortlist"):
        shortlist = True
    if not q or not live:
        return []
    if classify_daily_id(q) or classify_weekly_id(q) or q.startswith("mem-"):
        return []
    try:
        # Build a lookup from block_id -> BlockRecord
        rec_by_id: dict[str, BlockRecord] = {}
        for rec in live:
            if rec.block_id:
                rec_by_id[rec.block_id] = rec

        cap = max(1, int(k))

        # 1) Encode query only
        qv_list = _encode_texts([q])
        if (os.environ.get("MYMEMORY_EMBED_UNLOAD") or "").strip() == "1":
            _drop_session()
        if not qv_list or not qv_list[0]:
            return []
        qv = qv_list[0]

        # 2) Search the pre-computed embedding cache
        cache_hits = embed_cache.search_cache(qv, k=cap * 2)
        matched: list[tuple[float, BlockRecord]] = []
        for block_id, score, _entry in cache_hits:
            rec = rec_by_id.get(block_id)
            if rec is not None:
                matched.append((score, rec))

        # 3) Score this pool from the cache. Global top-k often is not these cards.
        if len(matched) < CACHE_MIN_ENTRIES:
            cache = embed_cache.load_cache()
            pooled: list[tuple[float, BlockRecord]] = []
            for rec in live:
                vec = (cache.get(rec.block_id) or {}).get("embedding") or []
                if not vec:
                    continue
                score = _cosine(qv, vec)
                if score >= COSINE_FLOOR:
                    pooled.append((score, rec))
            if len(pooled) >= CACHE_MIN_ENTRIES:
                matched = pooled

        # 4) Fall back to runtime encoding only when this pool's cache is sparse
        if len(matched) < CACHE_MIN_ENTRIES:
            ordered = sorted(live, key=lambda r: str(r.day or ""), reverse=True)
            try:
                pool_cap = int(os.environ.get("MYMEMORY_EMBED_CANDIDATE_CAP") or CANDIDATE_CAP)
            except ValueError:
                pool_cap = CANDIDATE_CAP
            pool = ordered[: max(1, pool_cap)]
            passages = [_passage_text(rec) for rec in pool]
            vectors = _encode_texts([q, *passages])
            if (os.environ.get("MYMEMORY_EMBED_UNLOAD") or "").strip() == "1":
                _drop_session()
            if len(vectors) != 1 + len(pool) or not vectors[0]:
                return []
            qv = vectors[0]
            matched = []
            for rec, vec in zip(pool, vectors[1:]):
                score = _cosine(qv, vec)
                if score >= COSINE_FLOOR:
                    matched.append((score, rec))

        matched.sort(key=lambda row: row[0], reverse=True)

        # Gap-based pruning stays on for guidance. Normal recall asks for a
        # shortlist so the pairwise reranker can still see close cosine scores.
        if shortlist:
            top = matched[:cap]
        elif len(matched) >= 2 and (matched[0][0] - matched[1][0]) < COSINE_GAP:
            top = matched[:1]
        else:
            top1 = matched[0][0] if matched else 0.0
            top = []
            for row in matched:
                if len(top) >= cap:
                    break
                top.append(row)
                if top1 - row[0] >= COSINE_GAP:
                    break
        if not top:
            return []
        lines = [f"## Memory / recall  channel=embed  q={q}"]
        for rank, (score, rec) in enumerate(top, start=1):
            snippet = one_line(rec.body, 100)
            lines.append(
                f"- rank={rank}  cosine={score:.2f}  {rec.block_id}  "
                f"{rec.day} {iso_week(rec.day)}"
            )
            lines.append(f"  entity: {rec.entity}")
            lines.append(f"  one-line: {snippet}")
        return "\n".join(lines)
    except Exception:
        return []


_RERANK_SESSION: Any = None
_RERANK_TOKENIZER: Any = None
_RERANK_INPUTS: set[str] | None = None
_RERANK_MAX_LENGTH = 256
_RERANK_BATCH = 8


class GuidanceRerankError(RuntimeError):
    """The installed pairwise reranker could not score this shortlist.

    The explicit guidance tool fails open on this error. A missing asset and a
    logit that does not line up with the batch are different statuses, so a
    cold host is not reported as a rejected card.
    """

    def __init__(self, status: str, message: str) -> None:
        super().__init__(message)
        self.status = status


def reset_guidance_reranker() -> None:
    """Drop a cached session so a test cannot reuse another test's fake model.

    The live process keeps the session. Tests share the interpreter, and a
    leftover session would hide a missing-file failure.
    """
    global _RERANK_SESSION, _RERANK_TOKENIZER, _RERANK_INPUTS
    _RERANK_SESSION = None
    _RERANK_TOKENIZER = None
    _RERANK_INPUTS = None


def bge_reranker_dir() -> Path:
    """Point at the reranker already installed for this host, not a new download.

    A second model family would blow the memory budget that the 1.1 GB asset
    was chosen to fit.
    """
    env = (os.environ.get("MYMEMORY_BGE_RERANKER") or "").strip()
    if env:
        return Path(env)
    return Path.home() / ".cache" / "mymemory" / "bge-reranker-v2-m3"


def _load_guidance_reranker() -> tuple[Any, Any, set[str]]:
    """Load the BGE ONNX session once so a task turn does not reread the weights.

    Import and first inference are the slow part. Later cards in the same
    process must reuse this session.
    """
    global _RERANK_SESSION, _RERANK_TOKENIZER, _RERANK_INPUTS
    if (
        _RERANK_SESSION is not None
        and _RERANK_TOKENIZER is not None
        and _RERANK_INPUTS is not None
    ):
        return _RERANK_TOKENIZER, _RERANK_SESSION, _RERANK_INPUTS
    root = bge_reranker_dir()
    model = root / "model.onnx"
    tokenizer = root / "tokenizer.json"
    if not model.is_file() or not tokenizer.is_file():
        raise GuidanceRerankError("unavailable", "reranker files missing")
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as exc:
        raise GuidanceRerankError("unavailable", "reranker runtime missing") from exc
    try:
        tok = Tokenizer.from_file(str(tokenizer))
        tok.enable_truncation(max_length=_RERANK_MAX_LENGTH)
        tok.enable_padding(length=_RERANK_MAX_LENGTH)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        session = ort.InferenceSession(
            str(model),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
    except GuidanceRerankError:
        raise
    except Exception as exc:
        raise GuidanceRerankError("unavailable", "reranker failed to load") from exc
    names = {item.name for item in session.get_inputs()}
    _RERANK_TOKENIZER = tok
    _RERANK_SESSION = session
    _RERANK_INPUTS = names
    return tok, session, names


def score_guidance_pairs(
    pairs: Sequence[tuple[str, str]],
    *,
    batch_size: int = _RERANK_BATCH,
) -> list[float]:
    """Score query/card pairs with the installed reranker and return one logit each.

    Embedding cosine cannot read a compatibility note beside the card. This
    scorer only orders applicability. It does not decide whether the agent
    should follow the card, and it does not download weights.
    """
    rows = [(str(query or ""), str(doc or "")) for query, doc in pairs]
    if not rows:
        return []
    tok, session, names = _load_guidance_reranker()
    import numpy as np

    width = max(1, int(batch_size))
    scores: list[float] = []
    for start in range(0, len(rows), width):
        chunk = rows[start : start + width]
        try:
            encoded = tok.encode_batch(chunk)
            feeds: dict[str, Any] = {}
            if "input_ids" in names:
                feeds["input_ids"] = np.asarray([row.ids for row in encoded], dtype=np.int64)
            if "attention_mask" in names:
                feeds["attention_mask"] = np.asarray(
                    [row.attention_mask for row in encoded], dtype=np.int64
                )
            if "token_type_ids" in names:
                feeds["token_type_ids"] = np.asarray(
                    [row.type_ids for row in encoded], dtype=np.int64
                )
            logits = session.run(None, feeds)[0]
            flat = [float(np.ravel(row)[0]) for row in logits]
        except Exception as exc:
            raise GuidanceRerankError("malformed", "reranker output could not be read") from exc
        if len(flat) != len(chunk) or not all(map(np.isfinite, flat)):
            raise GuidanceRerankError("malformed", "reranker logit count did not match the batch")
        scores.extend(flat)
    if len(scores) != len(rows):
        raise GuidanceRerankError("malformed", "reranker logit count did not match the shortlist")
    return scores


def export_gte_int8(dest: Path | None = None) -> Path:
    """Mac-only: download GTE, write QInt8 ONNX + tokenizer next to it.

    Optimum cannot export Alibaba ``new`` architecture; torch.onnx + ORT
    dynamic QInt8 is the path that actually produces a Hermes-loadable file.
    """
    import torch
    from onnxruntime.quantization import QuantType, quantize_dynamic
    from sentence_transformers import SentenceTransformer

    cache = dest or _cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    st_model = SentenceTransformer(
        DEFAULT_MODEL, trust_remote_code=True, device="cpu"
    )
    save_tok = getattr(st_model, "tokenizer", None)
    if save_tok is not None:
        save_tok.save_pretrained(cache)
    else:
        raise RuntimeError("GTE tokenizer missing; cannot export ONNX")
    inner = st_model[0].auto_model
    inner.to("cpu")
    inner.eval()

    class _Hidden(torch.nn.Module):
        def __init__(self, core):
            super().__init__()
            self.core = core

        def forward(self, input_ids, attention_mask):
            out = self.core(input_ids=input_ids, attention_mask=attention_mask)
            return out.last_hidden_state

    wrapped = _Hidden(inner)
    dummy_ids = save_tok(
        "hello world for onnx export",
        return_tensors="pt",
        padding="max_length",
        truncation=True,
        max_length=MAX_LENGTH,
    )
    input_ids = dummy_ids["input_ids"].cpu()
    attention_mask = dummy_ids["attention_mask"].cpu()
    fp32 = cache / "model_fp32.onnx"
    torch.onnx.export(
        wrapped,
        (input_ids, attention_mask),
        str(fp32),
        input_names=["input_ids", "attention_mask"],
        output_names=["last_hidden_state"],
        dynamic_axes={
            "input_ids": {0: "batch", 1: "seq"},
            "attention_mask": {0: "batch", 1: "seq"},
            "last_hidden_state": {0: "batch", 1: "seq"},
        },
        opset_version=17,
        dynamo=False,
    )
    dest_int8 = cache / "model_int8.onnx"
    quantize_dynamic(str(fp32), str(dest_int8), weight_type=QuantType.QInt8)
    if dest_int8.is_file():
        return dest_int8
    raise FileNotFoundError(f"int8 ONNX was not written under {cache}")
