"""Hermes-parity Phase 2, item 9: the MCP server (JSON-RPC over the API, same device auth; never approvals).

Run:  python3 -m unittest tests.test_parity_mcp -v
"""

import io
import json
import unittest

from tests.test_bot_settings import SettingsRig
from tolkienai.plugins.mcp import PROTOCOL_VERSIONS, stdio_bridge


def rig_on():
    rig = SettingsRig(["Hello from the chief."] * 5)
    rig.ok("POST", "/api/v1/plugins/mcp-server/enable")
    return rig


def rpc(rig, method, params=None, rid=1, **kw):
    msg = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        msg["id"] = rid
    if params is not None:
        msg["params"] = params
    answer = rig.call("POST", "/api/v1/mcp", msg, **kw)
    return answer.status, (answer.json() if answer.body else None)


class McpTests(unittest.TestCase):
    def test_initialize_and_the_initialized_notification(self):
        rig = rig_on()
        status, init = rpc(rig, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "test", "version": "1"}})
        result = init["result"]
        self.assertEqual((status, result["protocolVersion"], result["serverInfo"]["name"]),
                         (200, "2025-06-18", "tolkienai"))
        self.assertEqual(set(result["capabilities"]), {"tools", "resources"})
        self.assertIn("cannot approve", result["instructions"])
        self.assertEqual(rpc(rig, "initialize", {"protocolVersion": "1999-01-01"})[1]["result"]["protocolVersion"],
                         PROTOCOL_VERSIONS[0])
        self.assertEqual(rpc(rig, "notifications/initialized", rid=None), (202, None))
        self.assertEqual(rpc(rig, "ping")[1]["result"], {})

    def test_tools_list_follows_which_plugins_are_on_and_never_offers_approvals(self):
        rig = rig_on()
        names = [t["name"] for t in rpc(rig, "tools/list")[1]["result"]["tools"]]
        self.assertIn("chat", names)
        self.assertNotIn("list_artifacts", names)
        self.assertFalse([n for n in names if "approv" in n or "decide" in n])
        rig.ok("POST", "/api/v1/plugins/artifacts/enable")
        self.assertIn("list_artifacts", [t["name"] for t in rpc(rig, "tools/list")[1]["result"]["tools"]])

    def test_a_tool_runs_through_the_api_as_this_device(self):
        rig = rig_on()
        result = rpc(rig, "tools/call", {"name": "chat", "arguments": {"text": "hi"}})[1]["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(result["structuredContent"]["text"], "Hello from the chief.")
        history = rpc(rig, "tools/call", {"name": "chat_history", "arguments": {"session_id": "mcp"}})[1]["result"]
        self.assertEqual(len(history["structuredContent"]["messages"]), 2)
        rig.bot("Wren", "drafts blog posts")
        task = rpc(rig, "tools/call", {"name": "give_bot_task", "arguments": {"bot": "Wren", "text": "draft"}})
        self.assertEqual(task[1]["result"]["structuredContent"]["task"]["bot"], "wren")

    def test_a_device_without_the_capability_gets_an_error_result_not_the_data(self):
        rig = rig_on()
        rig.pair("Chat only", capabilities=["chat"])
        result = rpc(rig, "tools/call", {"name": "usage", "arguments": {}})[1]["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["code"], "forbidden")
        read = rpc(rig, "resources/read", {"uri": "tolkienai://usage"})[1]
        self.assertIn("error", read)

    def test_resources(self):
        rig = rig_on()
        rig.ok("POST", "/api/v1/chat", {"session_id": "web", "text": "hi"})
        uris = [r["uri"] for r in rpc(rig, "resources/list")[1]["result"]["resources"]]
        self.assertIn("tolkienai://status", uris)
        status = json.loads(rpc(rig, "resources/read", {"uri": "tolkienai://status"})[1]["result"]["contents"][0]["text"])
        self.assertTrue(status["ok"])
        convo = rpc(rig, "resources/read", {"uri": "tolkienai://sessions/web"})[1]["result"]["contents"][0]
        self.assertEqual(len(json.loads(convo["text"])["messages"]), 2)
        self.assertEqual(rpc(rig, "resources/read", {"uri": "tolkienai://nope"})[1]["error"]["code"], -32002)
        templates = rpc(rig, "resources/templates/list")[1]["result"]["resourceTemplates"]
        self.assertEqual(templates[0]["uriTemplate"], "tolkienai://sessions/{session_id}")

    def test_protocol_errors(self):
        rig = rig_on()
        self.assertEqual(rpc(rig, "nope")[1]["error"]["code"], -32601)
        self.assertEqual(rpc(rig, "tools/call", {"name": "decide_approval", "arguments": {}})[1]["error"]["code"],
                         -32602)
        bad = rpc(rig, "tools/call", {"name": "chat", "arguments": {"text": "x", "evil": 1}})[1]["result"]
        self.assertTrue(bad["isError"])
        answer = rig.call("POST", "/api/v1/mcp", raw=b"{not json")
        self.assertEqual((answer.status, answer.json()["error"]["code"]), (400, -32700))
        answer = rig.call("POST", "/api/v1/mcp", [{"jsonrpc": "2.0", "id": 1, "method": "ping"}])
        self.assertEqual(answer.json()["error"]["code"], -32600)
        self.assertEqual(rig.call("GET", "/api/v1/mcp").status, 405)

    def test_same_auth_as_the_api_and_no_foreign_pages(self):
        rig = rig_on()
        self.assertEqual(rpc(rig, "ping", token=None)[0], 401)
        self.assertEqual(rpc(rig, "ping", headers={"origin": "https://evil.example"})[0], 403)
        self.assertEqual(rpc(rig, "ping", headers={"origin": "http://127.0.0.1:8787"})[0], 200)
        rig.ok("POST", "/api/v1/plugins/mcp-server/disable")
        self.assertEqual(rpc(rig, "ping")[0], 409)


class StdioBridgeTests(unittest.TestCase):
    def test_lines_in_lines_out_with_the_token_in_a_header(self):
        rig = rig_on()
        seen = []

        class Answer(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(request, timeout):
            seen.append(request.headers["Authorization"])
            msg = json.loads(request.data)
            answer = rig.call("POST", "/api/v1/mcp", msg)
            return Answer(answer.body)

        stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
                            + json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        out = io.StringIO()
        stdio_bridge("http://127.0.0.1:8787/api/v1/mcp", rig.token, stdin, out, opener=opener)
        lines = out.getvalue().splitlines()
        self.assertEqual([json.loads(l)["id"] for l in lines], [7])                 # notifications get no line
        self.assertEqual(seen[0], f"Bearer {rig.token}")


if __name__ == "__main__":
    unittest.main()
