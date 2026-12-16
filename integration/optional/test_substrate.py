"""Scenario: an authenticated Substrate gateway checks agent HTTP headers before egress.

Exercise the Envoy gRPC protocol over loopback mTLS using ephemeral test certificates.
Only the headers callback is available. A clean request continues unchanged and
a denied request returns a fixed 403 without echoing the actor's data.
"""

import subprocess
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc
from envoy.service.ext_proc.v3 import external_processor_pb2 as ep
from envoy.service.ext_proc.v3 import external_processor_pb2_grpc as rpc
from streamredact_adapter.substrate import SubstrateEgressProcessor
from streamredact_native import Scanner

ACTOR_KEY = "filter_state['dev.ate.actor.identity']"
ACTOR = "spiffe://substrate-actor.local/worker-for-actor/example/agent-1"
GATEWAY = "spiffe://cluster.local/ns/ate-system/sa/atenet-egress"


def _request(path=b"/v1/chat/completions", actor=ACTOR):
    request = ep.ProcessingRequest()
    if actor is not None:
        request.attributes["envoy.filters.http.ext_proc"].update({ACTOR_KEY: actor})
    headers = request.request_headers.headers.headers
    headers.add(key=":method", raw_value=b"POST")
    headers.add(key=":scheme", raw_value=b"https")
    headers.add(key=":authority", raw_value=b"model.example")
    headers.add(key=":path", raw_value=path)
    return request


def _certificates(folder):
    def openssl(*args):
        subprocess.run(["openssl", *args], cwd=folder, capture_output=True, check=True)

    (folder / "ca.cnf").write_text(
        "[req]\ndistinguished_name=dn\n[dn]\n[ca]\nbasicConstraints=critical,CA:TRUE\n"
    )
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=TestCA", "-keyout", "ca.key", "-out", "ca.pem",
            "-config", "ca.cnf", "-extensions", "ca")

    def leaf(name, san):
        (folder / "extensions").write_text(f"subjectAltName={san}\n")
        openssl("req", "-new", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={name}",
                "-keyout", "leaf.key", "-out", "leaf.csr")
        openssl("x509", "-req", "-days", "1", "-CA", "ca.pem", "-CAkey", "ca.key",
                "-CAcreateserial", "-extfile", "extensions", "-in", "leaf.csr", "-out", "leaf.pem")
        return (folder / "leaf.key").read_bytes(), (folder / "leaf.pem").read_bytes()

    return ((folder / "ca.pem").read_bytes(), leaf("server", "IP:127.0.0.1"),
            leaf("gateway", "URI:" + GATEWAY), leaf("other", "URI:" + GATEWAY + "-other"))


class SubstrateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as directory:
            cls.ca, cls.server_cert, cls.gateway, cls.other = _certificates(Path(directory))

    def setUp(self):
        self.stub = self._serve(Scanner([r"DEMO-[0-9]{6}"], [("account", "transfer", 3)]))

    def _serve(self, scanner, *, other=False):
        pool = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(pool.shutdown)
        server = grpc.server(pool)
        rpc.add_ExternalProcessorServicer_to_server(SubstrateEgressProcessor(scanner), server)
        credentials = grpc.ssl_server_credentials(
            [self.server_cert], root_certificates=self.ca, require_client_auth=True
        )
        port = server.add_secure_port("127.0.0.1:0", credentials)
        server.start()
        self.addCleanup(lambda: server.stop(0).wait(5))
        key, chain = self.other if other else self.gateway
        channel = grpc.secure_channel(
            f"127.0.0.1:{port}", grpc.ssl_channel_credentials(self.ca, key, chain)
        )
        self.addCleanup(channel.close)
        return rpc.ExternalProcessorStub(channel)

    def _deny(self, request, stub=None):
        results = list((stub or self.stub).Process(iter([request]), timeout=5))
        self.assertEqual(len(results), 1)
        response = results[0]
        self.assertEqual(response.WhichOneof("response"), "immediate_response")
        self.assertEqual(response.immediate_response.status.code, 403)
        self.assertEqual(response.immediate_response.body, b"Forbidden")
        self.assertNotIn(b"DEMO-", response.SerializeToString())
        self.assertNotIn(ACTOR.encode(), response.SerializeToString())

    def test_clean_headers_continue_without_mutation(self):
        request = _request()
        request.request_headers.headers.headers.add(key="x-note", value="account")
        request.request_headers.headers.headers.add(key="x-other", raw_value=b"transfer")
        responses = list(self.stub.Process(iter([request]), timeout=5))
        self.assertEqual(responses, [ep.ProcessingResponse(request_headers=ep.HeadersResponse())])

    def test_path_and_header_secrets(self):
        for path in (b"/DEMO-123456", b"/files?key=%44EMO%2D123456", b"/account%20transfer"):
            with self.subTest(path=path):
                self._deny(_request(path))
        for header in ({"key": "x-note", "value": "DEMO-123456"},
                       {"key": "x-note", "raw_value": b"DEMO-123456"},
                       {"key": "x-DEMO-123456", "raw_value": b"note"}):
            request = _request()
            request.request_headers.headers.headers.add(**header)
            self._deny(request)

    def test_forged_or_ambiguous_actor_never_authorizes(self):
        for actor in (None, 1, "", ACTOR + "/extra", ACTOR.replace("worker-for-actor", "actor")):
            request = _request(actor=actor)
            request.request_headers.headers.headers.add(key="x-actor", value=ACTOR)
            self._deny(request)
        request = _request()
        request.attributes["other"].update({ACTOR_KEY: ACTOR + "-two"})
        self._deny(request)
        self._deny(_request(), self._serve(Scanner(["anything"], []), other=True))

    def test_malformed_headers_and_unexpected_phase_deny(self):
        for header in ({"key": ":path", "value": "/bypass"}, {"key": "host", "value": "other"},
                       {"key": "x-note", "value": "a", "raw_value": b"b"},
                       {"key": "x-note", "raw_value": b"unsafe\r\nvalue"}):
            request = _request()
            request.request_headers.headers.headers.add(**header)
            self._deny(request)
        self._deny(_request(b"/bad%2"))
        request = _request()
        request.observability_mode = True
        self._deny(request)
        request = _request()
        del request.request_headers.headers.headers[0]
        self._deny(request)
        request = _request()
        request.request_body.body = b"body processing unavailable"
        self._deny(request)

    def test_scanner_error_is_a_safe_denial(self):
        class Broken:
            def scan_chunks(self, _chunks):
                raise ValueError("DEMO-123456")

        self._deny(_request(), self._serve(Broken()))


if __name__ == "__main__":
    unittest.main()
