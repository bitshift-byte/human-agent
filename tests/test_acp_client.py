import asyncio
import json
import unittest

from human_agent.adapters.subagent_runtime.acp_client import ACPStdioClient


class ACPStdioClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_v1_session_frames_and_remote_tool_denial(self):
        stdout = asyncio.StreamReader()
        sent = []
        updates = []

        class Stdin:
            def write(self, data):
                self_frame = json.loads(data)
                sent.append(self_frame)
                if self_frame.get("method") == "initialize":
                    result = {"protocolVersion": 1}
                elif self_frame.get("method") == "session/new":
                    result = {"sessionId": "fixture"}
                elif self_frame.get("method") == "session/prompt":
                    stdout.feed_data(b'{"jsonrpc":"2.0","id":19,"method":"fs/read_text_file","params":{}}\n')
                    stdout.feed_data(b'{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"fixture"}}\n')
                    result = {"stopReason": "end_turn"}
                else:
                    return
                stdout.feed_data(json.dumps({
                    "jsonrpc": "2.0", "id": self_frame["id"], "result": result,
                }).encode() + b"\n")

            async def drain(self):
                pass

        client = ACPStdioClient(stdout, Stdin(), on_update=updates.append)
        await client.initialize()
        session = await client.create_session("/isolated")
        self.assertEqual((await client.prompt(session, "Update sample"))["stopReason"], "end_turn")
        self.assertEqual(sent[-1]["id"], 19)
        self.assertEqual(sent[-1]["error"]["code"], -32601)
        self.assertEqual(updates, [{"sessionId": session}])
