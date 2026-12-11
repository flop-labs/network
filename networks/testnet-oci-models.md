# Download and test public Qwen3 OCI models

Qwen3-8B and Qwen3-32B-FP8 are available as signed, immutable OCI artifacts.
Downloads use anonymous HTTPS. No FLOP account, registry credentials or Tailscale
installation is needed.

The [release catalog](../releases/models/qwen3-20261211/catalog.json) pins publisher
revisions, measured roots, OCI digests, verification bundles, runtime images and
the verifier checksum. This public FLOP repository supplies the independent pins
and [release public key](../releases/models/qwen3-20261211/release-public.pem).

| Model | Checkpoint bytes | Weight precision | Activation precision |
| --- | ---: | --- | --- |
| Qwen3-8B | 16,397,461,266 | BF16 | BF16 |
| Qwen3-32B-FP8 | 34,338,579,454 | FP8 | BF16 |

Allow at least 40 GB free disk for 8B or 80 GB for 32B, plus container images,
existing caches and interrupted downloads. Each checkpoint retains its upstream
Apache license. The verifier bundle includes its own licenses.

## Get the verifier and signed metadata

Use Linux, Python 3.10+, [uv](https://docs.astral.sh/uv/),
[ORAS 1.3.0](https://github.com/oras-project/oras/releases/tag/v1.3.0), jq and
sha256sum. Start from a checkout of this public guide; the private FLOP source
repository is not needed.

~~~bash
set -euo pipefail
umask 077
PUBLIC_REPO="$PWD"
CATALOG="$PUBLIC_REPO/releases/models/qwen3-20261211/catalog.json"
TRUSTED_KEY="$PUBLIC_REPO/releases/models/qwen3-20261211/release-public.pem"
echo "94b2a70fc3df90fd18ab6a3100b9cda43bdcc4fd3b876d98e191a98a2626b9cd  $TRUSTED_KEY" | sha256sum -c -
WORK_DIR="$PUBLIC_REPO/qwen-public-test"
mkdir "$WORK_DIR"
cd "$WORK_DIR"
printf '{"auths":{}}\n' > empty-auth.json
oras pull --registry-config empty-auth.json --output tools \
  "$(jq -r '.verifier.bundle' "$CATALOG")"
echo "e4e17b39c5779e5f8536047926ac11a6cbcc987e804cf57656ee6882f4361efd  tools/flop_model_artifact-0.2.0-py3-none-any.whl" | sha256sum -c -
uv tool install --from ./tools/flop_model_artifact-0.2.0-py3-none-any.whl flop-model-artifact
export PATH="$(uv tool dir --bin):$PATH"
flop-model-artifact verify-release --help

for SLUG in qwen3-8b qwen3-32b-fp8; do
  ROW=$(jq -ce --arg id "qwen/$SLUG" '.models[] | select(.id == $id)' "$CATALOG")
  oras pull --registry-config empty-auth.json --output "$SLUG-proof" \
    "$(jq -r '.verification_bundle' <<<"$ROW")"
  jq -r '.file_sha256 | to_entries[] | "\(.value)  \(.key)"' <<<"$ROW" > "$SLUG-proof/SHA256SUMS"
  (cd "$SLUG-proof" && sha256sum -c SHA256SUMS)
done
~~~

This downloads only the tool and metadata. The next step downloads the weights
into the provisioner's verified cache. For a CPU-only verification without a GPU,
use the optional section at the end instead.

## Provision one or two GPU routes

Use a Docker-capable NVIDIA Linux host with the NVIDIA container toolkit and
Node 24.20+ or 26.14+. The qualification configuration uses one 48 GB L40S per
model. Both cannot reside on one 48 GB card: their weights alone exceed its
capacity. Select one model or use separate GPU UUIDs.

The public worker image contains the standalone provisioner and third-party
notices. Verify its keyless signature with
[Cosign](https://docs.sigstore.dev/cosign/verifying/verify/), then extract the
bundle without starting a worker:

~~~bash
WORKER=$(jq -r '.worker.image' "$CATALOG")
cosign verify \
  --certificate-identity 'https://github.com/flop-labs/flop-core/.github/workflows/build-services.yml@refs/heads/main' \
  --certificate-oidc-issuer 'https://token.actions.githubusercontent.com' "$WORKER"
docker pull --platform linux/amd64 "$WORKER"
BUNDLE="$WORK_DIR/worker-bundle"
mkdir "$BUNDLE"
EXTRACT=$(docker create --entrypoint node "$WORKER" --version)
docker cp "$EXTRACT:/repo/sdk/miner-worker/." "$BUNDLE/"
docker rm "$EXTRACT"
node "$BUNDLE/miner-worker.mjs" --controller-capabilities
nvidia-smi -L
~~~

Choose unused GPU UUIDs. Leave either GPU variable empty to omit that model.
Replace the example HTTPS session origins with stable hostnames you control
before enabling miner discovery. Provisioning starts private backends and records
independent session key paths. The worker creates the keys when it starts.
Provisioning sends no transactions.

The following placement uses directories owned by your current Linux user.
Its 140 GB cache and 64 MiB/s I/O limits are examples; set limits appropriate to
your dedicated disk and existing workloads.

~~~bash
GPU_8B='GPU-REPLACE-WITH-FIRST-GPU-UUID'
GPU_32B='GPU-REPLACE-WITH-SECOND-GPU-UUID'
SESSION_8B='https://qwen3-8b.miner.example'
SESSION_32B='https://qwen3-32b-fp8.miner.example'
COUNTRY=SG
jq -n --arg work "$WORK_DIR" --arg key "$TRUSTED_KEY" \
  --arg gpu8 "$GPU_8B" --arg gpu32 "$GPU_32B" \
  --arg host8 "$SESSION_8B" --arg host32 "$SESSION_32B" --arg country "$COUNTRY" '{
    cache_root: ($work + "/cache"), key_dir: ($work + "/keys"), trusted_key: $key,
    region_country: $country, capacity_bytes: 140000000000,
    io_bytes_per_second: 67108864,
    routes: ([
      if $gpu8 != "" then {
        model: "qwen/qwen3-8b", slot: "qwen3-8b", gpu_uuid: $gpu8,
        backend_port: 18181, session_port: 18781, session_url: $host8,
        proof_dir: ($work + "/qwen3-8b-proof")
      } else empty end,
      if $gpu32 != "" then {
        model: "qwen/qwen3-32b-fp8", slot: "qwen3-32b-fp8", gpu_uuid: $gpu32,
        backend_port: 18182, session_port: 18782, session_url: $host32,
        proof_dir: ($work + "/qwen3-32b-fp8-proof")
      } else empty end
    ])
  }' > "$WORK_DIR/placement.json"
mkdir "$WORK_DIR/cache" "$WORK_DIR/keys" "$WORK_DIR/routes"
chmod 700 "$WORK_DIR/cache" "$WORK_DIR/keys" "$WORK_DIR/routes"
node "$PUBLIC_REPO/tools/model-routes/make_oci_catalog.mjs" \
  "$WORK_DIR/placement.json" "$WORK_DIR/routes"
export RPC_ENDPOINT=wss://testnet.flop.network
export INFERENCE_API_KEY=$(openssl rand -hex 32)
unset OCI_REGISTRY_AUTH MODEL_HASH
node "$BUNDLE/provision-ready.mjs" --config "$WORK_DIR/routes/provision.json" \
  --output "$WORK_DIR/routes/ready-models.json"
~~~

The [catalog generator](../tools/model-routes/make_oci_catalog.mjs) binds the
immutable release and decode policy and derives the checkpoint paths. The
provisioner queries finalized model approval, downloads and verifies the public
artifact, then mounts it read-only in the pinned backend and checks measured
health. Keep the local backend bearer out of logs and preserve it securely for
later checks.

Check Docker GPU reservations before provisioning. An existing container started
with `--gpus all` reserves every card even if it currently uses one. The stock
provisioner refuses that conflict. Drain its owning miner, honor outstanding
offers and sessions, and narrow its reservation before retrying. Do not disable
the capacity check.

For two models, run the public probe on the provisioned host with the same bearer:

~~~bash
uv run --no-project python "$PUBLIC_REPO/tools/model-routes/probe_dual_gpu.py" \
  --routes "$WORK_DIR/routes/ready-models.json" > "$WORK_DIR/dual-gpu-result.json"
~~~

It checks simultaneous first/warm inference, captured TOPLOC lanes and HTTP 400
for crossed model bindings. For a single selected model, use the same checked
health and inference helpers:

~~~bash
uv run --no-project python - "$PUBLIC_REPO" "$WORK_DIR/routes/ready-models.json" \
  > "$WORK_DIR/single-gpu-result.json" <<'PY'
import json, os, signal, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "tools/model-routes"))
import probe_dual_gpu as probe
routes = json.loads(Path(sys.argv[2]).read_text())
assert len(routes) == 1, "select exactly one route for this check"
signal.alarm(180)
token = os.environ["INFERENCE_API_KEY"]
health = probe.check_health(routes[0], token)
_, _, result = probe.infer(routes[0], token, "single")
print(json.dumps({"health": health, "inference": result}, indent=2))
PY
~~~

Keep raw results local because they identify your GPUs. Preserve the routes,
receipts and cache, and preserve session keys once the worker creates them. Continue with
[Serve one or two models from one miner](testnet-model-routes.md) for the shared
account worker and discovery. Funding, registration, accepted calibration and
fresh dynamic admissions are required before paid requests. Downloading weights
and starting a healthy backend do not bypass those gates.

## Optional CPU-only verification

Instead of GPU provisioning, download an OCI layout and verify it into a separate
checkpoint directory. Run after fetching the tool and proofs above. Choose either
slug, or repeat for both; this retains two copies of the checkpoint bytes.

~~~bash
SLUG=qwen3-8b
ROW=$(jq -ce --arg id "qwen/$SLUG" '.models[] | select(.id == $id)' "$CATALOG")
oras cp --from-registry-config empty-auth.json \
  "$(jq -r '.artifact' <<<"$ROW")" --to-oci-layout "$SLUG-oci:release"
flop-model-artifact verify-release --layout "$SLUG-oci" \
  --descriptor "$SLUG-proof/release.json" --signature "$SLUG-proof/signature.json" \
  --trusted-key "$TRUSTED_KEY" --profile "$SLUG-proof/profile.json" \
  --expected "$SLUG-proof/expected.json" --output "$SLUG-checkpoint"
~~~

If verification fails, preserve the layout and receipts, check the catalog/key
pins, and retry verification into a new output directory. Do not edit model
configuration to force a match. Keep metadata outside the checkpoint. This manual
layout does not populate the GPU provisioner's separate cache.

Version 1 descriptors retain `executable=false` and `paid_verifiable=false`.
Package verification establishes byte identity and intended runtime; hardware
qualification and network admission are separate checks.
