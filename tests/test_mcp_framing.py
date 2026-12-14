"""MCP 传输契约：逐行帧、SSE 帧、JSON-RPC 消息与请求登记。"""

import unittest

from app.mcp import framing, rpc


class FramingTest(unittest.TestCase):
    def test_encode_line_is_compact_json_with_newline(self):
        self.assertEqual(
            framing.encode_line({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
            b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n',
        )

    def test_incremental_decoder_handles_split_and_batched_frames(self):
        decoder = framing.JsonLineDecoder()
        self.assertEqual(decoder.feed(b'{"jsonrpc":"2.0","id":1,"method":"a"}\n{"jsonrpc":"2.0","id"'), [{"jsonrpc": "2.0", "id": 1, "method": "a"}])
        self.assertEqual(decoder.feed(b':2,"method":"b"}\n'), [{"jsonrpc": "2.0", "id": 2, "method": "b"}])
        self.assertEqual(decoder.feed(b'{"jsonrpc":"2.0","method":"c"}'), [])
        self.assertEqual(decoder.flush(), [{"jsonrpc": "2.0", "method": "c"}])

    def test_bad_frames_raise_protocol_error(self):
        with self.assertRaises(framing.ProtocolError):
            framing.decode_line(b"not json")
        with self.assertRaises(framing.ProtocolError):
            framing.decode_line(b"[1,2]")

    def test_sse_format_and_parse(self):
        payload = {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}}
        frame = framing.format_sse_message(payload)
        self.assertEqual(frame, 'event: message\ndata: {"jsonrpc":"2.0","id":7,"result":{"ok":true}}\n\n')
        text = ": keepalive\n" + frame + "event: other\ndata: ignored\n\n"
        self.assertEqual(
            framing.parse_sse_events(text),
            [("message", '{"jsonrpc":"2.0","id":7,"result":{"ok":true}}'), ("other", "ignored")],
        )
        self.assertEqual(framing.parse_sse_messages(text), [payload])


class RpcTest(unittest.TestCase):
    def test_message_builders(self):
        self.assertEqual(rpc.request(1, "tools/list", {}), {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        self.assertEqual(rpc.request(2, "tools/list"), {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(rpc.notification("notifications/initialized"), {"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.assertEqual(
            rpc.error_response(3, rpc.METHOD_NOT_FOUND, "unknown"),
            {"jsonrpc": "2.0", "id": 3, "error": {"code": -32601, "message": "unknown"}},
        )

    def test_classify(self):
        self.assertEqual(rpc.classify(rpc.request(1, "m", {"a": 1})).kind, "request")
        self.assertEqual(rpc.classify({"jsonrpc": "2.0", "method": "n"}).kind, "notification")
        self.assertEqual(rpc.classify(rpc.result_response(1, {})).kind, "response")
        self.assertEqual(rpc.classify({"jsonrpc": "2.0"}).kind, "invalid")
        self.assertEqual(rpc.classify({"jsonrpc": "1.0", "id": 1, "result": {}}).kind, "invalid")

    def test_client_session_tracks_pending(self):
        session = rpc.ClientSession()
        self.assertEqual(session.begin("a")["id"], 1)
        self.assertEqual(session.begin("b")["id"], 2)
        self.assertEqual([call.method for call in session.pending()], ["a", "b"])
        session.complete(rpc.result_response(1, {}))
        self.assertEqual([call.message_id for call in session.pending()], [2])

    def test_initialize_params_shape(self):
        params = rpc.initialize_params(client_name="x", client_version="1.0")
        self.assertEqual(params["protocolVersion"], "2026-07-28")
        self.assertEqual(params["clientInfo"], {"name": "x", "version": "1.0"})

    def test_reconnect_backoff(self):
        policy = rpc.ReconnectPolicy()
        self.assertEqual([policy.delay_after(i) for i in range(4)], [0.5, 1.0, 2.0, None])
        self.assertEqual(rpc.ReconnectPolicy(max_delay=1.5).delay_after(2), 1.5)


if __name__ == "__main__":
    unittest.main()
