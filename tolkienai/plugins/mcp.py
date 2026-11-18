"""MCP server: TolkienAI's API over the Model Context Protocol (Hermes-parity Phase 2, item 9).

Standard library only. Transport: MCP's Streamable HTTP, as plain JSON — one
JSON-RPC 2.0 message per `POST /api/v1/mcp`, answered with one JSON response
(no server-sent-event stream; GET answers 405, which the protocol allows).
A stdio bridge for desktop MCP clients is `tolkienai mcp-stdio`.

Same auth as the API, because it IS the API: the caller is a paired device
(Authorization: Bearer <token>), and every tool is carried out by calling the
service's own route with the caller's own token — so a tool can never do what
that device's capabilities would not let it do through the API. Resources are
read-only views of the same routes.

What MCP can never do here: decide an approval. Approvals stay with the owner's
own surfaces (the app, the page, Telegram, the terminal) so that an outside AI
holding a token can never approve the actions it asked for. There is no
"approve" tool and no way to add one through MCP.
"""

from __future__ import annotations

import json
import urllib.parse

from .. import __version__
from .base import Plugin, route

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
INSTRUCTIONS = ("TolkienAI is the owner's own assistant, running on their own machine. Tools here act through its "
                "API with this device's permissions. Anything outside its read-only command list waits for the "
                "owner's yes on their own device; this connection cannot approve anything.")


def _schema(props: dict, required: tuple = ()) -> dict:
    return {"type": "object", "properties": props, "required": list(required), "additionalProperties": False}


_S = {"type": "string"}
# name -> (description, input schema, (method, path template, body keys, query keys), plugin needed or None)
TOOLS = {
    "chat": ("Send a message to TolkienAI (the chief) in a conversation and get its answer.",
             _schema({"text": _S, "session_id": {"type": "string", "default": "mcp"}}, ("text",)),
             ("POST", "/api/v1/chat", ("text", "session_id"), ()), None),
    "chat_history": ("Read a conversation's recent messages.",
                     _schema({"session_id": _S, "limit": {"type": "integer", "minimum": 1, "maximum": 200}},
                             ("session_id",)),
                     ("GET", "/api/v1/chat/history", (), ("session_id", "limit")), None),
    "list_bots": ("The crew: the chief and the owner's bots, what each is doing.", _schema({}),
                  ("GET", "/api/v1/bots", (), ()), None),
    "give_bot_task": ("Hand a task to one crew bot (or to the chief, which then picks by role).",
                      _schema({"bot": _S, "text": _S}, ("bot", "text")),
                      ("POST", "/api/v1/bots/{bot}/tasks", ("text",), ()), None),
    "usage": ("The token counter: totals and per brain.", _schema({}), ("GET", "/api/v1/usage", (), ()), None),
    "list_plugins": ("TolkienAI's plugins and whether each is on.", _schema({}),
                     ("GET", "/api/v1/plugins", (), ()), None),
    "list_skills": ("The skill library.", _schema({}), ("GET", "/api/v1/skills", (), ()), None),
    "list_artifacts": ("Files the agent made, newest first.", _schema({"kind": _S}),
                       ("GET", "/api/v1/artifacts", (), ("kind",)), "artifacts"),
    "list_projects": ("The owner's projects.", _schema({}), ("GET", "/api/v1/projects", (), ()), "projects"),
    "list_jobs": ("Scheduled jobs.", _schema({}), ("GET", "/api/v1/jobs", (), ()), "scheduled-jobs"),
}
RESOURCES = {
    "tolkienai://status": ("Service status", "GET", "/api/status"),
    "tolkienai://usage": ("Token counter", "GET", "/api/v1/usage"),
    "tolkienai://bots": ("The crew", "GET", "/api/v1/bots"),
    "tolkienai://plugins": ("Plugins", "GET", "/api/v1/plugins"),
    "tolkienai://skills": ("Skill library", "GET", "/api/v1/skills"),
}
SESSION_TEMPLATE = "tolkienai://sessions/{session_id}"


def _error(rid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _ok(rid, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


class McpServer(Plugin):
    id = "mcp-server"
    name = "MCP server"
    category = "integration"
    summary = "Use TolkienAI from any MCP client: its API as MCP tools and resources, with the same device auth."
    description = (__doc__ or "").strip()

    def routes(self):
        return [route("POST", r"/api/v1/mcp", "chat", _endpoint, "one JSON-RPC message")]

    # -- calling the service's own routes as the caller ------------------------------------
    @staticmethod
    def call(app, req, method: str, path: str, body: dict | None = None, query: dict | None = None):
        from ..web.app import Request
        inner = Request(method=method, path=path, query={k: str(v) for k, v in (query or {}).items()},
                        headers=dict(req.headers), body=json.dumps(body or {}).encode() if method != "GET" else b"",
                        peer=req.peer)
        inner.headers.pop("content-length", None)
        answer = app.handle(inner)
        try:
            data = json.loads(answer.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            data = {"ok": False, "error": "not JSON"}
        return answer.status, data

    def tools_for(self, app) -> list[str]:
        return [name for name, spec in TOOLS.items() if spec[3] is None or app.plugins.enabled(spec[3])]

    def handle_message(self, app, req, node, msg) -> dict | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return _error(msg.get("id") if isinstance(msg, dict) else None, -32600, "Not a JSON-RPC 2.0 request.")
        rid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if "id" not in msg:                       # a notification: nothing to answer
            return None
        if not isinstance(params, dict):
            return _error(rid, -32602, "params must be an object")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _ok(rid, {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                             "capabilities": {"tools": {"listChanged": False},
                                              "resources": {"listChanged": False, "subscribe": False}},
                             "serverInfo": {"name": "tolkienai", "title": "TolkienAI", "version": __version__},
                             "instructions": INSTRUCTIONS})
        if method == "ping":
            return _ok(rid, {})
        if method == "tools/list":
            return _ok(rid, {"tools": [{"name": n, "description": TOOLS[n][0], "inputSchema": TOOLS[n][1]}
                                       for n in self.tools_for(app)]})
        if method == "tools/call":
            return self._tool(app, req, rid, params)
        if method == "resources/list":
            return _ok(rid, {"resources": [{"uri": uri, "name": name, "mimeType": "application/json"}
                                           for uri, (name, _, _) in RESOURCES.items()]})
        if method == "resources/templates/list":
            return _ok(rid, {"resourceTemplates": [{"uriTemplate": SESSION_TEMPLATE, "name": "A conversation",
                                                    "mimeType": "application/json"}]})
        if method == "resources/read":
            return self._read(app, req, rid, params)
        return _error(rid, -32601, f"Unknown method {method!r}.")

    def _tool(self, app, req, rid, params: dict) -> dict:
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in self.tools_for(app):
            return _error(rid, -32602, f"Unknown tool {name!r}.")
        if not isinstance(args, dict):
            return _error(rid, -32602, "arguments must be an object")
        _, schema, (method, path, body_keys, query_keys), _ = TOOLS[name]
        unknown = set(args) - set(schema["properties"])
        missing = [k for k in schema["required"] if not isinstance(args.get(k), (str, int)) or args.get(k) == ""]
        if unknown or missing:
            return _ok(rid, {"isError": True, "content": [{"type": "text", "text":
                       f"Bad arguments: {', '.join(sorted(unknown)) or ''} {', '.join(missing) or ''}".strip()}]})
        if "{bot}" in path:
            path = path.replace("{bot}", urllib.parse.quote(str(args["bot"]).lower(), safe=""))
        body = {k: args[k] for k in body_keys if k in args}
        if name == "chat":
            body.setdefault("session_id", "mcp")
        status, data = self.call(app, req, method, path, body, {k: args[k] for k in query_keys if k in args})
        text = json.dumps(data, ensure_ascii=False, indent=1)[:100_000]
        return _ok(rid, {"isError": status >= 400, "content": [{"type": "text", "text": text}],
                         "structuredContent": data if isinstance(data, dict) else {"value": data}})

    def _read(self, app, req, rid, params: dict) -> dict:
        uri = params.get("uri")
        if uri in RESOURCES:
            _, method, path = RESOURCES[uri]
            status, data = self.call(app, req, method, path)
        elif isinstance(uri, str) and uri.startswith("tolkienai://sessions/"):
            sid = urllib.parse.unquote(uri.rsplit("/", 1)[1])
            status, data = self.call(app, req, "GET", "/api/v1/chat/history", query={"session_id": sid,
                                                                                    "limit": 200})
        else:
            return _error(rid, -32002, f"Resource not found: {uri!r}")
        if status >= 400:
            return _error(rid, -32603, str(data.get("error") or f"HTTP {status}"))
        return _ok(rid, {"contents": [{"uri": uri, "mimeType": "application/json",
                                       "text": json.dumps(data, ensure_ascii=False)}]})


def _endpoint(app, req, node, match):
    from ..web.app import Response, _json
    origin = req.headers.get("origin")
    if origin:                                     # MCP's DNS-rebinding rule: a browser page elsewhere is refused
        host = urllib.parse.urlsplit(origin).netloc.lower()
        if host != req.headers.get("host", "").lower():
            return _json(403, {"ok": False, "error": "This MCP endpoint does not answer pages from other sites.",
                               "code": "forbidden"})
    try:
        msg = json.loads(req.body.decode("utf-8") or "null")
    except (ValueError, UnicodeDecodeError):
        return _json(400, _error(None, -32700, "Parse error: the body is not JSON."))
    if isinstance(msg, list):
        return _json(400, _error(None, -32600, "Batches are not supported; send one message per request."))
    answer = app.plugins.get(McpServer.id).handle_message(app, req, node, msg)
    if answer is None:
        return Response(202, b"", "application/json", {"Cache-Control": "no-store"})
    return Response(200, json.dumps(answer, ensure_ascii=False).encode("utf-8"), "application/json",
                    {"Cache-Control": "no-store"})


TOKEN_ENV = "TOLKIENAI_MCP_TOKEN"
DEFAULT_URL = "http://127.0.0.1:8787/api/v1/mcp"


def stdio_bridge(url: str, token: str, stdin, stdout, opener=None) -> int:
    """MCP over stdio for desktop clients: one JSON-RPC message per line in, one per line out, each one
    forwarded to the service's /api/v1/mcp with this device's token. The token is read from the
    environment by the caller — never from the command line, where other users could see it."""
    import urllib.error
    import urllib.request
    send = opener or urllib.request.urlopen
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            rid = json.loads(line).get("id")
        except (ValueError, AttributeError):
            rid = None
        request = urllib.request.Request(url, data=line.encode("utf-8"), method="POST",
                                         headers={"Authorization": f"Bearer {token}",
                                                  "Content-Type": "application/json",
                                                  "Accept": "application/json, text/event-stream"})
        try:
            with send(request, timeout=330) as answer:
                body = answer.read()
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                json.loads(body)
            except ValueError:
                body = json.dumps(_error(rid, -32603, f"TolkienAI answered HTTP {exc.code}")).encode()
        except (urllib.error.URLError, OSError) as exc:
            body = json.dumps(_error(rid, -32603, f"TolkienAI is not reachable at {url}: "
                                                  f"{getattr(exc, 'reason', exc)}")).encode()
        if body.strip() and rid is not None:
            stdout.write(body.decode("utf-8").replace("\n", " ") + "\n")
            stdout.flush()
    return 0
