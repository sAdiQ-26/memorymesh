"""Request latency as memory grows: a diagnostic of growth, not a capacity test.

    .venv/bin/python -m eval.latency                  # 25, 100 and 250 claims
    .venv/bin/python -m eval.latency --sizes 25 500

Method (the same as the independent V2 audit): one ASGI TestClient, in-memory SQLite,
the offline extractor and embedder, one source and one version claim per entity, a fresh
database for each size. Each value is the median of seven sequential requests after one
warm-up request, in milliseconds. Network and browser time are not included.

Routes timed:
- search:  GET /query?q=lavender sunset   (no subject, nothing relevant: the search path)
- named:   GET /query?q=What Python version does Server 1 use?
- graph:   GET /graph
"""

from __future__ import annotations

import argparse
import statistics
import time
from datetime import datetime

from fastapi.testclient import TestClient

from memorymesh.api.main import create_app
from memorymesh.core.timeutil import FixedClock

NOW = datetime(2025, 9, 1)
ROUTES = {
    "search": "/query?q=lavender%20sunset",
    "named": "/query?q=What%20Python%20version%20does%20Server%201%20use%3F",
    "graph": "/graph",
}


def median_ms(client: TestClient, url: str, repeats: int = 7) -> tuple[float, dict]:
    client.get(url)  # warm-up
    times, body = [], {}
    for _ in range(repeats):
        start = time.perf_counter()
        response = client.get(url)
        times.append((time.perf_counter() - start) * 1000)
        response.raise_for_status()
        body = response.json()
    return statistics.median(times), body


def measure(size: int) -> dict[str, tuple[float, dict]]:
    app = create_app("sqlite://", clock=FixedClock(NOW))
    with TestClient(app) as client:
        items = [{"text": f"Server {i} runs Python 3.{i % 13}.",
                  "source": {"name": "inventory", "kind": "document"},
                  "event_time": "2025-01-01T00:00:00", "recorded_at": "2025-01-02T00:00:00"}
                 for i in range(1, size + 1)]
        client.post("/ingest/batch", json={"items": items}).raise_for_status()
        results = {name: median_ms(client, url) for name, url in ROUTES.items()}
    app.state.engine.dispose()
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sizes", type=int, nargs="+", default=[25, 100, 250])
    args = parser.parse_args()
    print("median ms over 7 requests after 1 warm-up (fresh in-memory database per size)")
    print(f"{'claims':>7} " + " ".join(f"{name:>8}" for name in ROUTES) + "  search answer")
    for size in args.sizes:
        results = measure(size)
        search = results["search"][1]
        outcome = ("abstained" if search.get("abstained")
                   else f"answered {len(search.get('answers', []))}")
        print(f"{size:>7} " + " ".join(f"{results[name][0]:>8.2f}" for name in ROUTES)
              + f"  {outcome}")


if __name__ == "__main__":
    main()
