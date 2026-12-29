"""Unit and integration tests for bidirectional A2A collaboration and local peer reputation."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.adapters.a2a import (
    A2AClientAdapter,
    A2AConfigStore,
    A2AServerHandler,
    DiscoveredA2APeer,
    build_agent_card,
    is_allowed_lan_target,
    parse_agent_card,
)
from human_agent.adapters.collaboration import UnifiedPeerCollaboration
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    SECRET_MASK,
    ActionType,
    BrainDecision,
    EventKind,
    NeuralEvent,
    NeuronType,
    PeerProfile,
    PeerReply,
    PeerSkill,
    SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.peers import PeerDirectory


class A2AProtocolAndStoreTests(unittest.TestCase):
    def test_agent_card_roundtrip_and_v1_interfaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = A2AConfigStore(Path(tmp) / "a2a.json")
            cfg = store.update_server_config({
                "enabled": True,
                "name": "法务协同体",
                "description": "提供合同条款只读核对",
                "require_auth": True,
                "capabilities": ["legal", "research"],
            })
            self.assertTrue(cfg.enabled)
            self.assertTrue(cfg.auth_token)
            if os.name == "posix":
                mode = stat.S_IMODE((Path(tmp) / "a2a.json").lstat().st_mode)
                self.assertEqual(mode, 0o600)

            card = build_agent_card(cfg, "http://127.0.0.1:8765")
            parsed = parse_agent_card(card)
            self.assertEqual(parsed.name, "法务协同体")
            self.assertEqual(parsed.rpc_url, "http://127.0.0.1:8765/a2a")
            self.assertTrue(parsed.streaming)
            self.assertEqual([s.id for s in parsed.skills], ["legal", "research"])
            self.assertIn("bearerAuth", card["securitySchemes"])

    def test_store_masks_and_preserves_secrets_and_rejects_bad_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = A2AConfigStore(Path(tmp) / "a2a.json")
            with self.assertRaises(ValueError):
                store.upsert_agent({"url": "file:///etc/passwd"})

            saved = store.upsert_agent({
                "agent_id": "finance-bot",
                "url": "https://finance.example.com/",
                "auth_type": "bearer",
                "auth_secret": "super-secret-token",
            })
            self.assertEqual(saved.to_dict(mask_secrets=True)["auth_secret"], SECRET_MASK)
            self.assertEqual(saved.auth_secret, "super-secret-token")

            # Submitting masked secret keeps original secret intact.
            updated = store.upsert_agent({
                "agent_id": "finance-bot",
                "url": "https://finance.example.com/",
                "auth_type": "bearer",
                "auth_secret": SECRET_MASK,
                "display_name": "财务审核 Agent",
            })
            self.assertEqual(updated.auth_secret, "super-secret-token")
            self.assertEqual(updated.display_name, "财务审核 Agent")

            cleared = store.upsert_agent({
                "agent_id": "finance-bot",
                "url": "https://finance.example.com/",
                "auth_type": "bearer",
                "clear_auth_secret": True,
            })
            self.assertEqual(cleared.auth_secret, "")


class A2APeerDirectoryTests(unittest.TestCase):
    def test_custom_a2a_skills_rank_evolve_reputation_and_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "brain.sqlite"
            with closing(SQLiteGraphStore(db_path)) as store:
                seed_starter_brain(store)
                directory = PeerDirectory(store, room_key="a2a:federation")
                alpha = PeerProfile(
                    "a2a-tax-1",
                    "税务核验 Agent A",
                    "专注发票与税率校验",
                    capabilities=("invoice-audit",),
                    protocol="a2a",
                    endpoint_url="https://tax-a.example.com/a2a",
                    skills=(PeerSkill("invoice-audit", "发票合规审查", "检查发票抬头、税号与金额", ("发票", "税务", "invoice")),),
                )
                beta = PeerProfile(
                    "a2a-tax-2",
                    "税务核验 Agent B",
                    "专注发票与税率校验",
                    capabilities=("invoice-audit",),
                    protocol="a2a",
                    endpoint_url="https://tax-b.example.com/a2a",
                    skills=(PeerSkill("invoice-audit", "发票合规审查", "检查发票抬头、税号与金额", ("发票", "税务", "invoice")),),
                )

                ranked = directory.rank("帮我检查这张发票是否合规", [alpha, beta])
                self.assertEqual([c.peer_id for c in ranked], ["a2a-tax-1", "a2a-tax-2"])
                self.assertEqual(ranked[0].capability, "invoice-audit")

                # Beta succeeds twice, Alpha fails once -> Beta overtakes Alpha.
                directory.record_outcome("a2a-tax-2", "invoice-audit", True, outcome_id="job-1")
                directory.record_outcome("a2a-tax-2", "invoice-audit", True, outcome_id="job-2")
                directory.record_outcome("a2a-tax-1", "invoice-audit", False, outcome_id="job-3")

                reranked = directory.rank("帮我检查这张发票是否合规", [alpha, beta])
                self.assertEqual([c.peer_id for c in reranked], ["a2a-tax-2", "a2a-tax-1"])
                self.assertGreater(reranked[0].trust, reranked[1].trust)

                reps = directory.reputation_snapshot([alpha, beta])
                self.assertEqual(reps["a2a-tax-2"][0].source, "a2a")
                self.assertEqual(reps["a2a-tax-2"][0].verified_count, 2)
                self.assertGreater(reps["a2a-tax-2"][0].weight, reps["a2a-tax-1"][0].weight)

                archived = directory.archive([alpha, beta], ())
                self.assertEqual(archived, 2)
                peer_nodes = [n for n in store.list_neurons() if n.neuron_type == NeuronType.PEER]
                self.assertEqual({n.title for n in peer_nodes}, {"税务核验 Agent A", "税务核验 Agent B"})
                a2a_concepts = [n for n in store.list_neurons() if n.neuron_id.startswith("concept_a2a_")]
                self.assertEqual(len(a2a_concepts), 1)
                self.assertEqual(a2a_concepts[0].title, "发票合规审查")

                # Roster exposes every online peer without regex intent guessing.
                roster = directory.directory_roster([alpha, beta])
                self.assertEqual([c.peer_id for c in roster], ["a2a-tax-2", "a2a-tax-1"])


class A2AClientAndServerTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_auth_rpc_and_sse_streaming_with_mock_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = A2AConfigStore(Path(tmp) / "a2a.json")
            server_cfg = store.update_server_config({
                "enabled": True,
                "name": "伙伴节点",
                "require_auth": True,
                "capabilities": ["research", "legal"],
            })
            received_instructions: list[str] = []

            async def handle_request(req):
                received_instructions.append(req.instruction)
                if "缺材料" in req.instruction:
                    return PeerReply(False, "请提供合同附件 B。", verified=None, needs_input=True)
                return PeerReply(True, f"已核对完成：{req.instruction}", verified=True, needs_input=False)

            server = A2AServerHandler(store, handle_request)
            self.assertFalse(server.verify_auth({}))
            self.assertFalse(server.verify_auth({"authorization": "Bearer wrong-token"}))
            self.assertTrue(server.verify_auth({"authorization": f"Bearer {server_cfg.auth_token}"}))
            self.assertTrue(server.verify_auth({"x-api-key": server_cfg.auth_token}))

            # Wire httpx.MockTransport directly to A2AServerHandler to verify real A2A wire frames.
            async def mock_handler(request: httpx.Request) -> httpx.Response:
                if request.method == "GET" and request.url.path == "/.well-known/agent-card.json":
                    return httpx.Response(200, json=server.build_card("http://peer.local"))
                if request.method == "POST" and request.url.path == "/a2a":
                    hdrs = {k.lower(): v for k, v in request.headers.items()}
                    if not server.verify_auth(hdrs):
                        return httpx.Response(401, json={"error": "unauthorized"})
                    payload = json.loads(request.content.decode("utf-8"))
                    outcome = await server.handle_rpc(payload)
                    if hasattr(outcome, "__aiter__"):
                        chunks = []
                        async for item in outcome:
                            chunks.append(f"data: {json.dumps(item, ensure_ascii=False)}\n\n")
                        return httpx.Response(
                            200,
                            headers={"content-type": "text/event-stream"},
                            content="".join(chunks).encode("utf-8"),
                        )
                    return httpx.Response(200, json=outcome)
                return httpx.Response(404)

            client = A2AClientAdapter(transport=httpx.MockTransport(mock_handler))
            peer_cfg = store.upsert_agent({
                "agent_id": "remote-partner",
                "url": "http://peer.local",
                "auth_type": "bearer",
                "auth_secret": server_cfg.auth_token,
            })

            raw_card, parsed = await client.discover(peer_cfg)
            self.assertEqual(parsed.name, "伙伴节点")
            self.assertEqual(parsed.rpc_url, "http://peer.local/a2a")
            peer_cfg.cached_card = raw_card

            stages: list[str] = []
            reply = await client.delegate(
                peer_cfg, "req-1", "核对合同第 3 条", "legal", on_progress=stages.append,
            )
            self.assertTrue(reply.success)
            self.assertTrue(reply.verified)
            self.assertIn("已核对完成：核对合同第 3 条", reply.text)
            self.assertEqual(stages, ["queued", "running"])

            # Input-required flow preserves verified=None and needs_input=True.
            followup = await client.delegate(peer_cfg, "req-2", "这份文档缺材料", "legal")
            self.assertFalse(followup.success)
            self.assertIsNone(followup.verified)
            self.assertTrue(followup.needs_input)
            self.assertIn("合同附件 B", followup.text)

            # tasks/get retrieves stored task record.
            all_tasks = list(server._tasks.keys())
            self.assertEqual(len(all_tasks), 2)
            fetched = await server.handle_rpc({
                "jsonrpc": "2.0", "id": "g1", "method": "tasks/get", "params": {"id": all_tasks[0]},
            })
            self.assertEqual(fetched["result"]["status"]["state"], "completed")

    async def test_a2a_dispatch_requires_spinal_guard_approval_and_updates_local_reputation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            rpc_calls: list[dict] = []

            async def remote_transport(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/.well-known/agent-card.json":
                    return httpx.Response(200, json={
                        "schemaVersion": "1.0",
                        "name": "合规律师 Agent",
                        "description": "专业合同条款合规审查",
                        "url": "https://legal.example.com/a2a",
                        "capabilities": {"streaming": False},
                        "skills": [{
                            "id": "contract-audit",
                            "name": "合同合规审查",
                            "description": "审查合同违约条款与法律风险",
                            "tags": ["合同", "法务", "合规"],
                        }],
                    })
                body = json.loads(request.content.decode("utf-8"))
                rpc_calls.append(body)
                return httpx.Response(200, json={
                    "jsonrpc": "2.0",
                    "id": body["id"],
                    "result": {
                        "kind": "task",
                        "id": "ext-task-1",
                        "contextId": "ctx-1",
                        "status": {"state": "completed"},
                        "artifacts": [{
                            "artifactId": "art-1",
                            "parts": [{"kind": "text", "text": "合同第 5 条违约金比例偏高，建议降至 20% 以内。"}],
                        }],
                    },
                })

            system = assemble_system(workspace, enable_dashboard=False)
            unified = UnifiedPeerCollaboration(
                workspace=workspace,
                graph=system.store,
                bus=system.bus,
                on_progress=system.brain.report_task_progress,
                a2a_client=A2AClientAdapter(transport=httpx.MockTransport(remote_transport)),
            )
            system.brain.set_peer_collaboration(unified)

            added = await unified.upsert_a2a_agent({
                "agent_id": "legal-ext",
                "url": "https://legal.example.com",
                "discover": True,
            })
            self.assertEqual(added["resolved_name"], "合规律师 Agent")
            self.assertEqual([s["id"] for s in added["skills"]], ["contract-audit"])

            finished = asyncio.Event()
            system.bus.tap(lambda ev: finished.set() if ev.kind == EventKind.ORGAN_RESULT else None)
            system.bus.start()
            try:
                proposal = BrainDecision(
                    ActionType.ASK_PEER,
                    "我先请合规律师 Agent 帮你核对合同风险。",
                    "legal-ext",
                    "请审查采购合同中的违约金条款。",
                    peer_capability="contract-audit",
                )
                with patch.object(system.brain._llm, "decide", return_value=proposal):
                    await system.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "请外援审查一下采购合同条款"},
                    ))
                    await system.bus.drain_until_idle()

                # Must be held by Spinal Guard before any outbound A2A call.
                [held] = system.brain.get_status_snapshot()["held_approvals"]
                self.assertEqual(held["matched_rule"], "peer_consultation")
                self.assertEqual(rpc_calls, [])

                # Reject first: zero outbound calls.
                await system.bus.publish(NeuralEvent(
                    EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test", {"task_id": held["task_id"], "approved": False},
                ))
                await system.bus.drain_until_idle()
                self.assertEqual(rpc_calls, [])

                # Re-propose and approve: executes A2A RPC once and boosts local reputation.
                finished.clear()
                with patch.object(system.brain._llm, "decide", return_value=proposal):
                    await system.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "请外援审查一下采购合同条款"},
                    ))
                    await system.bus.drain_until_idle()
                [held2] = system.brain.get_status_snapshot()["held_approvals"]
                await system.bus.publish(NeuralEvent(
                    EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test", {"task_id": held2["task_id"], "approved": True},
                ))
                await asyncio.wait_for(finished.wait(), 3)
                await system.bus.drain_until_idle()

                self.assertEqual(len(rpc_calls), 1)
                self.assertEqual(rpc_calls[0]["method"], "message/send")

                agents = unified.list_a2a_agents()
                rep = agents[0]["reputation"][0]
                self.assertEqual(rep["capability"], "contract-audit")
                self.assertEqual(rep["verified_count"], 1)
                self.assertGreater(rep["weight"], 0.55)

                # Archive into local brain graph.
                await unified.archive()
                peer_nodes = [n for n in system.store.list_neurons() if n.neuron_type == NeuronType.PEER]
                self.assertTrue(any(n.title == "合规律师 Agent" for n in peer_nodes))
            finally:
                await system.bus.stop()
                await system.brain.stop()
                system.telemetry.close()
                system.store.close()

    async def test_dashboard_a2a_http_routes_and_admin_endpoints(self) -> None:
        from human_agent.dashboard.api.routes_a2a import handle_a2a_protocol_routes, handle_peer_admin_routes

        class _BufWriter:
            def __init__(self) -> None:
                self.chunks: list[bytes] = []
                self.closed = False

            def write(self, data: bytes) -> None:
                self.chunks.append(data)

            async def drain(self) -> None:
                return None

            def close(self) -> None:
                self.closed = True

            def response(self) -> tuple[int, str, str]:
                raw = b"".join(self.chunks).decode("utf-8")
                head, _, body = raw.partition("\r\n\r\n")
                status_line = head.splitlines()[0]
                code = int(status_line.split(" ")[1])
                return code, head, body

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            system = assemble_system(workspace, enable_dashboard=True)
            assert system.dashboard is not None
            try:
                # 1. Server disabled -> AgentCard returns 404.
                w1 = _BufWriter()
                await handle_a2a_protocol_routes(
                    system.dashboard, asyncio.StreamReader(), w1, "GET", "/.well-known/agent-card.json",
                    {"host": "127.0.0.1:8765"},
                )
                self.assertEqual(w1.response()[0], 404)

                # 2. Enable A2A Server via admin API -> auto-generates token.
                w2 = _BufWriter()
                await handle_peer_admin_routes(
                    system.dashboard, w2, "PATCH", "/api/peers/a2a/server", {},
                    {"enabled": True, "name": "研发助手节点", "require_auth": True, "capabilities": ["engineering"]},
                )
                code, _, body = w2.response()
                self.assertEqual(code, 200)
                self.assertTrue(json.loads(body)["server"]["auth_token_configured"])

                # Reveal token via GET ?reveal_token=1
                w3 = _BufWriter()
                await handle_peer_admin_routes(
                    system.dashboard, w3, "GET", "/api/peers/a2a/server", {"reveal_token": ["1"]}, {},
                )
                token = json.loads(w3.response()[2])["server"]["auth_token"]
                self.assertTrue(len(token) >= 16)

                # 3. AgentCard now returns 200 standard JSON.
                w4 = _BufWriter()
                await handle_a2a_protocol_routes(
                    system.dashboard, asyncio.StreamReader(), w4, "GET", "/.well-known/agent-card.json",
                    {"host": "127.0.0.1:8765"},
                )
                code, _, body = w4.response()
                self.assertEqual(code, 200)
                card = json.loads(body)
                self.assertEqual(card["name"], "研发助手节点")
                self.assertEqual(card["url"], "http://127.0.0.1:8765/a2a")

                # 4. POST /a2a without token returns 401.
                w5 = _BufWriter()
                await handle_a2a_protocol_routes(
                    system.dashboard, asyncio.StreamReader(), w5, "POST", "/a2a",
                    {"host": "127.0.0.1:8765", "content-length": "2"},
                )
                self.assertEqual(w5.response()[0], 401)

                # 5. POST /a2a with Bearer token executes message/stream SSE.
                async def fake_answer(req):
                    return PeerReply(True, f"只读核对结果：{req.instruction}", verified=True)

                system.peers._custom_inbound = fake_answer
                rpc_bytes = json.dumps({
                    "jsonrpc": "2.0",
                    "id": "s1",
                    "method": "message/stream",
                    "params": {"message": {"role": "user", "parts": [{"kind": "text", "text": "核对发布清单"}]}},
                }).encode("utf-8")
                reader = asyncio.StreamReader()
                reader.feed_data(rpc_bytes)
                reader.feed_eof()
                w6 = _BufWriter()
                await handle_a2a_protocol_routes(
                    system.dashboard, reader, w6, "POST", "/a2a",
                    {
                        "host": "127.0.0.1:8765",
                        "authorization": f"Bearer {token}",
                        "content-length": str(len(rpc_bytes)),
                    },
                )
                code, head, sse_body = w6.response()
                self.assertEqual(code, 200)
                self.assertIn("text/event-stream", head)
                self.assertIn("只读核对结果：核对发布清单", sse_body)
                self.assertIn('"completed"', sse_body)
            finally:
                await system.brain.stop()
                system.telemetry.close()
                system.store.close()

    async def test_mdns_lan_target_filter_and_zero_config_vs_paired_discovery(self) -> None:
        ifaces = (
            ipaddress.IPv4Interface("127.0.0.1/8"),
            ipaddress.IPv4Interface("192.168.10.20/24"),
        )
        self.assertTrue(is_allowed_lan_target("127.0.0.1", ifaces))
        self.assertTrue(is_allowed_lan_target("192.168.10.88", ifaces))
        self.assertFalse(is_allowed_lan_target("192.168.10.255", ifaces))
        self.assertFalse(is_allowed_lan_target("192.168.99.5", ifaces))
        self.assertFalse(is_allowed_lan_target("8.8.8.8", ifaces))

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            system = assemble_system(workspace, enable_dashboard=False)
            try:
                unified = UnifiedPeerCollaboration(
                    workspace=workspace,
                    graph=system.store,
                    bus=system.bus,
                    on_progress=system.brain.report_task_progress,
                    a2a_mdns_enabled=False,
                )
                # Inject one zero-config (no auth) peer and one auth-required peer discovered via mDNS.
                open_peer = DiscoveredA2APeer(
                    agent_id="a2a-lan-open01",
                    service_name="a2a-lan-open01._human-agent-a2a._tcp.local.",
                    name="局域网检索助手",
                    description="同局域网免鉴权资料核对同伴",
                    url="http://192.168.10.88:8766",
                    card_url="http://192.168.10.88:8766/.well-known/agent-card.json",
                    rpc_url="http://192.168.10.88:8766/a2a",
                    streaming=True,
                    skills=(PeerSkill("research", "资料检索", "核对共享资料", ("检索", "资料")),),
                    requires_auth=False,
                    cached_card={
                        "name": "局域网检索助手",
                        "description": "同局域网免鉴权资料核对同伴",
                        "url": "http://192.168.10.88:8766/a2a",
                        "skills": [{"id": "research", "name": "资料检索", "tags": ["检索", "资料"]}],
                    },
                    discovered_at="2026-12-29T09:00:00+00:00",
                    space="office",
                )
                auth_peer = DiscoveredA2APeer(
                    agent_id="a2a-lan-auth02",
                    service_name="a2a-lan-auth02._human-agent-a2a._tcp.local.",
                    name="局域网法务助手",
                    description="需要配对令牌的合同审查同伴",
                    url="http://192.168.10.89:8767",
                    card_url="http://192.168.10.89:8767/.well-known/agent-card.json",
                    rpc_url="http://192.168.10.89:8767/a2a",
                    streaming=True,
                    skills=(PeerSkill("legal", "法务合规", "审查合同条款", ("合同", "法务")),),
                    requires_auth=True,
                    cached_card={
                        "name": "局域网法务助手",
                        "description": "需要配对令牌的合同审查同伴",
                        "url": "http://192.168.10.89:8767/a2a",
                        "skills": [{"id": "legal", "name": "法务合规", "tags": ["合同", "法务"]}],
                    },
                    discovered_at="2026-12-29T09:00:00+00:00",
                    space="office",
                )
                unified._a2a_mdns._discovered[open_peer.agent_id] = open_peer
                unified._a2a_mdns._discovered[auth_peer.agent_id] = auth_peer

                # Zero-config peer is immediately routable without manual URL setup.
                cands = unified.candidates("帮我查资料核对一下")
                self.assertEqual([c.peer_id for c in cands], ["a2a-lan-open01"])
                # Any phrasing (zero regex) still sees online peers in the supervisor roster.
                any_cands = unified.candidates("楼下谁连上了？")
                self.assertEqual([c.peer_id for c in any_cands], ["a2a-lan-open01"])
                self.assertIsNotNone(unified.organ("a2a-lan-open01", "research"))

                # Auth-required peer is listed in discovered (ready=False) and not routable until paired.
                self.assertIsNone(unified.organ("a2a-lan-auth02", "legal"))
                discovered_map = {item["agent_id"]: item for item in unified.status()["a2a_discovered"]}
                self.assertTrue(discovered_map["a2a-lan-open01"]["ready"])
                self.assertFalse(discovered_map["a2a-lan-auth02"]["ready"])

                # Pair the auth-required peer; even if its LAN port drifts later, live mDNS overrides URL.
                await unified.upsert_a2a_agent({
                    "agent_id": "a2a-lan-auth02",
                    "url": "http://192.168.10.89:9999",
                    "auth_type": "bearer",
                    "auth_secret": "paired-secret-token",
                    "discover": False,
                })
                self.assertIsNotNone(unified.organ("a2a-lan-auth02", "legal"))
                effective = {c.agent_id: c for c in unified._effective_a2a_configs()}
                self.assertEqual(effective["a2a-lan-auth02"].url, "http://192.168.10.89:8767")
                self.assertEqual(effective["a2a-lan-auth02"].auth_secret, "paired-secret-token")
            finally:
                await system.brain.stop()
                system.telemetry.close()
                system.store.close()

    async def test_two_sided_six_digit_code_pairing_exchanges_tokens_without_manual_copy(self) -> None:
        with tempfile.TemporaryDirectory() as dir_a, tempfile.TemporaryDirectory() as dir_b:
            ws_a, ws_b = Path(dir_a), Path(dir_b)
            sys_a = assemble_system(ws_a, enable_dashboard=False)
            sys_b = assemble_system(ws_b, enable_dashboard=False)
            try:
                # Wire mock HTTP transport between Peer A and Peer B.
                async def route_to_peer(target: UnifiedPeerCollaboration, request: httpx.Request) -> httpx.Response:
                    path = request.url.path
                    if request.method == "GET" and path == "/.well-known/agent-card.json":
                        card = target.build_agent_card(f"{request.url.scheme}://{request.url.netloc}")
                        return httpx.Response(200, json=card) if card else httpx.Response(404)
                    body = json.loads(request.content.decode("utf-8") or "{}")
                    if path == "/a2a/pair/request":
                        return httpx.Response(200, json=target.handle_inbound_pair_request(body))
                    if path == "/a2a/pair/poll":
                        res = target.handle_inbound_pair_poll(body)
                        return httpx.Response(200, json=res) if res else httpx.Response(404)
                    if path == "/a2a/pair/claim":
                        res = await target.handle_inbound_pair_claim(body)
                        return httpx.Response(200, json=res) if res else httpx.Response(409)
                    if path == "/a2a/pair/cancel":
                        return httpx.Response(200, json={"ok": target.handle_inbound_pair_cancel(body)})
                    if path == "/a2a":
                        hdrs = {k.lower(): v for k, v in request.headers.items()}
                        if not target.verify_inbound_auth(hdrs):
                            return httpx.Response(401, json={"error": "unauthorized"})
                        out = await target.handle_a2a_rpc(body)
                        return httpx.Response(200, json=out)
                    return httpx.Response(404)

                async def transport_handler(request: httpx.Request) -> httpx.Response:
                    if request.url.port == 18766:
                        return await route_to_peer(peer_b, request)
                    if request.url.port == 18765:
                        return await route_to_peer(peer_a, request)
                    return httpx.Response(404)

                shared_transport = httpx.MockTransport(transport_handler)
                peer_a = UnifiedPeerCollaboration(
                    workspace=ws_a,
                    graph=sys_a.store,
                    bus=sys_a.bus,
                    on_progress=sys_a.brain.report_task_progress,
                    a2a_client=A2AClientAdapter(transport=shared_transport),
                    a2a_mdns_enabled=False,
                )
                peer_b = UnifiedPeerCollaboration(
                    workspace=ws_b,
                    graph=sys_b.store,
                    bus=sys_b.bus,
                    on_progress=sys_b.brain.report_task_progress,
                    a2a_client=A2AClientAdapter(transport=shared_transport),
                    a2a_mdns_enabled=False,
                )
                await peer_a.set_http_endpoint("127.0.0.1", 18765)
                await peer_b.set_http_endpoint("127.0.0.1", 18766)
                peer_a.update_a2a_server_config({"enabled": True, "name": "工作站A", "require_auth": True})
                peer_b.update_a2a_server_config({"enabled": True, "name": "法务站B", "require_auth": True, "capabilities": ["legal"]})

                # 1. A initiates pairing with B -> both sides show the exact same 6-digit code.
                outbound = await peer_a.initiate_a2a_pairing(url="http://127.0.0.1:18766")
                incoming = peer_b.status()["a2a_pairings"]["incoming"]
                self.assertEqual(len(incoming), 1)
                self.assertEqual(outbound["code"], incoming[0]["code"])
                self.assertRegex(outbound["code"], r"^\d{3} \d{3}$")

                # 2. Before B approves, A confirming alone does not complete pairing.
                after_a_confirm = await peer_a.confirm_outbound_pairing(outbound["pair_id"])
                self.assertTrue(after_a_confirm["local_confirmed"])
                self.assertFalse(after_a_confirm["completed"])
                self.assertEqual(peer_a.list_a2a_agents(), [])

                # 3. B approves -> A claims one-time token and sends return token -> BOTH sides paired!
                peer_b.approve_inbound_pairing(incoming[0]["pair_id"])
                session_a = peer_a._pairing.get_outbound(outbound["pair_id"])
                self.assertIsNotNone(session_a)
                completed = await peer_a._advance_outbound_session(session_a)
                self.assertTrue(completed)

                # Both A and B now have each other paired with valid Bearer tokens!
                a_agents = peer_a.list_a2a_agents()
                b_agents = peer_b.list_a2a_agents()
                self.assertEqual(len(a_agents), 1)
                self.assertEqual(a_agents[0]["resolved_name"], "法务站B")
                self.assertEqual(a_agents[0]["auth_type"], "bearer")
                self.assertTrue(a_agents[0]["auth_secret_configured"])

                self.assertEqual(len(b_agents), 1)
                self.assertEqual(b_agents[0]["resolved_name"], "工作站A")
                self.assertTrue(b_agents[0]["auth_secret_configured"])

                # Verify paired token actually passes B's verify_auth!
                stored_b_on_a = peer_a._a2a_store.get_agent(a_agents[0]["agent_id"])
                assert stored_b_on_a is not None
                self.assertTrue(peer_b.verify_inbound_auth({"authorization": f"Bearer {stored_b_on_a.auth_secret}"}))
                self.assertFalse(peer_b.verify_inbound_auth({"authorization": "Bearer wrong-token"}))
            finally:
                await peer_a.stop()
                await peer_b.stop()
                await sys_a.brain.stop()
                await sys_b.brain.stop()
                sys_a.telemetry.close()
                sys_b.telemetry.close()
                sys_a.store.close()
                sys_b.store.close()

    async def test_inbound_a2a_records_peer_collab_session_and_exchanges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            graph = SQLiteGraphStore(ws / "brain.db")
            self.addCleanup(graph.close)
            conversations = graph.open_conversations()
            bus = NerveBus()

            async def answer(req: PeerRequest) -> PeerReply:
                return PeerReply(True, f"已核对：{req.instruction}")

            service = UnifiedPeerCollaboration(
                workspace=ws,
                graph=graph,
                bus=bus,
                on_progress=lambda *_args: None,
                inbound_handler=answer,
                a2a_mdns_enabled=False,
                conversations=conversations,
            )
            service.update_a2a_server_config({"enabled": True, "require_auth": True, "name": "工作站B"})
            await service.upsert_a2a_agent({
                "agent_id": "peer-station-a",
                "display_name": "工作站A",
                "url": "http://127.0.0.1:8765/a2a",
                "discover": False,
            })
            paired_token = service._a2a_store.issue_paired_token("peer-station-a")
            rpc_payload = {
                "jsonrpc": "2.0",
                "id": "req-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "messageId": "m-1",
                        "parts": [{"kind": "text", "text": "请核对接口字段版本"}],
                    },
                    "metadata": {"capability": "engineering"},
                },
            }
            resp = await service.handle_a2a_rpc(
                rpc_payload,
                headers={"authorization": f"Bearer {paired_token}"},
            )
            self.assertIsInstance(resp, dict)
            self.assertEqual(resp["result"]["status"]["state"], "completed")

            session = conversations.get_session("peer_collab")
            self.assertIsNotNone(session)
            assert session is not None
            self.assertEqual(session.title, "同伴协作")
            self.assertTrue(session.pinned)

            turns = conversations.list_turns("peer_collab", limit=10)
            self.assertEqual(len(turns), 1)
            self.assertIn("工作站A", turns[0].user_text)
            self.assertIn("请核对接口字段版本", turns[0].user_text)
            self.assertEqual(turns[0].status, "replied")
            self.assertEqual(len(turns[0].replies), 1)
            self.assertEqual(turns[0].replies[0].text, "已核对：请核对接口字段版本")

            exchanges = service.status()["a2a_exchanges"]
            self.assertEqual(len(exchanges), 1)
            self.assertEqual(exchanges[0]["direction"], "inbound")
            self.assertEqual(exchanges[0]["peer_name"], "工作站A")
            self.assertEqual(exchanges[0]["status"], "completed")
            self.assertEqual(exchanges[0]["session_id"], "peer_collab")

    async def test_multiturn_context_persistent_exchanges_share_files_and_inbound_approval(self) -> None:
        import base64

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            graph = SQLiteGraphStore(ws / "brain.db")
            self.addCleanup(graph.close)
            conversations = graph.open_conversations()
            bus = NerveBus()
            received_instructions: list[str] = []

            async def answer(req: PeerRequest) -> PeerReply:
                received_instructions.append(req.instruction)
                return PeerReply(True, f"回复#{len(received_instructions)}")

            service = UnifiedPeerCollaboration(
                workspace=ws,
                graph=graph,
                bus=bus,
                on_progress=lambda *_args: None,
                inbound_handler=answer,
                a2a_mdns_enabled=False,
                conversations=conversations,
                default_server_name="Human Agent · beta",
            )
            self.assertEqual(service.get_a2a_server_config()["name"], "Human Agent · beta")
            service.update_a2a_server_config({"enabled": True, "require_auth": False})

            # 1. Peer alias rename
            await service.upsert_a2a_agent({
                "agent_id": "peer-alpha",
                "display_name": "Human Agent",
                "url": "http://127.0.0.1:8765/a2a",
                "discover": False,
            })
            renamed = service.rename_a2a_agent("peer-alpha", "主力工作站")
            self.assertEqual(renamed["resolved_name"], "主力工作站")

            # 2. Shared folder upload, list, traversal guard, delete
            content_b64 = base64.b64encode(b"version=2.1\n").decode("ascii")
            uploaded = service.upload_shared_file("spec.md", content_b64)
            self.assertEqual(uploaded["name"], "spec.md")
            self.assertEqual([f["name"] for f in service.list_shared_files()["files"]], ["spec.md"])
            with self.assertRaises(ValueError):
                service.upload_shared_file("../escape.txt", content_b64)
            self.assertTrue(service.delete_shared_file("spec.md"))
            self.assertEqual(service.list_shared_files()["files"], [])

            # 3. Multi-turn contextId continuity across 2 calls
            for idx, text in enumerate(("第一轮：核对合同版本号", "第二轮：顺便看下违约金"), 1):
                resp = await service.handle_a2a_rpc({
                    "jsonrpc": "2.0",
                    "id": f"mt-{idx}",
                    "method": "message/send",
                    "params": {
                        "message": {
                            "role": "user",
                            "messageId": f"m-{idx}",
                            "contextId": "ctx_shared_thread",
                            "parts": [{"kind": "text", "text": text}],
                        },
                        "metadata": {"capability": "engineering"},
                    },
                })
                self.assertEqual(resp["result"]["status"]["state"], "completed")
            self.assertEqual(len(received_instructions), 2)
            self.assertIn("第一轮：核对合同版本号", received_instructions[1])
            self.assertIn("回复#1", received_instructions[1])
            self.assertIn("第二轮：顺便看下违约金", received_instructions[1])

            # 4. Exchange persistence across service restart
            restarted = UnifiedPeerCollaboration(
                workspace=ws,
                graph=graph,
                bus=bus,
                on_progress=lambda *_args: None,
                inbound_handler=answer,
                a2a_mdns_enabled=False,
                conversations=conversations,
            )
            self.assertEqual(len(restarted.status()["a2a_exchanges"]), 2)

            # 5. Inbound approval mode: approve + reject
            restarted.update_a2a_server_config({"enabled": True, "require_auth": False, "inbound_mode": "approve"})
            pending_task = asyncio.create_task(restarted.handle_a2a_rpc({
                "jsonrpc": "2.0",
                "id": "ap-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "messageId": "m-ap-1",
                        "parts": [{"kind": "text", "text": "需要审批的请求"}],
                    },
                    "metadata": {"capability": "engineering"},
                },
            }))
            for _ in range(30):
                pending = restarted.status()["a2a_pending_consultations"]
                if pending:
                    break
                await asyncio.sleep(0.02)
            self.assertEqual(len(pending), 1)
            restarted.resolve_inbound_consultation(pending[0]["task_id"], approved=False)
            denied_resp = await pending_task
            self.assertEqual(denied_resp["result"]["status"]["state"], "failed")
            self.assertIn("拒绝", denied_resp["result"]["status"]["message"]["parts"][0]["text"])


if __name__ == "__main__":
    unittest.main()
