"""Compare three installed Python modes on identical synthetic byte chunks."""
import json
import platform
import statistics
import time
from streamredact import Scanner


def measure():
    scanner = Scanner([r"DEMO-[0-9]{6}"])
    for spacing in (64, 4096):
        raw = (b"x" * (spacing - 11) + b"DEMO-123456") * (1048576 // spacing)
        for size in (256, 16384):
            chunks = [raw[i:i+size] for i in range(0, len(raw), size)]
            for mode, options in (("delete", {}), ("count", {"count": True}), ("mark", {"replacement": b"[ID]"})):
                expected = raw.replace(b"DEMO-123456", options.get("replacement", b""))
                timings = []
                for _ in range(6):
                    start = time.perf_counter_ns()
                    field = scanner.redactor(**options)
                    output = b"".join(map(field.push, chunks)) + field.finish()
                    timings.append(time.perf_counter_ns()-start)
                    if output != expected or (mode != "delete" and field.replacements != len(raw)//spacing):
                        raise RuntimeError("output or group count mismatch")
                yield dict(mode=mode, chunk=size, spacing=spacing, trials_ns=timings[1:],
                           median_ms=statistics.median(timings[1:])/1e6)


if __name__ == "__main__":
    print(json.dumps(dict(system=platform.system(), arch=platform.machine(), cases=list(measure()))))
