"""Real bilingual semantic EmbeddingProvider: OpenAI-compatible /v1/embeddings + Local ONNX dual backend with explicit degradation."""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import urlsplit

import httpx
import numpy as np
from openai import OpenAI

_LOG = logging.getLogger(__name__)
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ASCII_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def _ascii_word_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    start = -1
    for idx, ch in enumerate(text):
        if ch in _ASCII_WORD_CHARS:
            if start < 0:
                start = idx
        elif start >= 0:
            if idx - start >= 2:
                tokens.append(text[start:idx])
            start = -1
    if start >= 0 and len(text) - start >= 2:
        tokens.append(text[start:])
    return tokens


# Lightweight semantic synonym anchors bridging common Chinese/English workplace paraphrases
SEMANTIC_CONCEPT_CLUSTERS: list[tuple[str, tuple[str, ...]]] = [
    ("cluster_report", ("周报", "总结", "汇报", "复盘", "小结", "进展", "简报", "礼拜五", "周五", "weekly", "summary")),
    ("cluster_code_ops", ("代码", "脚本", "单测", "单元测试", "测试", "报错", "修复", "bug", "运行", "执行", "扫描", "统计", "开发", "数据库")),
    ("cluster_legal", ("合同", "法务", "协议", "条款", "违约", "合规", "审查", "甲方", "乙方", "法务风险", "签约")),
    ("cluster_search", ("检索", "查找", "调研", "搜索", "资料", "文档", "网页", "盘点", "翻一下")),
    ("cluster_finance", ("转账", "打款", "付款", "报销", "资金", "扣款", "账单", "预算")),
    ("cluster_style", ("格式", "三段式", "四段式", "五段式", "排版", "简短", "精简", "模板", "语气", "表情")),
]


def semantic_cluster_ids(text: str) -> list[str]:
    cleaned = " ".join(text.lower().split())
    return [
        cluster_id for cluster_id, keywords in SEMANTIC_CONCEPT_CLUSTERS
        if any(keyword in cleaned for keyword in keywords)
    ]


class HybridEmbeddingProvider:
    """Dual bilingual semantic embedding provider:
    1. OpenAI-compatible `/v1/embeddings` when `OPENAI_EMBEDDING_MODEL` is configured;
    2. Local ONNX bilingual encoder when `local_onnx_path` / `HUMAN_AGENT_LOCAL_ENCODER` is configured;
    3. Explicit, observable degraded lexical-hash fallback when neither real semantic backend is available.
    """

    def __init__(
        self,
        embedding_model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        dim: int = 512,
        *,
        local_onnx_path: str | Path | None = None,
    ) -> None:
        self._embed_model = (
            embedding_model if embedding_model is not None else os.getenv("OPENAI_EMBEDDING_MODEL", "")
        ).strip()
        raw_base_url = (
            base_url
            if base_url is not None
            else (
                os.getenv("OPENAI_EMBEDDING_BASE_URL", "").strip()
                or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
            )
        )
        self._base_url = raw_base_url.rstrip("/")
        raw_api_key = (
            api_key
            if api_key is not None
            else (
                os.getenv("OPENAI_EMBEDDING_API_KEY", "").strip()
                or os.getenv("OPENAI_API_KEY", "")
            )
        )
        self._api_key = raw_api_key.strip()
        if not self._api_key and self._embed_model and urlsplit(self._base_url).hostname in _LOOPBACK_HOSTS:
            self._api_key = "local"
        self._dim = dim
        self._hash_dim = dim
        self._fallback_count = 0
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0
        self._last_error = ""
        self._degraded_reason = ""
        self._client: OpenAI | None = None
        self._local_onnx: Any = None
        self._local_onnx_model_name = ""
        self._cache_lock = threading.Lock()
        self._cache: OrderedDict[str, bytes] = OrderedDict()
        self._cache_limit = 2048

        if self._embed_model and self._api_key:
            self._client = OpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                max_retries=0,
                http_client=httpx.Client(trust_env=False, timeout=10.0),
            )

        raw_onnx = (
            str(local_onnx_path).strip()
            if local_onnx_path is not None
            else os.getenv("HUMAN_AGENT_LOCAL_ENCODER", "").strip()
        )
        if raw_onnx:
            try:
                from ..local_onnx import LocalOnnx
                model_path = Path(raw_onnx).expanduser()
                self._local_onnx = LocalOnnx(model_path)
                shape = self._local_onnx.session.get_outputs()[0].shape
                if len(shape) == 3 and isinstance(shape[2], int) and self._client is None:
                    self._dim = shape[2]
                self._local_onnx_model_name = model_path.parent.name or model_path.name
            except Exception as exc:
                self._last_error = f"{type(exc).__name__}"
                self._degraded_reason = f"local_onnx_load_failed:{type(exc).__name__}"
                _LOG.warning(
                    "Local ONNX semantic embedder failed to initialize (%s); check HUMAN_AGENT_LOCAL_ENCODER",
                    type(exc).__name__,
                )

        if self._client is None and self._local_onnx is None:
            if not self._degraded_reason:
                self._degraded_reason = "no_semantic_backend_configured"
            _LOG.info(
                "Semantic embedding running in explicit degraded lexical-hash mode (%s); "
                "configure OPENAI_EMBEDDING_MODEL or HUMAN_AGENT_LOCAL_ENCODER for real bilingual vectors.",
                self._degraded_reason,
            )

    @property
    def dimension(self) -> int:
        return self._dim

    @property
    def is_semantic(self) -> bool:
        return self._client is not None or self._local_onnx is not None

    def status(self) -> dict[str, Any]:
        """Read-only embedding backend health summary (never exposes API keys)."""
        if self._client is not None:
            backend = "remote"
            provider_kind = "openai_compat"
            model = self._embed_model
            endpoint = self._base_url
            degraded = self._fallback_count > 0 and bool(self._last_error)
        elif self._local_onnx is not None:
            backend = "local_onnx"
            provider_kind = "local_onnx"
            model = self._local_onnx_model_name or "local-onnx"
            endpoint = "local-onnx"
            degraded = self._fallback_count > 0 and bool(self._last_error)
        else:
            backend = "hash_fallback"
            provider_kind = "degraded_hash"
            model = "degraded-hash-512"
            endpoint = "local"
            degraded = True
        return {
            "backend": backend,
            "provider_kind": provider_kind,
            "is_semantic": self.is_semantic,
            "degraded": degraded,
            "degraded_reason": self._degraded_reason if degraded else "",
            "model": model,
            "dimension": self._dim,
            "base_url": endpoint,
            "fallback_count": self._fallback_count,
            "last_error": self._last_error,
        }

    def _cache_key(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> bytes | None:
        with self._cache_lock:
            blob = self._cache.get(key)
            if blob is not None:
                self._cache.move_to_end(key)
            return blob

    def _cache_put(self, key: str, blob: bytes) -> None:
        with self._cache_lock:
            self._cache[key] = blob
            self._cache.move_to_end(key)
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)

    def _remote_circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    def _record_remote_success(self) -> None:
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

    def _record_remote_failure(self, exc: Exception, *, prefix: str) -> None:
        self._fallback_count += 1
        self._consecutive_failures += 1
        self._last_error = f"{type(exc).__name__}"
        self._degraded_reason = f"{prefix}:{type(exc).__name__}"
        if self._consecutive_failures >= 2:
            self._circuit_open_until = time.monotonic() + 60.0

    def _fallback_embed_one(self, text: str, key: str | None = None) -> bytes:
        if self._local_onnx is not None:
            try:
                from ..local_onnx import pool_embedding
                vec = pool_embedding(*self._local_onnx.infer([text]))
                blob = vec.astype(np.float32, copy=False).tobytes()
                if key:
                    self._cache_put(key, blob)
                return blob
            except Exception as exc:
                self._fallback_count += 1
                self._last_error = f"{type(exc).__name__}"
                self._degraded_reason = f"local_onnx_infer_failed:{type(exc).__name__}"
                _LOG.warning(
                    "Local ONNX embedding failed (%s); falling back to explicit degraded hash vector",
                    type(exc).__name__,
                )
        return self._local_semantic_vec(text).tobytes()

    def embed_one(self, text: str) -> bytes:
        key = self._cache_key(text)
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        if self._client is not None and not self._remote_circuit_open():
            try:
                resp = self._client.embeddings.create(model=self._embed_model, input=text)
                vec = np.asarray(resp.data[0].embedding, dtype=np.float32)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    vec = vec / norm
                if vec.size > 0:
                    self._dim = int(vec.size)
                self._record_remote_success()
                blob = vec.tobytes()
                self._cache_put(key, blob)
                return blob
            except Exception as exc:
                self._record_remote_failure(exc, prefix="remote_embedding_failed")
                _LOG.warning(
                    "Remote embedding request failed (%s); falling back to %s",
                    type(exc).__name__,
                    "local ONNX" if self._local_onnx is not None else "explicit degraded hash vector",
                )
        return self._fallback_embed_one(text, key=key)

    def embed_many(self, texts: list[str]) -> list[bytes]:
        if not texts:
            return []
        keys = [self._cache_key(t) for t in texts]
        results: dict[str, bytes] = {}
        missing_texts: list[str] = []
        missing_keys: list[str] = []
        seen_missing: set[str] = set()
        for text, key in zip(texts, keys):
            cached = self._cache_get(key)
            if cached is not None:
                results[key] = cached
            elif key not in seen_missing:
                seen_missing.add(key)
                missing_texts.append(text)
                missing_keys.append(key)

        if missing_texts and self._client is not None and not self._remote_circuit_open():
            chunk_size = 32
            for start in range(0, len(missing_texts), chunk_size):
                if self._remote_circuit_open():
                    break
                chunk_t = missing_texts[start : start + chunk_size]
                chunk_k = missing_keys[start : start + chunk_size]
                try:
                    resp = self._client.embeddings.create(model=self._embed_model, input=chunk_t)
                    ordered = sorted(resp.data, key=lambda item: item.index)
                    if len(ordered) == len(chunk_t):
                        self._record_remote_success()
                        for key, item in zip(chunk_k, ordered):
                            vec = np.asarray(item.embedding, dtype=np.float32)
                            norm = float(np.linalg.norm(vec))
                            if norm > 0:
                                vec = vec / norm
                            if vec.size > 0:
                                self._dim = int(vec.size)
                            blob = vec.tobytes()
                            results[key] = blob
                            self._cache_put(key, blob)
                except Exception as exc:
                    self._record_remote_failure(exc, prefix="remote_batch_embedding_failed")
                    _LOG.warning("Remote batch embedding failed (%s); degrading batch without per-item retry storm", type(exc).__name__)
                    break

        return [results[key] if key in results else self._fallback_embed_one(text, key=key) for text, key in zip(texts, keys)]

    def similarity_scores(self, query_blob: bytes, candidate_blobs: list[bytes]) -> list[float]:
        if not candidate_blobs or not query_blob:
            return []
        q = np.frombuffer(query_blob, dtype=np.float32)
        if q.size == 0:
            return [0.0] * len(candidate_blobs)

        out: list[float] = []
        for blob in candidate_blobs:
            c = np.frombuffer(blob, dtype=np.float32)
            if c.size == q.size:
                out.append(float(np.dot(q, c)))
            else:
                out.append(0.0)
        return out

    def _local_semantic_vec(self, text: str) -> np.ndarray:
        vec = np.zeros(self._hash_dim, dtype=np.float32)
        cleaned = " ".join(text.lower().split())
        if not cleaned:
            return vec

        for cluster_id in semantic_cluster_ids(cleaned):
            idx = self._hash_idx(f"sem::{cluster_id}")
            vec[idx] += 5.2

        compact = "".join(ch for ch in cleaned if not ch.isspace())
        for n in (2, 3):
            for i in range(max(0, len(compact) - n + 1)):
                gram = compact[i : i + n]
                idx = self._hash_idx(gram)
                sign = 1.0 if (hashlib.md5(gram.encode("utf-8")).digest()[0] & 1) == 0 else -1.0
                vec[idx] += sign * (1.0 if n == 2 else 1.25)

        for word in _ascii_word_tokens(cleaned):
            idx = self._hash_idx(f"w::{word}")
            vec[idx] += 1.8

        norm = float(np.linalg.norm(vec))
        if norm > 0:
            vec /= norm
        return vec

    def _hash_idx(self, token: str) -> int:
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest()
        return int.from_bytes(digest, "little") % self._hash_dim
