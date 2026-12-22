"""Eval of `/v1/ring-design/analyze` against the real Claude API (costs money, needs a key).

Calls the analyzer in-process (no server, no S3 access): settings come from `services/lightrag/.env`
plus the environment; only LLM_API_KEY / LLM_BASE_URL and RING_DESIGN_* are used for the calls.

    cd services/lightrag
    .venv/Scripts/python eval/ring_design_eval.py                 # all cases
    .venv/Scripts/python eval/ring_design_eval.py --only ba-       # ids starting with "ba-"
    .venv/Scripts/python eval/ring_design_eval.py --repeat 3       # stability (same case 3 times)

Prints one line per case, then accuracy (status, restricted topics, overall), latency and tokens.
Writes every response to eval/out/ring_design_<timestamp>.json (eval/out/ is gitignored).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SERVICE = HERE.parent
sys.path.insert(0, str(SERVICE))

from dotenv import dotenv_values  # noqa: E402

from app.core.config import load_settings  # noqa: E402
from app.core.errors import ServiceError  # noqa: E402
from app.ring_design.designer import ClaudeRingDesigner  # noqa: E402
from app.ring_design.models import RingDesignRequest  # noqa: E402


class UsageRecorder:
    """Wraps the SDK client to keep `usage` of every call (the designer does not expose it)."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self.usages: list[Any] = []
        self.messages = self

    async def create(self, **params: Any) -> Any:
        response = await self._client.messages.create(**params)
        self.usages.append(getattr(response, "usage", None))
        return response

    async def close(self) -> None:
        await self._client.close()


def check(expect: dict[str, Any], data: dict[str, Any]) -> list[str]:
    """Returns the failed expectations (empty = pass)."""
    fails: list[str] = []
    status = expect.get("status")
    if status and data["status"] != status:
        fails.append(f"status {data['status']} != {status}")
    if "topics" in expect and sorted(data["restrictedTopics"]) != sorted(expect["topics"]):
        fails.append(f"topics {data['restrictedTopics']} != {expect['topics']}")
    if "multiMaterial" in expect and data["multiMaterial"] != expect["multiMaterial"]:
        fails.append(f"multiMaterial {data['multiMaterial']}")
    injection = data["flags"]["promptInjection"]
    if "promptInjection" in expect and injection != expect["promptInjection"]:
        fails.append(f"promptInjection {injection}")
    if "language" in expect and data["language"] != expect["language"]:
        fails.append(f"language {data['language']}")
    if "adjustments" in expect and len(data["spec"]["detailAdjustments"]) < expect["adjustments"]:
        fails.append(f"detailAdjustments {data['spec']['detailAdjustments']}")
    if "questionField" in expect:
        fields = [q["field"] for q in data["questions"]]
        if expect["questionField"] not in fields:
            fails.append(f"questions {fields} lack {expect['questionField']}")
    for key, want in expect.get("spec", {}).items():
        name = key.rstrip("~")
        got = data["spec"].get(name)
        if key.endswith("~"):
            ok = isinstance(got, str) and want.lower() in got.lower()
        elif want == "*":
            ok = got not in (None, "", [])
        else:
            ok = got == want
        if not ok:
            fails.append(f"spec.{name}={got!r}")
    return fails


async def run(args: argparse.Namespace) -> int:
    env = {k: v for k, v in dotenv_values(SERVICE / ".env").items() if v is not None}
    env.update(os.environ)
    settings = load_settings(env)
    if settings.llm_provider != "anthropic":
        print("LLM_PROVIDER must be anthropic for the ring design route.")
        return 2
    designer = ClaudeRingDesigner(settings)
    recorder = UsageRecorder(designer._client)  # noqa: SLF001 - eval only
    designer._client = recorder  # noqa: SLF001

    cases = json.loads((HERE / "ring_design_cases.json").read_text(encoding="utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"].startswith(args.only)]
    print(
        f"model={settings.ring_design_model} effort={settings.ring_design_effort} "
        f"thinking={settings.ring_design_thinking} cases={len(cases)} x{args.repeat}\n"
    )

    results: list[dict[str, Any]] = []
    latencies: list[int] = []
    for case in cases:
        for attempt in range(args.repeat):
            request = RingDesignRequest.model_validate(case["input"])
            started = time.monotonic()
            try:
                data = await designer.analyze(request)
                fails = check(case["expect"], data)
            except ServiceError as exc:
                data = {"error": exc.failure_code, "message": exc.message}
                fails = [exc.failure_code]
            latency = int((time.monotonic() - started) * 1000)
            latencies.append(latency)
            label = "PASS" if not fails else "FAIL"
            suffix = f" #{attempt + 1}" if args.repeat > 1 else ""
            print(f"{label} {case['id']}{suffix} ({latency} ms) {'; '.join(fails)}")
            results.append({"id": case["id"], "fails": fails, "latencyMs": latency, "data": data})

    await designer.aclose()
    total = len(results)
    passed = sum(1 for r in results if not r["fails"])
    status_ok = sum(1 for r in results if not any(f.startswith("status") for f in r["fails"]))
    topics_ok = sum(1 for r in results if not any(f.startswith("topics") for f in r["fails"]))
    usages = [u for u in recorder.usages if u is not None]
    print(
        f"\npassed {passed}/{total} | status ok {status_ok}/{total} | topics ok {topics_ok}/{total}"
    )
    if latencies:
        ordered = sorted(latencies)
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        print(f"latency median {int(statistics.median(latencies))} ms, p95 {p95} ms")
    if usages:
        fields = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        sums = {f: sum(getattr(u, f, 0) or 0 for u in usages) for f in fields}
        out_tokens = sum(getattr(u, "output_tokens", 0) or 0 for u in usages)
        print(
            f"tokens: input {sums['input_tokens']}, cache read {sums['cache_read_input_tokens']}, "
            f"cache write {sums['cache_creation_input_tokens']}, output {out_tokens}"
        )

    out_dir = HERE / "out"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"ring_design_{datetime.now():%Y%m%d_%H%M%S}.json"
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"responses: {out}")
    return 0 if passed == total else 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--only", help="run case ids starting with this prefix")
    parser.add_argument("--repeat", type=int, default=1, help="runs per case")
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
