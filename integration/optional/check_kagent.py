"""Replay the pinned Go client against the guarded MCP server and LiteLLM."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from test_chat_ingress import live_gateway
from test_mcp_wire import live_tools
from verify import MASTER_KEY


def main(client):
    statuses = []
    with live_tools(statuses=statuses) as (tools, calls), live_gateway(
        policy_settings={"dlp_agent_mode": True}
    ) as gateway:
        port, provider, probe = gateway
        subprocess.run([client, f"http://127.0.0.1:{tools}/mcp", f"http://127.0.0.1:{port}/v1"],
                       env={"MOCK_CLIENT_KEY": MASTER_KEY}, check=True, timeout=60)
        if statuses[-4:] != [200] * 4:
            raise RuntimeError(f"unexpected MCP status codes {statuses}")
        if calls != ["README.md", "private.txt", "README.md"]:
            raise RuntimeError("MCP dispatched unexpected calls")
        if probe.entered != 2 or provider.snapshot()[0] != 2 or probe.completed != 4:
            raise RuntimeError(f"unexpected model requests: {probe.entered}/{probe.completed}, {provider.snapshot()}")
        if provider.last_body["messages"][-1]["content"] != "public text":
            raise RuntimeError("unexpected provider context")
        print("kagent v1.0.1: 4 reads, 3 dispatched, 2 results released. "
              "4 model calls including SSE, 2 reached provider.")


if __name__ == "__main__":
    main(sys.argv[1])
