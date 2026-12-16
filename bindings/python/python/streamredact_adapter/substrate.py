"""Agent Substrate's experimental Envoy egress hook for HTTP request headers.

Register SubstrateEgressProcessor with an mTLS gRPC server that requires the
Substrate pod identity CA. The filter runs after EgressPolicy. It never sees
request bodies, upstream responses or TLS passthrough traffic.
"""

import re
from urllib.parse import unquote_to_bytes

from envoy.service.ext_proc.v3 import external_processor_pb2 as ep
from envoy.service.ext_proc.v3 import external_processor_pb2_grpc as rpc
from envoy.type.v3 import http_status_pb2 as status

_GATEWAY = "spiffe://cluster.local/ns/ate-system/sa/atenet-egress"
_IDENTITY = "filter_state['dev.ate.actor.identity']"
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_ACTOR = re.compile(rf"spiffe://substrate-actor\.local/worker-for-actor/{_LABEL}/{_LABEL}")
_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9a-zA-Z-]+")
_CONTROL = re.compile(rb"[\x00-\x08\x0a-\x1f\x7f]")
_BAD_ESCAPE = re.compile(rb"%(?![0-9a-fA-F]{2})")


def _has_actor(request):
    # This attribute comes from the verified CONNECT certificate. Headers
    # inside the tunnel are controlled by the actor and cannot prove identity.
    values = [
        attrs.fields[_IDENTITY].string_value
        for attrs in request.attributes.values()
        if _IDENTITY in attrs.fields
    ]
    return len(values) == 1 and _ACTOR.fullmatch(values[0]) is not None


def _fields(request):
    """Keep fields separate so proximity checks cannot span unrelated headers."""
    pseudo = {}
    for header in request.request_headers.headers.headers:
        key = header.key.encode("ascii")
        if header.value and header.raw_value:
            raise ValueError("conflicting header encodings")
        value = header.raw_value or header.value.encode()
        if _CONTROL.search(value):
            raise ValueError("invalid header value")
        name = key.lower()
        if name.startswith(b":") or name == b"host":
            if name == b"host":
                name = b":authority"
            if name not in (b":authority", b":method", b":path", b":scheme") or name in pseudo:
                raise ValueError("invalid pseudo-header")
            if not value or b" " in value or b"\t" in value:
                raise ValueError("invalid pseudo-header value")
            pseudo[name] = value
        elif not _TOKEN.fullmatch(key):
            raise ValueError("invalid header name")
        yield key
        yield value

    if not _TOKEN.fullmatch(pseudo.get(b":method", b"")) or b":authority" not in pseudo:
        raise ValueError("invalid HTTP request")
    if pseudo.get(b":scheme") not in (b"http", b"https"):
        raise ValueError("invalid scheme")
    path = pseudo.get(b":path", b"")
    if not path.startswith(b"/") or _BAD_ESCAPE.search(path):
        raise ValueError("invalid request target")
    if b"%" in path or b"+" in path:
        # Inspect both the wire value and one level of URL decoding.
        route, sep, query = path.partition(b"?")
        yield unquote_to_bytes(route + sep + query.replace(b"+", b" "))


class SubstrateEgressProcessor(rpc.ExternalProcessorServicer):
    """Use a native Scanner for each name, value and URL-decoded request target."""

    def __init__(self, scanner, *, gateway_spiffe_id=_GATEWAY):
        if not gateway_spiffe_id.startswith("spiffe://"):
            raise ValueError("expected a gateway SPIFFE ID")
        self._gateway = gateway_spiffe_id.encode("ascii")
        self._scanner = scanner

    def _allows(self, request, context):
        return (
            context.peer_identity_key() == "x509_subject_alternative_name"
            and self._gateway in (context.peer_identities() or ())
            and request.WhichOneof("request") == "request_headers"
            and not request.observability_mode
            and _has_actor(request)
            and all(self._scanner.scan_chunks([field]) is None for field in _fields(request))
        )

    def Process(self, request_iterator, context):
        # The Substrate overlay asks for a single request-headers callback.
        # Never wait for EOF before replying, as Envoy waits for this verdict.
        try:
            allowed = self._allows(next(request_iterator), context)
        except Exception:  # noqa: BLE001
            # Scanner errors and malformed inputs must not expose request data.
            allowed = False
        if allowed:
            yield ep.ProcessingResponse(request_headers=ep.HeadersResponse())
        else:
            yield ep.ProcessingResponse(immediate_response=ep.ImmediateResponse(
                status=status.HttpStatus(code=status.Forbidden), body=b"Forbidden"
            ))
