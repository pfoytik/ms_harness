"""
Ishigami test adapter: y = sin(x1) + a*sin(x2)^2 + b*x3^4*sin(x1), x_i in [-pi, pi].
Deterministic, millisecond-fast, with known Sobol' indices — used to test the
harness itself (e.g. resume). Optional extra inert inputs via adapter_config.n_dummy.
"""
import json
import math
import tempfile


def discover_inputs(adapter_config: dict) -> list[dict]:
    n = 3 + int(adapter_config.get("n_dummy", 0))
    return [{"id": f"x{i + 1}", "description": f"Ishigami input {i + 1}" + (" (inert)" if i >= 3 else ""),
             "type": "float", "range": [-math.pi, math.pi], "nominal": 0.0} for i in range(n)]


def process(scenario: dict, adapter_config: dict) -> str:
    f = tempfile.NamedTemporaryFile("w", suffix=".json", prefix="ishigami_", delete=False)
    json.dump({"x": scenario, "a": adapter_config.get("a", 7.0), "b": adapter_config.get("b", 0.1)}, f)
    f.close()
    return f.name
