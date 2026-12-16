"""Send tool results through a private Rust wheel and count real upstream bytes.

A clean file must retain its original JSON spelling. A private marker must be
masked. If the final chunk completes a marker that produces a DLP match or a
native veto, no connection or request bytes may reach the upstream.
"""
import threading
import unittest
from pathlib import Path

import private_policy
from streamredact_adapter.gateway import create_gateway
from streamredact_adapter.rules import load_agent_policy

from bifrost_runtime import CLIENT_KEY, HOST, PROTOCOLS, Provider, ProviderRequest, request, running_gateway, transcript

POLICY = Path(__file__).resolve().parents[1] / "gateway-policy.json"


class CaptureRequest(ProviderRequest):
    """Record the exact body before any provider-side decoding."""

    def do_POST(self):
        size = int(self.headers["Content-Length"])
        data = bytearray()
        while len(data) < size:
            chunk = self.rfile.read(min(size - len(data), 65536))
            if not chunk:
                return
            self.server.received += len(chunk)
            data.extend(chunk)
        self.server.bodies.append((self.path, bytes(data)))
        self.respond(b'{"ok":true}')


def native_gateway(provider, protocol):
    app = create_gateway(load_agent_policy(POLICY), gateway="litellm", protocol=protocol,
                         base_url=f"http://{HOST}:{provider.server_port}", model=PROTOCOLS[protocol][1],
                         token="local-upstream", client_token=CLIENT_KEY, native_hook=private_policy.create_hook())
    return running_gateway(app)


class NativeHookSdkTests(unittest.TestCase):
    def test_streamredact_scans_bytes_after_private_rewrite(self):
        from streamredact import Scanner

        changed = private_policy.create_hook().rewrite("chat", b"INJECT_DLP")
        scanner = Scanner([r"DEMO-[0-9]{6}"], [])
        self.assertEqual(scanner.scan_chunks([changed[:5], changed[5:]]), (0, 0, 11))

    def test_same_hook_rewrites_all_markers_and_preserves_clean_bytes(self):
        hook = private_policy.create_hook()
        for protocol in PROTOCOLS:
            with self.subTest(protocol=protocol):
                self.assertIsNone(hook.rewrite(protocol, b"public README"))
                self.assertIs(hook.allow(protocol, b"public README"), True)
                self.assertIs(hook.allow(protocol, b"file DENY_NATIVE"), False)
                changed = hook.rewrite(protocol, b"PRIVATE_LABELPRIVATE_LABEL/INJECT_DLP/PRIVATE_LABEL!")
                self.assertIs(type(changed), bytes)
                self.assertEqual(changed, b"[removed][removed]/DEMO-123456/[removed]!")
                self.assertIsNone(hook.rewrite(protocol, changed))

    def test_reject_unknown_protocol_and_non_bytes(self):
        hook = private_policy.create_hook()
        for call in (hook.rewrite, hook.allow):
            with self.subTest(method=call.__name__):
                with self.assertRaises(ValueError):
                    call("unknown", b"safe")
                with self.assertRaises(TypeError):
                    call(b"chat", b"safe")
                for invalid in ("text", bytearray(b"mutable"), None):
                    with self.assertRaises(TypeError):
                        call("chat", invalid)


class NativeHookWireTests(unittest.TestCase):
    def test_private_wheel_on_all_routes(self):
        with Provider() as provider:
            provider.RequestHandlerClass = CaptureRequest
            worker = threading.Thread(target=provider.serve_forever, daemon=True)
            worker.start()
            try:
                for protocol in PROTOCOLS:
                    with self.subTest(protocol=protocol), native_gateway(provider, protocol) as (port, waiting):
                        self.exercise(provider, protocol, port, waiting)
            finally:
                provider.shutdown()
                worker.join(timeout=5)

    def exercise(self, provider, protocol, port, waiting):
        path = PROTOCOLS[protocol][0]

        def allowed(raw, expected):
            _, size, calls = provider.snapshot()
            status, _, reply = request(port, CLIENT_KEY, [raw], path=path)
            self.assertEqual(status, 200, reply[:240])
            self.assertEqual(len(provider.bodies), calls + 1)
            self.assertEqual(provider.received, size + len(expected))
            self.assertEqual(provider.bodies[-1], (path, expected))

        clean = transcript(protocol, "public README").replace(b"public", br"publ\u0069c")
        self.assertIn(br"\u0069", clean)
        allowed(clean, clean)
        marked = transcript(protocol, "PRIVATE_LABEL in a file")
        allowed(marked, transcript(protocol, "[removed] in a file"))

        def late_chunks(marker, before):
            raw = transcript(protocol, "file result " + marker)
            cut = raw.index(marker.encode()) + len(marker) - 1
            waiting.clear()
            yield raw[:cut]
            self.assertTrue(waiting.wait(timeout=5), "first chunk did not reach ASGI")
            self.assertEqual(provider.snapshot(), before)
            yield raw[cut:]

        for marker, expected in (("INJECT_DLP", 400), ("DENY_NATIVE", 403)):
            before = provider.snapshot()
            status, _, reply = request(port, CLIENT_KEY, late_chunks(marker, before), path=path)
            self.assertEqual(status, expected, reply[:240])
            if expected == 400:
                self.assertIn(b"Request matched DLP policy", reply)
            self.assertNotIn(marker.encode(), reply)
            self.assertNotIn(b"DEMO-", reply)
            self.assertEqual(provider.snapshot(), before)
        allowed(clean, clean)


if __name__ == "__main__":
    unittest.main()
