"""CPU regression coverage for the private dual-GPU qualification probe."""

import copy
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import probe_dual_gpu as probe


def route(slug, index):
    model_hash = f"0x{index:064x}"
    return {
        "id": slug.split("/")[1],
        "model_hash": model_hash,
        "measured_root": model_hash,
        "decode_policy_hash": f"0x{index + 2:064x}",
        "backend_model_name": slug.upper(),
        "requested_slug": slug,
        "checkpoint_dir": f"/checkpoints/{index}",
        "precision": "BF16",
        "backend_port": 8100 + index,
        "session_port": 8600 + index,
        "enclave_key_file": f"/keys/{index}.seed",
        "gpu_ids": [f"GPU-10000000-0000-0000-0000-{index:012x}"],
        "expert_parallel": False,
        "serving_profile": {"max_model_len": 16384},
    }


def health(route):
    return {
        "ok": True,
        "model": route["backend_model_name"],
        "model_hash": route["measured_root"][2:],
        "decode_policy_hash": route["decode_policy_hash"],
        "model_identity": "measured",
        "precision": "bf16",
        "toploc": "final-norm",
        "tensor_parallel_size": 1,
        "expert_parallel": False,
        "serving_profile": route["serving_profile"],
    }


def completion(route, body):
    binding = {key: value for key, value in body["toploc"].items() if key not in ("producer", "k")}
    return {
        "model": route["backend_model_name"],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
        "toploc": {
            "source": "captured",
            "producer": "topk",
            "precision": "bf16",
            "binding": binding,
            "capture": {
                "precision": "bf16",
                "shape": [5, probe.CAPTURE_WIDTH[route["requested_slug"]]],
            },
            "lanes": [8, -7, 6, -5, 4, -3, 2, -1],
        },
    }


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.first = route(probe.SLUG_8B, 1)
        self.second = route(probe.SLUG_32B, 2)
        self.routes = self.first, self.second

    def test_routes_selected_by_slug_and_reject_overlapping_bindings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "routes.json"
            path.write_text(json.dumps([self.second, self.first]))
            self.assertEqual(probe.read_routes(path), self.routes)
            for field in ("gpu_ids", "backend_port", "session_port", "enclave_key_file"):
                with self.subTest(field=field):
                    duplicate = {**self.second, field: self.first[field]}
                    path.write_text(json.dumps([self.first, duplicate]))
                    with self.assertRaises(probe.ProbeError):
                        probe.read_routes(path)
            path.write_text(json.dumps([self.first]))
            with self.assertRaises(probe.ProbeError):
                probe.read_routes(path)

    def test_request_uses_direct_loopback_and_refuses_redirect(self):
        with patch.object(probe.http.client, "HTTPConnection") as transport:
            connection = transport.return_value
            response = connection.getresponse.return_value.__enter__.return_value
            response.status = 307
            with self.assertRaisesRegex(probe.ProbeError, "got 307"):
                probe.request(self.first, "test-bearer", "/health")
            transport.assert_called_once_with("127.0.0.1", 8101, timeout=5)
            connection.request.assert_called_once_with(
                "GET",
                "/health",
                None,
                {"Authorization": "Bearer test-bearer", "Content-Type": "application/json"},
            )
            response.read.assert_not_called()
            connection.close.assert_called_once()

    def test_dual_mode_needs_overlapping_captures_and_crossed_model_400s(self):
        parallel = Barrier(2)

        def request(route, token, path, *, body=None, expected=200):
            self.assertEqual(token, "test-bearer")
            if path == "/health":
                return health(route)
            if expected == 400:
                self.assertNotEqual(body["toploc"]["model_hash"], route["model_hash"][2:])
                return {"detail": probe.WRONG_MODEL_DETAIL}
            self.assertEqual(body["max_tokens"], 16)
            parallel.wait(timeout=2)
            return completion(route, body)

        with patch.object(probe, "request", side_effect=request) as requests:
            receipt = probe.run(self.routes, "test-bearer", eight_only=False)
        self.assertEqual(requests.call_count, 8)
        self.assertEqual(set(receipt["waves"]), {"first", "warm"})
        for wave in receipt["waves"].values():
            self.assertGreater(wave["client_request_overlap_seconds"], 0)
            self.assertEqual(len(wave["inference"]), 2)
        for evidence in receipt["waves"]["warm"]["inference"]:
            self.assertEqual(evidence["wrong_model_http_status"], 400)
            self.assertEqual(evidence["toploc"]["lanes"], [8, -7, 6, -5, 4, -3, 2, -1])

    @unittest.skipUnless(hasattr(signal, "SIGALRM"), "requires SIGALRM")
    def test_cli_timeout_reports_failure_and_exits(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "routes.json"
            path.write_text(json.dumps(self.routes))
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    """import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import probe_dual_gpu as probe

def run(*args, **kwargs):
    with ThreadPoolExecutor() as pool:
        pool.submit(Event().wait)
        signal.raise_signal(signal.SIGALRM)

probe.run = run
sys.exit(probe.main(sys.argv[1:]))
""",
                    "--routes",
                    str(path),
                ],
                cwd=Path(probe.__file__).parent,
                env={**os.environ, "INFERENCE_API_KEY": "test-bearer"},
                capture_output=True,
                text=True,
                timeout=5,
            )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertEqual(
            result.stderr, f"Private dual-GPU probe failed: {probe.RUN_LIMIT_SECONDS} s limit reached\n"
        )

    def test_failed_measured_health_prevents_inference(self):
        invalid = {**health(self.first), "model_identity": "name-hash"}
        with patch.object(probe, "request", return_value=invalid) as request:
            with self.assertRaisesRegex(probe.ProbeError, "model_identity mismatch"):
                probe.run(self.routes, "test-bearer", eight_only=False)
        request.assert_called_once_with(self.first, "test-bearer", "/health")

    def test_capture_binding_width_and_lanes_are_required(self):
        body = {"toploc": {"model_hash": self.first["model_hash"][2:]}}
        result = completion(self.first, body)
        for field, value in (
            ("source", "reference"),
            ("binding", {}),
            ("capture", {"precision": "bf16", "shape": [1, 4096]}),
            ("lanes", [1]),
        ):
            with self.subTest(field=field):
                invalid = copy.deepcopy(result)
                invalid["toploc"][field] = value
                with self.assertRaises(probe.ProbeError):
                    probe.check_inference(self.first, body["toploc"], invalid)

    def test_8b_only_requires_32b_refusal_and_sends_no_32b_http(self):
        def request(route, token, path, *, body=None):
            self.assertEqual(route, self.first)
            return health(route) if path == "/health" else completion(route, body)

        with (
            patch.object(probe, "request", side_effect=request) as requests,
            patch.object(
                probe.socket, "create_connection", side_effect=ConnectionRefusedError
            ) as connect,
        ):
            receipt = probe.run(self.routes, "test-bearer", eight_only=True)
        self.assertEqual(receipt["mode"], "8B-only")
        self.assertEqual(requests.call_count, 2)
        self.assertEqual(connect.call_count, 2)
        connect.assert_called_with(("127.0.0.1", 8102), timeout=5)
        with (
            patch.object(probe.socket, "create_connection"),
            patch.object(probe, "request") as requests,
            self.assertRaisesRegex(probe.ProbeError, "still accepting"),
        ):
            probe.run(self.routes, "test-bearer", eight_only=True)
        requests.assert_not_called()


if __name__ == "__main__":
    unittest.main()
