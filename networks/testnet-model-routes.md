# Serve one or two models from one miner

One Testnet miner account can serve two independently qualified models. Each has its own session signing key, HTTPS endpoint and measured backend. One worker coordinates transactions for the account. Its stake, bond, calibration, offer nonces and reservation capacity are shared. Adding a model does not double the capacity you can sell.

**Which setup can I use?** The [public OCI release guide](testnet-oci-models.md)
provides the actual Qwen3 weights, signed proof bundles, verifier and worker image,
plus a catalog generator for one or two GPU routes. For the older published
single-model miner pack, follow [Run a FLOP miner](https://docs.flop.network/docs/run-miner?network=testnet).
The older pack does not include this OCI provisioner. Paid Testnet qualification
of the two-model HDR5 miner remains open. Keep an existing miner on its qualified
configuration until its worker, mailbox, admission writer and broker support
independent model routes.

## Try both models on public Testnet

Anyone can check discovery without an API key. Run this in Bash with `curl` and `jq`. The command fails if either model is missing and prints the miner addresses cited as price sources under both model IDs.

```bash
set -o pipefail
BROKER=https://broker.testnet.flop.network
curl -fsS "$BROKER/v1/models" | jq -e '
  [.data[] | select(.id == "qwen/qwen3-8b" or .id == "qwen/qwen3-32b-fp8")
    | {id, miners: ([.["x-flop"].price_sources[]?.miner_address] | unique)}]
  | if (map(.id) | unique | length) != 2 then error("one or both model IDs are missing")
    else {model_ids: map(.id), shared_price_sources:
      (.[0].miners as $a | .[1].miners as $b | [$a[] | select(. as $m | $b | index($m))])} end'
```

An empty `shared_price_sources` means the catalog cites no account under both. Even a match is only discovery evidence. The broker chooses the provider for an ordinary request.

To test inference, generate your own key on the [public broker](https://broker.testnet.flop.network/). The broker sponsors eligible requests subject to its allowance. Use curl 7.76 or newer to see response headers and errors. Paste the key at the hidden Bash prompt and keep it out of logs.

```bash
read -rs -p "Broker API key: " FLOP_BROKER_KEY; echo
for model in qwen/qwen3-8b qwen/qwen3-32b-fp8; do
  id=$(uuidgen)
  printf '%s request ID %s\n' "$model" "$id"
  jq -n --arg m "$model" '{model:$m, messages:[{role:"user",content:"Say hello."}], max_tokens:32}' |
    curl -sSi --fail-with-body "$BROKER/v1/chat/completions" -H "Authorization: Bearer $FLOP_BROKER_KEY" \
      -H "Idempotency-Key: $id" -H 'Content-Type: application/json' --data-binary @-
  echo
done
```

For each request ID, query `GET /v1/keys/me/receipts/<request-id>` on the same broker with your bearer key. If a response was interrupted, check the receipt before retrying. For HTTP 429 honor `Retry-After`. HTTP 503 can mean the sponsored program is paused or that no eligible route is ready. A completion on each model is a useful public smoke test. Proving both settled on a particular miner also requires matching both channels to that miner and verifying each settlement and replay.

## Test the GPU setup on your own host

The [dual-GPU probe](../tools/model-routes/probe_dual_gpu.py) and its [fixture tests](../tools/model-routes/test_probe_dual_gpu.py) are public. The probe connects to loopback on the machine where you run it. That is what “private” in its output means. From a checkout of this public guide, anyone with Python 3 on Linux can run the fixtures without a GPU, registry access, account or API key.

```sh
python3 -m unittest discover -s tools/model-routes -p 'test_probe_dual_gpu.py'
```

For a hardware run, first provision the two routes as described below, retaining
`PUBLIC_REPO` and `WORK_DIR` from the OCI guide. This probe expects one dedicated GPU per model, Qwen3-8B and Qwen3-32B-FP8, BF16 activations and measured TOPLOC backends. On that host, load the existing backend bearer into `INFERENCE_API_KEY` through your local secret configuration. The probe needs no miner signer and sends no transactions.

```sh
umask 077
uv run --no-project python "$PUBLIC_REPO/tools/model-routes/probe_dual_gpu.py" \
  --routes "$WORK_DIR/routes/ready-models.json" > "$WORK_DIR/dual-gpu-result.json"
```

A passing result records both model identities, overlapping request windows on first and warm inference, captured TOPLOC lanes and HTTP 400 for requests using the other model’s hash. If you have already safely stopped the dedicated 32B backend, add `--8b-only` to verify continued 8B service. The probe does not stop containers. Keep the raw result local because it identifies your GPUs. When reporting a test, share the model slugs, software versions, mode and pass or failure reason. Never share a token or key file.

## Prepare the models on your host

Follow the [public OCI model guide](testnet-oci-models.md) to obtain the actual
weights, verify the independently pinned releases and extract the public worker
bundle. Its catalog generator accepts one or two GPU placements and derives the
immutable checkpoint paths. Use the generated `routes/provision.json` as the
provisioner input and retain `routes/ready-models.json` as its output.

The guide includes both single-model and dual-model measured inference checks.
Provisioning starts private backends; it does not advertise the miner or open a
paid channel. Continue below only when the checks pass.

## Enable discovery when ready

Give one session worker read-only access to each checkpoint at its catalog path. Point `SESSION_READY_MODELS_FILE` at the generated output, keep the account signer with this worker alone, and configure persistent session key paths and encrypted audit evidence. Use chain-backed sessions and TOPLOC, the target network's mailbox, and direct offers or timed listings as appropriate. Leave the legacy `MODEL_HASH`, `SESSION_PUBLIC_HOST`, `MINER_ENCLAVE_KEY_FILE` and on-demand `MODEL_LOAD_CONFIG_FILE` unset. Preserve both session keys across restarts. A cached model still needs to be loaded, measured and independently ready before the broker can route to it. This setup does not automatically swap two models onto one GPU.

Ask the broker operator to check for two fresh admissions with your **same public account** and **different** model identities, session keys and endpoints. Check both model IDs on that broker's own `GET /v1/models`. A public catalog can list the same models from other miners. To verify your routes, use an authorized payer to send one request to each and confirm that each channel names your account and its intended model and settles. A private backend response alone proves only inference.

## Remove one model safely

To stop offering a route, create `ready-models/<slot>/draining` inside the worker's evidence directory. A signed offer can still be used until it is consumed or finalized expiry passes. Keep the backend and signing key available for existing work. Once offers have cleared and the account has no funded channels or pending disputes, stop the worker and run its usual command with `--retire-ready-model <slot>` added. If it refuses, keep the old configuration and resume the drained worker for recovery. Only after successful retirement remove that row, retain the original keys and evidence, and restart. The sibling can serve during online drain. The final offline check briefly stops the shared worker.
