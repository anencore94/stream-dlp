# /// script
# requires-python = ">=3.10"
# dependencies = ["grpcio-tools==1.76.0", "jsonschema==4.25.1", "ruamel.yaml==0.18.16"]
# ///
"""Run `uv run scripts/check_agent_contracts.py` to check both examples without a cluster.

The example reader should reach only the two guarded integration origins. Check
the wire schemas and references here. Kubernetes CEL and live gateway admission
still require a cluster.
"""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from urllib.request import urlopen

from google.protobuf import (
    descriptor_pb2,
    descriptor_pool,
    json_format,
    message_factory,
)
from grpc_tools import protoc
from jsonschema import Draft4Validator
from ruamel.yaml import YAML

EXAMPLES = Path(__file__).resolve().parents[1] / "integration"
# Both repositories at v1.0.1.
KAGENT = "kagent-dev/kagent/558e3d761d8ed2b0d23bfef1867a9d1915210121/helm/kagent-crds/templates"
SUBSTRATE = "agent-substrate/substrate/20778a6dbb01f13024642851bb592bf67c9fec05/api/ateapi/v1"
MODEL = "streamredact-model.dlp.svc.cluster.local"
TOOLS = "streamredact-tools.dlp.svc.cluster.local"


def fetch(path):
    with urlopen(f"https://raw.githubusercontent.com/{path}", timeout=30) as response:
        return response.read()


def forbid_unknown_fields(schema):
    # Report typos in structured fields that Kubernetes would otherwise prune.
    if "properties" in schema and not schema.get("x-kubernetes-preserve-unknown-fields"):
        schema.setdefault("additionalProperties", False)
    for child in schema.get("properties", {}).values():
        forbid_unknown_fields(child)
    if "items" in schema:
        forbid_unknown_fields(schema["items"])


def parse_policy(data):
    # Compile descriptors only. No generated Python is imported or executed.
    with TemporaryDirectory() as directory:
        source = Path(directory) / "ateapi.proto"
        source.write_bytes(fetch(f"{SUBSTRATE}/ateapi.proto"))
        out = Path(directory) / "schema.pb"
        include = Path(protoc.__file__).parent / "_proto"
        if protoc.main(["protoc", f"-I{directory}", f"-I{include}", "--include_imports",
                        f"--descriptor_set_out={out}", str(source)]):
            raise RuntimeError("Failed to compile Agent Substrate descriptors")
        pool = descriptor_pool.DescriptorPool()
        for file in descriptor_pb2.FileDescriptorSet.FromString(out.read_bytes()).file:
            pool.Add(file)
    policy = message_factory.GetMessageClass(pool.FindMessageTypeByName("substrate.ateapi.v1.EgressPolicy"))
    return json_format.ParseDict(data, policy())


class ContractTests(TestCase):
    def test_kagent_guarded_reader(self):
        yaml = YAML(typ="safe")
        docs = list(yaml.load_all(EXAMPLES / "kagent.yaml"))
        self.assertCountEqual([d["kind"] for d in docs], ["Agent", "ModelConfig", "RemoteMCPServer"])
        self.assertEqual(len({d["metadata"]["namespace"] for d in docs}), 1)
        resources = {d["kind"]: d for d in docs}
        for plural in ("agents", "modelconfigs", "remotemcpservers"):
            spec = yaml.load(fetch(f"{KAGENT}/api.kagent.dev_{plural}.yaml"))["spec"]
            resource = resources[spec["names"]["kind"]]
            version = next(v for v in spec["versions"] if v["name"] == "v1alpha3" and v["served"])
            self.assertEqual(resource["apiVersion"], f'{spec["group"]}/{version["name"]}')
            schema = version["schema"]["openAPIV3Schema"]
            forbid_unknown_fields(schema)
            Draft4Validator(schema).validate(resource)

        agent = resources["Agent"]["spec"]
        model = resources["ModelConfig"]
        tools = resources["RemoteMCPServer"]
        self.assertFalse(agent.get("egressPolicyRefs"))
        self.assertEqual(agent["harnessRef"]["name"], "kagent-default")
        inline = agent["template"]["inline"]
        self.assertEqual(inline["modelConfig"], {"name": model["metadata"]["name"]})
        self.assertEqual(inline["tools"], [{"mcp": {"tools": ["read_file"], "server": {
            "kind": "RemoteMCPServer", "name": tools["metadata"]["name"]}}}])
        self.assertEqual(model["spec"]["provider"], "OpenAI")
        self.assertEqual(model["spec"]["model"], "demo")
        self.assertEqual(model["spec"]["openAI"]["apiFormat"], "chatCompletions")
        self.assertEqual(model["spec"]["openAI"]["baseUrl"], f"https://{MODEL}/v1")
        self.assertEqual(tools["spec"]["protocol"], "STREAMABLE_HTTP")
        self.assertEqual(tools["spec"]["url"], f"https://{TOOLS}/mcp")

    def test_standalone_actor_https_only(self):
        data = YAML(typ="safe").load(EXAMPLES / "substrate-egress.yaml")
        policy = parse_policy(data)
        # The absence of a ports selector means 443 for HttpsRule in v1.0.1.
        self.assertEqual(json_format.MessageToDict(policy), {"rules": [{"https": {"hostnames": [MODEL, TOOLS]}}]})


if __name__ == "__main__":
    main(verbosity=2)
