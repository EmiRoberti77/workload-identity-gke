#!/usr/bin/env python3
"""
Load tester for the Ollama deployment in the `ai-models` namespace.

What it does
------------
For each replica count you ask for (e.g. 1,2,4) it:
  1. scales deploy/ollama to that many replicas and waits for them to be Ready
  2. opens one `kubectl port-forward` PER POD and round-robins requests across them
     (a single `port-forward svc/...` pins to ONE pod, so it would hide any scaling gains)
  3. makes sure every pod has the model, then warms each pod up
  4. ramps concurrency (1, 2, 4, 8, ...) firing parallel /api/generate prompts for a
     fixed duration per level, measuring req/s, tokens/s, latency and errors
  5. detects where throughput stops improving (the saturation point / "max")
Finally it prints a comparison across replica counts and saves the raw results as JSON.

Uses only the Python standard library + kubectl on your PATH.

Examples
--------
  # Test at whatever replica count is running now
  python test.models.py

  # Full experiment: 1 -> 2 -> 4 replicas, then restore the original count
  python test.models.py --replicas 1,2,4

  # Heavier ramp, longer per level
  python test.models.py --replicas 1,3,6 --levels 1,2,4,8,16,32,64 --duration 30

  # Running inside the cluster (e.g. from a pod) - hit the Service directly
  python test.models.py --url http://ollama-service.ai-models.svc.cluster.local:11434
"""

from __future__ import annotations

import argparse
import itertools
import json
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

OLLAMA_PORT = 11434

PROMPTS = [
    "Explain what a Kubernetes Deployment is in two sentences.",
    "Write a haiku about container orchestration.",
    "What is the difference between a process and a thread?",
    "Give three tips for writing readable Python code.",
    "Summarize the plot of a heist movie in one paragraph.",
    "What does HTTP status code 503 mean?",
    "List five uses for a persistent volume.",
    "Describe the color blue to someone who cannot see.",
    "Why is the sky blue? Answer briefly.",
    "Translate 'good morning, how are you?' into Spanish and French.",
]


# --------------------------------------------------------------------------- kubectl helpers

def kubectl(ns: str, *args: str, timeout: float | None = 120) -> str:
    cmd = ["kubectl", "-n", ns, *args]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"`{' '.join(cmd)}` failed:\n{r.stderr.strip()}")
    return r.stdout


def ready_pods(ns: str, selector: str) -> list[str]:
    """Names of pods that are Running, Ready and not being deleted."""
    data = json.loads(kubectl(ns, "get", "pods", "-l", selector, "-o", "json"))
    pods = []
    for p in data["items"]:
        if p["metadata"].get("deletionTimestamp"):
            continue
        status = p.get("status", {})
        conds = {c["type"]: c["status"] for c in status.get("conditions", [])}
        if status.get("phase") == "Running" and conds.get("Ready") == "True":
            pods.append(p["metadata"]["name"])
    return sorted(pods)


def current_replicas(ns: str, deploy: str) -> int:
    return int(kubectl(ns, "get", "deploy", deploy, "-o", "jsonpath={.spec.replicas}"))


def cpu_limit(ns: str, deploy: str) -> int | None:
    """The Ollama container's CPU limit as whole cores (e.g. '4' or '4000m' -> 4)."""
    raw = kubectl(ns, "get", "deploy", deploy, "-o",
                  "jsonpath={.spec.template.spec.containers[0].resources.limits.cpu}").strip()
    if not raw:
        return None
    cores = float(raw[:-1]) / 1000 if raw.endswith("m") else float(raw)
    return max(1, int(cores))


def scale_to(ns: str, deploy: str, selector: str, n: int, timeout: int) -> list[str]:
    print(f"\n>>> Scaling deploy/{deploy} to {n} replica(s) ...")
    kubectl(ns, "scale", f"deploy/{deploy}", f"--replicas={n}")
    try:
        kubectl(ns, "rollout", "status", f"deploy/{deploy}", f"--timeout={timeout}s",
                timeout=timeout + 30)
    except RuntimeError as e:
        raise RuntimeError(
            f"{e}\nPods did not become Ready - probably not enough CPU/memory on the node(s).\n"
            f"Check: kubectl get pods -n {ns}  /  kubectl describe pod -n {ns} -l {selector}"
        ) from None
    deadline = time.time() + timeout
    while time.time() < deadline:  # wait for terminating pods (scale-down) to drop out
        pods = ready_pods(ns, selector)
        if len(pods) == n:
            print(f"    Ready: {', '.join(pods)}")
            return pods
        time.sleep(2)
    raise RuntimeError(f"Timed out waiting for exactly {n} ready pods")


# --------------------------------------------------------------------------- port-forwarding

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url: str, timeout: float, proc: subprocess.Popen | None = None) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"port-forward exited early (code {proc.returncode})")
        try:
            with urllib.request.urlopen(url, timeout=2):
                return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"{url} not reachable after {timeout}s")


class PortForwards:
    """One `kubectl port-forward pod/<name>` per pod, each on its own local port."""

    def __init__(self, ns: str):
        self.ns = ns
        self.procs: list[subprocess.Popen] = []

    def open(self, pods: list[str]) -> dict[str, str]:
        endpoints = {}
        for pod in pods:
            port = free_port()
            proc = subprocess.Popen(
                ["kubectl", "-n", self.ns, "port-forward", f"pod/{pod}", f"{port}:{OLLAMA_PORT}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            self.procs.append(proc)
            url = f"http://127.0.0.1:{port}"
            wait_http(f"{url}/api/tags", 30, proc)
            endpoints[pod] = url
            print(f"    port-forward {pod} -> {url}")
        return endpoints

    def close(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        self.procs.clear()


# --------------------------------------------------------------------------- ollama calls

def http_json(url: str, body: dict | None, timeout: float) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    # A fresh connection per request -> when going through a Service, kube-proxy can
    # spread requests across pods instead of pinning a keep-alive connection to one.
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def ensure_model(endpoints: dict[str, str], model: str, allow_pull: bool) -> None:
    for pod, url in endpoints.items():
        tags = http_json(f"{url}/api/tags", None, 10)
        names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
        if model in names:
            continue
        if not allow_pull:
            raise RuntimeError(f"{pod} does not have model {model} (and --no-pull was given)")
        print(f"    {pod}: pulling {model} (one-time) ...")
        http_json(f"{url}/api/pull", {"model": model, "stream": False}, 1800)


def generate(url: str, args: argparse.Namespace, prompt: str) -> int:
    options = {"num_predict": args.num_predict, "temperature": 0.7}
    if args.num_thread:
        options["num_thread"] = args.num_thread
    body = {"model": args.model, "prompt": prompt, "stream": False,
            "keep_alive": "15m", "options": options}
    resp = http_json(f"{url}/api/generate", body, args.timeout)
    return int(resp.get("eval_count", 0))


def warm_up(endpoints: dict[str, str], args: argparse.Namespace) -> None:
    """Load the model into memory on every pod so the first measured level isn't skewed."""
    print("    warming up (loading model into memory on each pod) ...")
    errors = []

    def one(item):
        pod, url = item
        try:
            generate(url, args, "Say hello.")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{pod}: {e}")

    threads = [threading.Thread(target=one, args=(it,)) for it in endpoints.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise RuntimeError("Warm-up failed:\n  " + "\n  ".join(errors))


# --------------------------------------------------------------------------- load test

@dataclass
class LevelResult:
    concurrency: int
    ok: int
    errors: int
    elapsed_s: float
    req_per_s: float
    tokens_per_s: float
    p50_s: float
    p95_s: float
    max_s: float
    per_pod: dict[str, int]
    sample_error: str | None = None

    @property
    def error_rate(self) -> float:
        total = self.ok + self.errors
        return self.errors / total if total else 0.0


@dataclass
class ReplicaRun:
    replicas: int
    pods: list[str]
    levels: list[LevelResult] = field(default_factory=list)
    saturated_at: int | None = None  # concurrency where throughput stopped improving

    @property
    def peak(self) -> LevelResult | None:
        return max(self.levels, key=lambda l: l.req_per_s) if self.levels else None


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * pct / 100
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def run_level(endpoints: dict[str, str], concurrency: int, args: argparse.Namespace) -> LevelResult:
    targets = itertools.cycle(list(endpoints.items()))
    target_lock = threading.Lock()
    lock = threading.Lock()
    latencies: list[float] = []
    tokens = 0
    errors = 0
    sample_error: str | None = None
    per_pod: dict[str, int] = {p: 0 for p in endpoints}

    start = time.perf_counter()
    stop_at = start + args.duration

    def worker(wid: int) -> None:
        nonlocal tokens, errors, sample_error
        i = wid
        while time.perf_counter() < stop_at:
            with target_lock:
                pod, url = next(targets)
            prompt = PROMPTS[i % len(PROMPTS)]
            i += concurrency
            t0 = time.perf_counter()
            try:
                n_tok = generate(url, args, prompt)
                dt = time.perf_counter() - t0
                with lock:
                    latencies.append(dt)
                    tokens += n_tok
                    per_pod[pod] += 1
            except Exception as e:  # noqa: BLE001
                with lock:
                    errors += 1
                    if sample_error is None:
                        sample_error = f"{type(e).__name__}: {e}"[:200]

    def ticker() -> None:
        while not done.is_set():
            with lock:
                ok, err = len(latencies), errors
            el = time.perf_counter() - start
            print(f"\r    c={concurrency:<4} {el:5.1f}s  done={ok:<5} err={err:<4}", end="", flush=True)
            done.wait(1)

    done = threading.Event()
    tick = threading.Thread(target=ticker, daemon=True)
    tick.start()
    workers = [threading.Thread(target=worker, args=(w,), daemon=True) for w in range(concurrency)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    elapsed = time.perf_counter() - start  # includes requests still in flight at the deadline
    done.set()
    tick.join()
    print("\r" + " " * 60 + "\r", end="")

    return LevelResult(
        concurrency=concurrency,
        ok=len(latencies),
        errors=errors,
        elapsed_s=round(elapsed, 2),
        req_per_s=round(len(latencies) / elapsed, 3),
        tokens_per_s=round(tokens / elapsed, 1),
        p50_s=round(percentile(latencies, 50), 2),
        p95_s=round(percentile(latencies, 95), 2),
        max_s=round(max(latencies, default=0.0), 2),
        per_pod=per_pod,
        sample_error=sample_error,
    )


def print_level_header() -> None:
    print(f"    {'conc':>5} {'ok':>6} {'err':>5} {'req/s':>8} {'tok/s':>8} "
          f"{'p50 s':>7} {'p95 s':>7} {'max s':>7}  gain")


def print_level(r: LevelResult, gain: float | None) -> None:
    g = "" if gain is None else f"{gain:+.0%}"
    print(f"    {r.concurrency:>5} {r.ok:>6} {r.errors:>5} {r.req_per_s:>8.2f} {r.tokens_per_s:>8.1f} "
          f"{r.p50_s:>7.2f} {r.p95_s:>7.2f} {r.max_s:>7.2f}  {g}")
    if r.sample_error:
        print(f"          error sample: {r.sample_error}")


def ramp(run: ReplicaRun, endpoints: dict[str, str], args: argparse.Namespace) -> None:
    print(f"    ramping concurrency {args.levels} for {args.duration}s each")
    print_level_header()
    best = 0.0
    flat_levels = 0
    for c in args.levels:
        r = run_level(endpoints, c, args)
        gain = (r.req_per_s / best - 1) if best > 0 else None
        print_level(r, gain)
        run.levels.append(r)

        if r.error_rate > 0.5:
            print("    >50% errors - stopping ramp for this replica count")
            break
        if best > 0 and r.req_per_s < best * (1 + args.gain):
            flat_levels += 1
            if run.saturated_at is None:
                run.saturated_at = run.levels[-2].concurrency
            if flat_levels >= args.patience:
                print(f"    throughput flat for {flat_levels} level(s) - saturated, moving on")
                break
        else:
            flat_levels = 0
            run.saturated_at = None  # it recovered and kept climbing
        best = max(best, r.req_per_s)

    pk = run.peak
    if pk:
        where = (f"saturated around concurrency {run.saturated_at}" if run.saturated_at
                 else "did NOT saturate - try higher --levels")
        print(f"    PEAK: {pk.req_per_s:.2f} req/s, {pk.tokens_per_s:.0f} tok/s "
              f"at concurrency {pk.concurrency} ({where})")


# --------------------------------------------------------------------------- reporting

def print_summary(runs: list[ReplicaRun]) -> None:
    runs = [r for r in runs if r.peak]
    if not runs:
        return
    base = runs[0].peak.req_per_s
    print("\n" + "=" * 78)
    print("SUMMARY - does adding replicas raise the ceiling?")
    print("=" * 78)
    print(f"{'replicas':>8} {'peak req/s':>11} {'peak tok/s':>11} {'@conc':>6} "
          f"{'p95 @peak':>10} {'saturated@':>11} {'speedup':>8}")
    for r in runs:
        pk = r.peak
        sat = str(r.saturated_at) if r.saturated_at else "-"
        print(f"{r.replicas:>8} {pk.req_per_s:>11.2f} {pk.tokens_per_s:>11.0f} {pk.concurrency:>6} "
              f"{pk.p95_s:>9.2f}s {sat:>11} {pk.req_per_s / base:>7.2f}x")

    # ASCII chart: throughput vs concurrency for each replica count
    top = max(l.req_per_s for r in runs for l in r.levels) or 1
    width = 40
    print("\nThroughput (req/s) by concurrency:")
    for r in runs:
        print(f"  replicas={r.replicas}")
        for l in r.levels:
            bar = "#" * max(1, round(l.req_per_s / top * width)) if l.req_per_s else ""
            print(f"    c={l.concurrency:<4} {bar:<{width}} {l.req_per_s:.2f}")

    # Distribution check for the last run - confirms requests really spread across pods
    last = runs[-1].peak
    if len(last.per_pod) > 1:
        print("\nRequests per pod at peak (should be roughly even):")
        for pod, n in last.per_pod.items():
            print(f"    {pod}: {n}")


def save(runs: list[ReplicaRun], args: argparse.Namespace) -> Path:
    out_dir = Path(__file__).resolve().parent / "results"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"loadtest-{datetime.now():%Y%m%d-%H%M%S}.json"
    payload = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "config": {k: v for k, v in vars(args).items()},
        "runs": [asdict(r) for r in runs],
    }
    path.write_text(json.dumps(payload, indent=2))
    return path


# --------------------------------------------------------------------------- main

def int_list(s: str) -> list[int]:
    return [int(x) for x in s.split(",") if x.strip()]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Parallel prompt load test for Ollama on Kubernetes",
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--namespace", "-n", default="ai-models")
    p.add_argument("--deployment", default="ollama")
    p.add_argument("--selector", default="app=ollama", help="label selector for the Ollama pods")
    p.add_argument("--model", default="qwen2.5:0.5b")
    p.add_argument("--replicas", type=int_list, default=None,
                   help="comma list of replica counts to test, e.g. 1,2,4 (default: current count, no scaling)")
    p.add_argument("--levels", type=int_list, default=[1, 2, 4, 8, 16, 32],
                   help="comma list of concurrency levels (parallel threads)")
    p.add_argument("--duration", type=float, default=20, help="seconds per concurrency level")
    p.add_argument("--num-predict", type=int, default=64,
                   help="max tokens generated per request (keeps each request's work comparable)")
    p.add_argument("--num-thread", type=int, default=None,
                   help="Ollama CPU threads per request (default: the pod's CPU limit; 0 = let Ollama decide). "
                        "Ollama sees every core on the node, so without this it over-subscribes and gets "
                        "CPU-throttled by the pod limit")
    p.add_argument("--timeout", type=float, default=180, help="per-request timeout in seconds")
    p.add_argument("--gain", type=float, default=0.10,
                   help="a level counts as 'no improvement' if req/s rises less than this fraction")
    p.add_argument("--patience", type=int, default=2,
                   help="stop ramping after this many consecutive levels with no improvement")
    p.add_argument("--rollout-timeout", type=int, default=300)
    p.add_argument("--url", default=None,
                   help="hit this URL directly instead of per-pod port-forwards (use when running in-cluster)")
    p.add_argument("--no-pull", action="store_true", help="fail instead of pulling a missing model")
    p.add_argument("--no-restore", action="store_true",
                   help="leave the deployment at the last tested replica count")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    ns, deploy, sel = args.namespace, args.deployment, args.selector

    try:
        original = current_replicas(ns, deploy)
    except Exception as e:  # noqa: BLE001
        print(f"Cannot read deploy/{deploy} in namespace {ns}: {e}", file=sys.stderr)
        return 1

    if args.num_thread is None:
        args.num_thread = cpu_limit(ns, deploy)
    print(f"Ollama num_thread per request: {args.num_thread or 'Ollama default'}")

    plan = args.replicas or [original]
    print(f"Ollama load test | ns={ns} deploy={deploy} model={args.model} | "
          f"replicas plan={plan} (currently {original})")
    if args.url:
        print(f"Direct URL mode: {args.url}")

    runs: list[ReplicaRun] = []
    pf = PortForwards(ns)
    scaled = False
    try:
        for n in plan:
            try:
                if args.replicas and (n != current_replicas(ns, deploy) or len(ready_pods(ns, sel)) != n):
                    pods = scale_to(ns, deploy, sel, n, args.rollout_timeout)
                    scaled = True
                else:
                    pods = ready_pods(ns, sel)
                    print(f"\n>>> Using {len(pods)} ready pod(s): {', '.join(pods)}")
                if not pods:
                    raise RuntimeError("no ready pods")

                endpoints = {"service": args.url.rstrip("/")} if args.url else pf.open(pods)
                ensure_model(endpoints, args.model, not args.no_pull)
                warm_up(endpoints, args)

                run = ReplicaRun(replicas=len(pods), pods=pods)
                runs.append(run)
                ramp(run, endpoints, args)
            except RuntimeError as e:
                print(f"\n!!! Skipping replicas={n}: {e}")
            finally:
                pf.close()
    except KeyboardInterrupt:
        print("\nInterrupted.")
    finally:
        pf.close()
        if scaled and not args.no_restore:
            try:
                print(f"\n>>> Restoring deploy/{deploy} to {original} replica(s)")
                kubectl(ns, "scale", f"deploy/{deploy}", f"--replicas={original}")
            except Exception as e:  # noqa: BLE001
                print(f"    restore failed: {e}")

    print_summary(runs)
    if runs:
        print(f"\nRaw results saved to {save(runs, args)}")
    return 0 if runs else 1


if __name__ == "__main__":
    sys.exit(main())
