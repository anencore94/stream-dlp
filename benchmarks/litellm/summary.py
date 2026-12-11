"""Render paired allowed loopback runs from one report into a CI summary."""
import json
import sys
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_text())
rows = report["measurements"]
print(f"### {report['route']} · {report['package']} · {report['profile']}")
for arm, proof in report["contract"].items():
    denies = [p for p in proof if p["status"] == 400]
    print(f"* {arm}: {len(proof)-len(denies)} allowed, {len(denies)} denied, "
          f"{sum(p['mock_bytes'] for p in denies)} denied bytes at the provider.")
if "messages_routing_probe" in report:
    print("* Messages host with the same model and body: " +
          " → ".join(p["header"] for p in report["messages_routing_probe"].values()))
print("\nAllowed requests, closed-loop. JSON artifacts also contain blocked and unsupported cases.\n")
print("| Input | KiB | Clients | Baseline p50 ms | Guarded p50 ms | Guarded p95 ms | "
      "Guarded p99 ms | Checks/s | CPU ms/req | Peak RSS MiB |")
print("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
baseline = {(r["field"], r["field_bytes"], r["clients"]): r for r in rows if
            r["arm"] == "baseline" and not r["fixture_hit"]}
for r in rows:
    if r["arm"] == "guarded" and not r["expected_block"] and not r["fixture_hit"]:
        b = baseline[r["field"], r["field_bytes"], r["clients"]]
        print(f"| {r['field']} | {r['field_bytes']//1024} | {r['clients']} | {b['p50_ms']:.3f} | "
              f"{r['p50_ms']:.3f} | {r['p95_ms']:.3f} | {r['p99_ms']:.3f} | {r['requests_s']:.1f} | "
              f"{r['cpu_ms_per_request']:.2f} | {r['sampled_peak_rss_mib']:.1f} |")
