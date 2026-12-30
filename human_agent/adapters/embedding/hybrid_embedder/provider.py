"""Real bilingual semantic EmbeddingProvider: OpenAI-compatible /v1/embeddings + Local ONNX dual backend with explicit degradation."""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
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
        self._fallback_count = 0
        self._last_error = ""
        self._degraded_reason = ""
        self._client: OpenAI | None = None
        self._local_onnx: Any = None
        self._local_onnx_model_name = ""

        if self._embed_model and self._api_key:
            self._client = OpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                http_client=httpx.Client(trust_env=False, timeout=15.0),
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

    def embed_one(self, text: str) -> bytes:
        if self._client is not None:
            try:
                resp = self._client.embeddings.create(model=self._embed_model, input=text)
                vec = np.asarray(resp.data[0].embedding, dtype=np.float32)
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    vec = vec / norm
                if vec.size > 0:
                    self._dim = int(vec.size)
                return vec.tobytes()
            except Exception as exc:
                self._fallback_count += 1
                self._last_error = f"{type(exc).__name__}"
                self._degraded_reason = f"remote_embedding_failed:{type(exc).__name__}"
                _LOG.warning(
                    "Remote embedding request failed (%s); falling back to %s",
                    type(exc).__name__,
                    "local ONNX" if self._local_onnx is not None else "explicit degraded hash vector",
                )
        if self._local_onnx is not None:
            try:
                from ..local_onnx import pool_embedding
                vec = pool_embedding(*self._local_onnx.infer([text]))
                return vec.astype(np.float32, copy=False).tobytes()
            except Exception as exc:
                self._fallback_count += 1
                self._last_error = f"{type(exc).__name__}"
                self._degraded_reason = f"local_onnx_infer_failed:{type(exc).__name__}"
                _LOG.warning(
                    "Local ONNX embedding failed (%s); falling back to explicit degraded hash vector",
                    type(exc).__name__,
                )
        return self._local_semantic_vec(text).tobytes()

    def embed_many(self, texts: list[str]) -> list[bytes]:
        if not texts:
            return []
        if self._client is not None:
            try:
                resp = self._client.embeddings.create(model=self._embed_model, input=texts)
                ordered = sorted(resp.data, key=lambda item: item.index)
                out: list[bytes] = []
                for item in ordered:
                    vec = np.asarray(item.embedding, dtype=np.float32)
                    norm = float(np.linalg.norm(vec))
                    if norm > 0:
                        vec = vec / norm
                    if vec.size > 0:
                        self._dim = int(vec.size)
                    out.append(vec.tobytes())
                if len(out) == len(texts):
                    return out
            except Exception as exc:
                self._fallback_count += 1
                self._last_error = f"{type(exc).__name__}"
                self._degraded_reason = f"remote_batch_embedding_failed:{type(exc).__name__}"
                _LOG.warning("Remote batch embedding failed (%s); falling back per item", type(exc).__name__)
        return [self.embed_one(t) for t in texts]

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
        vec = np.zeros(self._dim, dtype=np.float32)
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
        return int.from_bytes(digest, "little") % self._dim
