#!/usr/bin/env python3
"""Exercise the two provisioned Qwen backends over their private loopback ports."""

import argparse
import hashlib
import http.client
import json
import os
import re
import signal
import socket
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, BrokenBarrierError

SLUG_8B = "qwen/qwen3-8b"
SLUG_32B = "qwen/qwen3-32b-fp8"
PROMPTS = {
    SLUG_8B: "The capital of France is",
    SLUG_32B: "The capital of Japan is",
}
HASH = re.compile(r"0x[0-9a-f]{64}")
GPU = re.compile(r"GPU-[0-9a-f-]{36}", re.IGNORECASE)
CAPTURE_WIDTH = {SLUG_8B: 4096, SLUG_32B: 5120}
MAX_JSON_BYTES = 64 * 1024
MAX_TOKENS = 16
LANE_COUNT = 8
FINAL_NORM = 0xFFFFFFFF
CHAT_PATH = "/v1/chat/completions"
WRONG_MODEL_DETAIL = "toploc.model_hash does not match loaded model"
RUN_LIMIT_SECONDS = 560


class ProbeError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise ProbeError(message)


def read_routes(path):
    with path.open("rb") as source:
        raw = source.read(MAX_JSON_BYTES + 1)
    require(len(raw) <= MAX_JSON_BYTES, "route file exceeds the size limit")
    rows = json.loads(raw)
    require(isinstance(rows, list) and len(rows) == 2, "expected exactly two provisioned routes")
    routes = {}
    for row in rows:
        require(isinstance(row, dict), "invalid route")
        slug = row.get("requested_slug")
        require(
            isinstance(slug, str) and slug in PROMPTS and slug not in routes,
            "expected Qwen3 8B and Qwen3 32B FP8 routes",
        )
        for name in ("model_hash", "measured_root", "decode_policy_hash"):
            value = row.get(name)
            require(
                isinstance(value, str) and HASH.fullmatch(value) and int(value, 16),
                f"{slug}: invalid {name}",
            )
        require(row["model_hash"] == row["measured_root"], f"{slug}: model root mismatch")
        for name in ("backend_port", "session_port"):
            port = row.get(name)
            require(type(port) is int and 1024 <= port <= 65535, f"{slug}: invalid {name}")
        for name in ("id", "backend_model_name", "checkpoint_dir", "enclave_key_file"):
            value = row.get(name)
            require(
                isinstance(value, str) and value and value.strip() == value,
                f"{slug}: invalid {name}",
            )
        for name in ("checkpoint_dir", "enclave_key_file"):
            require(Path(row[name]).is_absolute(), f"{slug}: invalid {name}")
        ids = row.get("gpu_ids")
        require(
            isinstance(ids, list)
            and len(ids) == 1
            and isinstance(ids[0], str)
            and GPU.fullmatch(ids[0]),
            f"{slug}: expected a single GPU UUID",
        )
        require(
            row.get("precision") == "BF16"
            and row.get("expert_parallel") is False
            and (row.get("serving_profile") is None or isinstance(row["serving_profile"], dict))
            and "serving_profile" in row,
            f"{slug}: expected a BF16 single-GPU serving profile",
        )
        routes[slug] = row
    first, second = routes[SLUG_8B], routes[SLUG_32B]
    for name in ("id", "model_hash", "checkpoint_dir", "backend_model_name", "enclave_key_file"):
        require(first[name] != second[name], f"ready routes share {name}")
    require(first["gpu_ids"][0].lower() != second["gpu_ids"][0].lower(), "ready routes share a GPU")
    ports = {row[name] for row in routes.values() for name in ("backend_port", "session_port")}
    require(len(ports) == 4, "ready routes share a local port")
    return first, second


def request(route, token, path, *, body=None, expected=200):
    # HTTPConnection sends directly to loopback, ignoring proxy settings and redirects.
    connection = http.client.HTTPConnection(
        "127.0.0.1", route["backend_port"], timeout=5 if body is None else 130
    )
    try:
        connection.request(
            "GET" if body is None else "POST",
            path,
            None if body is None else json.dumps(body),
            {"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        )
        with connection.getresponse() as response:
            require(
                response.status == expected,
                f"{path}: expected HTTP {expected}, got {response.status}",
            )
            raw = response.read(MAX_JSON_BYTES + 1)
            require(len(raw) <= MAX_JSON_BYTES, f"{path}: response exceeds the size limit")
            payload = json.loads(raw)
            require(isinstance(payload, dict), f"{path}: expected a JSON object")
            return payload
    finally:
        connection.close()


def check_health(route, token):
    health = request(route, token, "/health")
    expected = {
        "ok": True,
        "model": route["backend_model_name"],
        "model_identity": "measured",
        "precision": "bf16",
        "toploc": "final-norm",
        "tensor_parallel_size": 1,
        "expert_parallel": False,
        "serving_profile": route["serving_profile"],
    }
    for field, value in expected.items():
        actual = health.get(field)
        require(type(actual) is type(value) and actual == value, f"/health: {field} mismatch")
    for field in ("model_hash", "decode_policy_hash"):
        actual = health.get(field)
        require(
            isinstance(actual, str) and actual.removeprefix("0x") == route[field][2:],
            f"/health: {field} mismatch",
        )
    return {
        **expected,
        "model_hash": route["model_hash"],
        "decode_policy_hash": route["decode_policy_hash"],
        "gpu_id": route["gpu_ids"][0],
    }


def infer(route, token, wave, barrier=None, wrong_model=None):
    slug = route["requested_slug"]
    prompt = PROMPTS[slug]
    binding = {
        "task_hash": hashlib.sha256(f"private-dual-gpu:{uuid.uuid4()}".encode()).hexdigest(),
        "model_hash": route["model_hash"][2:],
        "decode_policy_hash": route["decode_policy_hash"][2:],
        "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
        "seed": "01" * 32,
        "turn": 0,
        "precision": "bf16",
        "layer_index": FINAL_NORM,
    }
    body = {
        "prompt": prompt,
        "model": route["backend_model_name"],
        "max_tokens": MAX_TOKENS,
        "toploc": {**binding, "producer": "topk", "k": LANE_COUNT},
    }
    try:
        if barrier is not None:
            barrier.wait(timeout=5)
        started = time.monotonic()
        result = request(route, token, CHAT_PATH, body=body)
        finished = time.monotonic()
        evidence = check_inference(route, binding, result)
        if wrong_model is not None:
            crossed = {
                **body,
                "toploc": {**body["toploc"], "model_hash": wrong_model[2:]},
            }
            refusal = request(route, token, CHAT_PATH, body=crossed, expected=400)
            require(
                refusal.get("detail") == WRONG_MODEL_DETAIL, "wrong-model rejection detail mismatch"
            )
            evidence["wrong_model_http_status"] = 400
    except (BrokenBarrierError, OSError, http.client.HTTPException, ValueError) as error:
        reason = str(error) if isinstance(error, ProbeError) else type(error).__name__
        raise ProbeError(f"{wave} {slug}: {reason}") from None
    return started, finished, {**evidence, "elapsed_seconds": round(finished - started, 3)}


def check_inference(route, binding, result):
    require(result.get("model") == route["backend_model_name"], "completion model mismatch")
    usage = result.get("usage")
    require(isinstance(usage, dict), "missing native usage")
    prompt_count = usage.get("prompt_tokens")
    completion_count = usage.get("completion_tokens")
    require(
        type(prompt_count) is int
        and prompt_count > 0
        and type(completion_count) is int
        and 0 < completion_count <= MAX_TOKENS,
        "invalid native token counts",
    )
    toploc = result.get("toploc")
    require(
        isinstance(toploc, dict)
        and toploc.get("source") == "captured"
        and toploc.get("producer") == "topk"
        and toploc.get("precision") == "bf16"
        and toploc.get("binding") == binding,
        "missing or mismatched captured TOPLOC binding",
    )
    capture = toploc.get("capture")
    require(
        isinstance(capture, dict)
        and capture.get("precision") == "bf16"
        and capture.get("shape") == [prompt_count, CAPTURE_WIDTH[route["requested_slug"]]],
        "TOPLOC capture does not cover the native prompt at the checkpoint width",
    )
    lanes = toploc.get("lanes")
    require(
        isinstance(lanes, list)
        and len(lanes) == LANE_COUNT
        and all(type(value) is int and -32768 <= value <= 32767 for value in lanes),
        "missing or invalid TOPLOC lanes",
    )
    return {
        "route": route["requested_slug"],
        "model": route["backend_model_name"],
        "gpu_id": route["gpu_ids"][0],
        "usage": {"prompt_tokens": prompt_count, "completion_tokens": completion_count},
        "toploc": {
            "source": "captured",
            "binding": binding,
            "capture": capture["shape"],
            "lanes": lanes,
        },
    }


def require_32b_stopped(route):
    try:
        with socket.create_connection(("127.0.0.1", route["backend_port"]), timeout=5):
            raise ProbeError("32B backend port is still accepting connections")
    except ConnectionRefusedError:
        return


def run(routes, token, *, eight_only):
    first, second = routes
    if eight_only:
        require_32b_stopped(second)
        health = check_health(first, token)
        _, _, evidence = infer(first, token, "8B-only")
        require_32b_stopped(second)
        return {
            "mode": "8B-only",
            "32b_loopback_port": "connection refused",
            "health": {SLUG_8B: health},
            "inference": evidence,
        }

    health = {}
    for route in routes:
        try:
            health[route["requested_slug"]] = check_health(route, token)
        except ProbeError as error:
            raise ProbeError(f"{route['requested_slug']}: {error}") from None
    waves = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for wave in ("first", "warm"):
            barrier = Barrier(2)
            pending = [
                pool.submit(
                    infer,
                    route,
                    token,
                    wave,
                    barrier,
                    other["model_hash"] if wave == "warm" else None,
                )
                for route, other in ((first, second), (second, first))
            ]
            attempts = [future.result() for future in pending]
            overlap = min(end for _, end, _ in attempts) - max(start for start, _, _ in attempts)
            require(overlap > 0, f"{wave}: requests did not overlap")
            waves[wave] = {
                "client_request_overlap_seconds": round(overlap, 6),
                "inference": [evidence for _, _, evidence in attempts],
            }
    return {"mode": "dual-GPU", "health": health, "waves": waves}


def abort_on_timeout(_signum, _frame):
    message = f"Private dual-GPU probe failed: {RUN_LIMIT_SECONDS} s limit reached\n"
    os.write(2, message.encode())
    # A hung executor thread must not delay process exit.
    os._exit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--routes", type=Path, required=True, help="provision-ready route JSON")
    parser.add_argument("--8b-only", dest="eight_only", action="store_true")
    args = parser.parse_args(argv)
    try:
        token = os.environ.get("INFERENCE_API_KEY", "")
        require(
            re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token),
            "set the host-local INFERENCE_API_KEY bearer token",
        )
        routes = read_routes(args.routes)
        # Cap the entire CLI run even if a peer continually drips response bytes.
        previous = signal.signal(signal.SIGALRM, abort_on_timeout)
        signal.alarm(RUN_LIMIT_SECONDS)
        try:
            receipt = run(routes, token, eight_only=args.eight_only)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        print(json.dumps(receipt, indent=2))
    except (OSError, http.client.HTTPException, ValueError) as error:
        reason = str(error) if isinstance(error, ProbeError) else type(error).__name__
        print(f"Private dual-GPU probe failed: {reason}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
