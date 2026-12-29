"""In-memory MCP session transcripts. No child processes, models or connections."""
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from mcp_wire import serve


TOOLS = [{"name": "start", "description": "시작", "inputSchema": {"type": "object"}}]
CALL = {"id": 9, "method": "tools/call", "params": {"name": "start", "arguments": {}}}
PING = {"id": 88, "method": "ping"}


def answer(value=True, action="accept"):
    return {"id": "awr-xyz", "result": {"action": action, "content": {"confirm": value}}}


class WireTests(unittest.TestCase):
    def session(self, *events, version="2025-11-25", caps=None, dispatch=None):
        self.called, self.grants = 0, []

        def start(name, args, ask):
            self.called += 1
            print("not protocol data")
            self.grants.append(ask("작업 허가"))
            return {"phase": "READY"}

        init = {"id": 0, "method": "initialize",
                "params": {"protocolVersion": version, "capabilities":
                           {"elicitation": {"form": {}}} if caps is None else caps}}
        data = [init, {"method": "notifications/initialized"}, *events]
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **f)) + "\n" for f in data)
        out = BytesIO()
        with patch("mcp_wire.secrets.token_hex", return_value="xyz"):
            serve(TOOLS, dispatch or start, BytesIO(raw.encode()), out)
        return [json.loads(line) for line in out.getvalue().splitlines()]

    def test_status_discovery_and_nested_form(self):
        events = self.session({"id": 3, "method": "tools/list"}, CALL, PING, answer())
        init, listed, form, ping, reply = events
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(listed["result"]["tools"], TOOLS)
        self.assertEqual(form["method"], "elicitation/create")
        self.assertEqual(form["params"]["mode"], "form")
        schema = form["params"]["requestedSchema"]
        self.assertEqual(schema["required"], ["confirm"])
        self.assertNotIn("default", schema["properties"]["confirm"])
        self.assertEqual(ping["result"], {})
        self.assertEqual(self.grants, [True])
        self.assertEqual(reply["id"], 9)
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(json.loads(reply["result"]["content"][0]["text"]), {"phase": "READY"})

    def test_legacy_form_and_empty_capability(self):
        events = self.session(CALL, answer(), version="2025-06-18", caps={"elicitation": {}})
        self.assertNotIn("mode", events[1]["params"])
        self.assertEqual(self.grants, [True])

    def test_unnegotiated_form_never_sent(self):
        for version, caps in [("2025-03-26", {"elicitation": {}}), ("2025-11-25", {}),
                              ("2025-11-25", {"elicitation": {"url": {}}})]:
            events = self.session(CALL, version=version, caps=caps)
            self.assertEqual(len(events), 2)
            self.assertTrue(events[-1]["result"]["isError"])
            self.assertFalse(self.grants)

    def test_ack_must_be_explicit_and_match_request(self):
        for ack in (answer(False), answer(1), answer("true"), answer(action="cancel"),
                    answer(action="decline"), dict(answer(), id="old"),
                    dict(answer(), error={}), {"id": "awr-xyz", "result": {"action": "accept"}}):
            result = self.session(CALL, ack)[-1]["result"]
            self.assertTrue(result["isError"])
            self.assertFalse(self.grants)
        self.assertTrue(self.session(CALL)[-1]["result"]["isError"])

    def test_cancellation_and_interleaved_calls(self):
        cancel = {"method": "notifications/cancelled", "params": {"requestId": 9}}
        events = self.session(CALL, dict(CALL, id=55), cancel, answer(), PING)
        self.assertIn("error", events[2])
        self.assertTrue(events[3]["result"]["isError"])
        self.assertEqual(events[-1]["id"], PING["id"])
        self.assertEqual(self.called, 1)
        self.assertFalse(self.grants)

    def test_unknown_tool_and_argument_shape(self):
        events = self.session(dict(CALL, params={"name": "approve"}),
                              dict(CALL, params={"name": "start", "arguments": []}))
        self.assertTrue(all("error" in e for e in events[1:]))
        self.assertEqual(self.called, 0)

    def test_error_content_and_plain_text(self):
        def fail(*args):
            raise ValueError("중단")
        result = self.session(CALL, dispatch=fail)[-1]["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(result["content"][0]["text"], "중단")
        result = self.session(CALL, dispatch=lambda *a: "ok")[-1]["result"]
        self.assertEqual(result["content"][0]["text"], "ok")
