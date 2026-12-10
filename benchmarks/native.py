import subprocess
import time
from tempfile import TemporaryFile

import psutil

from load import ROOT, payload


def native(size, rules, gap, dense, concurrency, seconds, reference=False):
    cmd = [str(ROOT / "target/release/examples/load"), str(rules), str(gap), str(concurrency), str(seconds)]
    if reference:
        cmd.append("reference")
    return measure(cmd, payload(size, dense), seconds)


def measure(cmd, data, seconds, env=None):
    """Sample a native or embedded scanner speaking the load driver protocol."""
    with TemporaryFile() as source:
        source.write(data)
        source.seek(0)
        with subprocess.Popen(cmd, stdin=source, stdout=subprocess.PIPE, text=True, env=env) as child:
            try:
                if child.stdout.readline().strip() != "ready":
                    raise RuntimeError("native benchmark failed before warm-up")
                proc = psutil.Process(child.pid)
                before = proc.cpu_times()
                idle = peak = proc.memory_info().rss
                deadline = time.monotonic() + seconds + .1
                while time.monotonic() < deadline:
                    peak = max(peak, proc.memory_info().rss)
                    time.sleep(.01)
                line = child.stdout.readline()
                after = proc.cpu_times()
                peak = max(peak, proc.memory_info().rss)
                operations, wall, samples, p50, p95, p99 = map(float, line.split(","))
                cpu = after.user + after.system - before.user - before.system
                if child.wait(timeout=5):
                    raise RuntimeError("native benchmark exited unsuccessfully")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
    return {"operations": int(operations), "latency_samples": int(samples), "wall_s": wall, "ops_s": operations / wall,
            "p50_us": p50 / 1000, "p95_us": p95 / 1000, "p99_us": p99 / 1000,
            "cpu_s": cpu, "cpu_cores": cpu / wall, "cpu_us_op": cpu * 1e6 / operations,
            "idle_rss_bytes": idle, "sampled_peak_rss_bytes": peak}
