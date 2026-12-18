#!/usr/bin/env python3
"""Compare retrieval stages on fixed synthetic data, never on workspace memories.

Run with no flags for SQLite FTS5 and FTS5 + the local feature hash. For a
frozen CPU comparison, supply --encoder and/or --reranker with local ONNX
files, each beside its tokenizer.json. Only these flags need onnxruntime and
tokenizers. No downloading, remote inference, training or persistent index.

Tested model layouts (use the ONNX export appropriate for your CPU):
  sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2, e8f8c211
  cross-encoder/mmarco-mMiniLMv2-L12-H384-v1, 1427fd65
The former returns token embeddings for masked mean pooling, the latter one
logit per query-document pair. --runtime adds a second report using the full
memory engine. Neither report measures task completion.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
import statistics
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from time import perf_counter

import numpy as np

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from human_agent.adapters.embedding import LocalEncoder, LocalOnnx, pool_embedding
from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.contracts import cjk_fts_tokens, estimate_text_tokens
from human_agent.ports import EmbeddingProvider

# All records are synthetic and visible to the same reader. Similar project
# names, past incidents and literal identifiers are intentional distractors.
DOCUMENTS = {
    "frame": "蓝杉升级后 iframe 白屏，放行 CSP 的 frame-src 后预览恢复。",
    "assets": "青松升级后预览空白，补发缺少的静态资源后恢复。",
    "font": "蓝杉预览中的中文成了方块，部署字体包后恢复。",
    "login": "登录后反复跳回身份验证页，修复 Cookie 的 SameSite 配置。",
    "token": "更新接口的过期令牌，解决命令行下载返回 401 的故障。",
    "retry": "账单重复扣款是请求重试导致，结算前按订单号做幂等校验。",
    "refund": "支付渠道的退款到账时限从七天缩短为三天。",
    "invoice": "报销时需要附上发票原件和出差审批单。",
    "dns": "内网域名解析异常，修正 VPN 的分域 DNS 策略后恢复。",
    "cert": "浏览器提示连接不安全，续签已到期的站点证书。",
    "calendar": "Calendar reminders fired an hour early after daylight saving time changed.",
    "meeting": "会议室预订冲突时按组织者所在楼层推荐空闲房间。",
    "clock": "夜间备份提前启动，修复调度器的 UTC 时区设置。",
    "disk": "磁盘空间耗尽，清理旧的构建缓存后流水线恢复。",
    "cache": "网页仍然展示改版前的图片，刷新 CDN 缓存后生效。",
    "csv": "为导出的 CSV 写入 UTF-8 BOM，修复 Excel 打开后汉字乱码。",
    "pdf": "导出 PDF 后表格最后一列被裁掉，改成横向纸张。",
    "sync": "Offline edits were lost when reconnecting. Persist the local queue before sync.",
    "notify": "只在连续两次发布失败后通知值班同事，首次故障静默。",
    "report": "蓝杉周报的首段先列风险，再写进展和后续计划。",
    "release": "青松发布简报先写上线时间，再列风险。",
    "cancel": "取消订阅后保留当前付费周期，到期停止自动续费。",
    "restore": "用上周的快照还原误删的资料，事务日志补齐最近变更。",
    "timeout": "上传视频返回 504，调整反向代理的读取超时。",
    "attachment": "附件超过 25 MB 会退信，改为分享只读链接。",
    "volume": "容器重建后数据库变空，挂载持久卷保留数据。",
    "printer": "双面打印时背页方向颠倒，改成长边翻页。",
    "calendar_share": "共享日历没有编辑权限，请所有者重新授权。",
    "battery": "笔记本待机耗电快，关闭后台轮询以延长续航。",
    "scroll": "列表加载更多后跳回顶部，保留滚动位置。",
}

# The key identifies the single relevant document, never supplied to a model.
QUERIES = {
    "frame": "蓝杉升级后预览空白，上回怎么处理的？",
    "login": "刚输完密码又让我重新登录，怎么一直转圈？",
    "retry": "同一笔钱被收了两遍，怎样防止再次发生？",
    "invoice": "出差回来申请垫付款要交哪些凭据？",
    "dns": "连上公司网络后只能通过 IP 访问内部网站。",
    "cert": "浏览器提示连接不安全时更换了什么？",
    "calendar": "夏令时切换后日程提醒为什么早了一小时？",
    "disk": "编译机器没有剩余容量了，之前删了什么？",
    "cache": "新版上线后大家看到的还是旧图。",
    "csv": "Excel 打开 CSV 汉字乱码，编码怎么设？",
    "sync": "断网期间的修改在恢复联网后全没了。",
    "notify": "部署第一次没成功就要叫醒值班的人吗？",
    "report": "蓝杉每周的总结开头先交代什么？",
    "restore": "不小心移除了文档，如何找回最新版本？",
    "timeout": "上传视频返回 504 应该查哪一层？",
    "volume": "服务重新创建以后存的表全丢了，怎样让数据留下来？",
}
LIMIT = 10
Scorer = Callable[[str, list[str]], list[float]]


def rank_case(expected: str, query: str, pool: list[str], rerank: Scorer | None) -> dict:
    ranked = pool
    if pool and rerank:
        scores = np.asarray(rerank(query, [DOCUMENTS[key] for key in pool]))
        if scores.shape != (len(pool),) or not np.isfinite(scores).all():
            raise ValueError("Expected one finite reranker score per candidate")
        ranked = [pool[i] for i in sorted(range(len(pool)), key=scores.__getitem__, reverse=True)]
    top4 = ranked[:4]
    outcome = "hit" if expected in top4 else "ranking_miss" if expected in pool else "candidate_miss"
    return {"candidates": pool, "top4": top4, "outcome": outcome}


def paired_change(before: dict, after: dict) -> dict:
    wins = [key for key in before if before[key]["outcome"] != "hit" and after[key]["outcome"] == "hit"]
    losses = [key for key in before if before[key]["outcome"] == "hit" and after[key]["outcome"] != "hit"]
    return {"gained": wins, "lost": losses, "top4_delta_pp": round(100 * (len(wins) - len(losses)) / len(before), 2)}


def measure(db: sqlite3.Connection, provider: EmbeddingProvider | None, rerank: Scorer | None, repeats: int) -> dict:
    start = perf_counter()
    blobs = [provider.embed_one(text) for text in DOCUMENTS.values()] if provider else []
    index_ms = (perf_counter() - start) * 1000

    def retrieve(query: str) -> list[str]:
        match = " OR ".join(f'"{term}"' for term in dict.fromkeys(cjk_fts_tokens(query)))
        rows = db.execute("SELECT key FROM docs WHERE docs MATCH ? ORDER BY rank, key LIMIT ?", (match, LIMIT))
        lexical = [row[0] for row in rows]
        if not provider:
            return lexical
        scores = provider.similarity_scores(provider.embed_one(query), blobs)
        vector = sorted(zip(DOCUMENTS, scores, strict=True), key=lambda item: -item[1])
        # Equal weight reciprocal rank fusion. Hold both depths and the final
        # budget fixed across encoders; discard nonpositive similarities.
        fused = {}
        for ranking in (lexical, [key for key, score in vector[:LIMIT] if score > 0]):
            for rank, key in enumerate(ranking, 1):
                fused[key] = fused.get(key, 0.0) + 1 / (20 + rank)
        return sorted(fused, key=fused.get, reverse=True)[:LIMIT]

    cases = {}
    times = []
    for repeat in range(repeats):
        for key, query in QUERIES.items():
            start = perf_counter()
            result = rank_case(key, query, retrieve(query), rerank)
            times.append((perf_counter() - start) * 1000)
            if repeat and cases[key] != result:
                raise RuntimeError(f"Unstable ranking for {key} across repeats")
            cases[key] = result
    times.sort()
    hits = sum(case["outcome"] == "hit" for case in cases.values())
    misses = sum(case["outcome"] == "candidate_miss" for case in cases.values())
    irrelevant = sum(estimate_text_tokens(DOCUMENTS[doc]) for key, case in cases.items()
                     for doc in case["top4"] if doc != key)
    return {
        "candidate_hits": len(cases) - misses, "candidate_misses": misses,
        "top4_hits": hits, "ranking_misses": len(cases) - misses - hits,
        "candidate_hit_rate": (len(cases) - misses) / len(cases), "top4_hit_rate": hits / len(cases),
        "mean_irrelevant_tokens_estimate": round(irrelevant / len(cases), 2),
        "latency_samples": len(times), "p50_ms": round(times[math.ceil(len(times) * .50) - 1], 4),
        "p95_ms": round(times[math.ceil(len(times) * .95) - 1], 4),
        "vector_index_ms": round(index_ms, 3), "vector_bytes": sum(map(len, blobs)),
        "dimension": provider.dimension if provider else None, "cases": cases,
    }


def measure_engine(encoder: EmbeddingProvider | None) -> dict:
    """End-to-end HCME comparison with the same input and its usual four-episode limit."""
    with closing(SQLiteMemoryStore(":memory:")) as store:
        engine = HippocampalMemoryEngine(
            store, HybridEmbeddingProvider(embedding_model="", api_key=""), semantic_embedder=encoder,
        )
        for key, text in DOCUMENTS.items():
            engine.ingest_episode(session_id="history", topic_id=key, user_text=text, assistant_text="已记录。",
                                  episode_id=key)
        times, top4 = [], {}
        for key, query in QUERIES.items():
            context = engine.assemble_context(session_id="eval", topic_id=f"query-{key}", query=query)
            top4[key] = [ep.episode_id for ep in context.recent_episodes]
            times.append(context.assembly_ms)
        return {
            "top4_hits": sum(key in hits for key, hits in top4.items()), "top4": top4,
            "first_query_ms": round(times[0], 3), "warm_median_ms": round(statistics.median(times[1:]), 3),
            "warm_max_ms": round(max(times[1:]), 3),
        }


def evaluate(
    *, encoder: Path | None = None, reranker: Path | None = None, repeats: int = 3, runtime: bool = False,
) -> dict:
    if repeats < 1:
        raise ValueError("repeats must be positive")
    models = {name: LocalOnnx(path) for name, path in (("encoder", encoder), ("reranker", reranker)) if path}
    providers = {"lexical": None, "lexical_hash": HybridEmbeddingProvider(embedding_model="", api_key="", base_url="")}
    if encoder:
        providers["lexical_semantic"] = LocalEncoder(models["encoder"])

    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(key UNINDEXED, body)")
        db.executemany("INSERT INTO docs VALUES (?, ?)", [
            (key, " ".join(cjk_fts_tokens(text))) for key, text in DOCUMENTS.items()
        ])
        runs = {}
        for name, provider in providers.items():
            runs[name] = measure(db, provider, None, repeats)
            if reranker and provider:
                runs[name + "_reranked"] = measure(db, provider, models["reranker"].score_pairs, repeats)
                runs[name + "_reranked"]["vs_before_reranking"] = paired_change(
                    runs[name]["cases"], runs[name + "_reranked"]["cases"])
    for run in runs.values():
        run["vs_lexical_hash"] = paired_change(runs["lexical_hash"]["cases"], run["cases"])
    report = {
        "dataset": "synthetic-zh-v1", "queries": len(QUERIES), "documents": len(DOCUMENTS),
        "candidate_limit": LIMIT, "repeats": repeats,
        "models": {key: model.metadata for key, model in models.items()}, "runs": runs,
    }
    if runtime:
        report["runtime"] = {"standard": measure_engine(None)}
        if encoder:
            report["runtime"]["semantic"] = measure_engine(providers["lexical_semantic"])
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--encoder", type=Path, help="local mean-pooling ONNX encoder")
    parser.add_argument("--reranker", type=Path, help="local single-logit ONNX cross encoder")
    parser.add_argument("--repeats", type=int, default=3, help="latency repetitions per query (default 3)")
    parser.add_argument("--runtime", action="store_true", help="also evaluate the complete memory engine")
    parser.add_argument("--output", type=Path, help="write JSON to a file instead of stdout")
    args = parser.parse_args(argv)
    try:
        report = evaluate(encoder=args.encoder, reranker=args.reranker, repeats=args.repeats, runtime=args.runtime)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    raw = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    if args.output:
        args.output.write_text(raw + "\n", encoding="utf-8")
    else:
        print(raw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
