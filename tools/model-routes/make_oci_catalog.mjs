// SPDX-License-Identifier: Apache-2.0
import { createHash } from "node:crypto";
import { existsSync, readFileSync, realpathSync, writeFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";

const [placementPath, outputDirectory] = process.argv.slice(2);
if (!placementPath || !outputDirectory) {
  throw new Error("Usage: node make_oci_catalog.mjs placement.json existing-output-directory");
}

const readJson = (file) => JSON.parse(readFileSync(file, "utf8"));
const releaseCatalog = readJson(new URL("../../releases/models/qwen3-20261211/catalog.json", import.meta.url));
const placement = readJson(placementPath);
const output = realpathSync(outputDirectory);

if (!Array.isArray(placement.routes) || ![1, 2].includes(placement.routes.length)) {
  throw new Error("Select one or two routes");
}
const paths = [placement.cache_root, placement.key_dir, placement.trusted_key,
  ...placement.routes.map((route) => route.proof_dir)];
if (paths.some((file) => typeof file !== "string" || !isAbsolute(file))) {
  throw new Error("Use absolute cache, key, trusted-key and proof paths");
}
if (!/^[A-Z]{2}$/.test(placement.region_country) ||
    ![placement.capacity_bytes, placement.io_bytes_per_second].every((value) => Number.isSafeInteger(value) && value > 0)) {
  throw new Error("Set a two-letter region country and positive integer cache and I/O limits");
}

const slots = [];
const models = [];
const selections = [];
for (const route of placement.routes) {
  const release = releaseCatalog.models.find((model) => model.id === route.model);
  if (!release) throw new Error("Unknown released model: " + route.model);

  const origin = new URL(route.session_url);
  if (origin.protocol !== "https:" || origin.origin !== route.session_url ||
      !/^GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(route.gpu_uuid) ||
      !/^[a-z0-9-]{1,32}$/.test(route.slot) ||
      ![route.backend_port, route.session_port].every((port) => Number.isInteger(port) && port >= 1024 && port <= 65535)) {
    throw new Error("Use a valid slot ID, GPU UUID, ports and canonical HTTPS session origin");
  }

  const descriptorPath = join(route.proof_dir, "release.json");
  const expectedPath = join(route.proof_dir, "expected.json");
  const profilePath = join(route.proof_dir, "profile.json");
  const descriptor = readJson(descriptorPath);
  const expected = readJson(expectedPath);
  const profileBytes = readFileSync(profilePath);
  const decodePolicy = JSON.parse(profileBytes);
  const { root, scheme } = release.identity;
  const digest = release.artifact.split("@")[1];
  if (descriptor.identity?.root !== root || descriptor.identity?.scheme !== scheme ||
      descriptor.oci?.digest !== digest || expected.identity?.root !== root ||
      expected.identity?.scheme !== scheme || expected.oci_digest !== digest ||
      expected.runtime?.image !== release.runtime.image || expected.runtime?.profile !== release.runtime.profile ||
      createHash("sha256").update(profileBytes).digest("hex") !== release.file_sha256["profile.json"]) {
    throw new Error("Proof files do not match the selected release: " + route.model);
  }

  slots.push({
    id: route.slot, gpu_ids: [route.gpu_uuid], backend_port: route.backend_port,
    session_port: route.session_port, session_url: route.session_url,
  });
  selections.push({ model: route.model, slot: route.slot });
  models.push({
    model: {
      requested_slug: route.model, registry_model: release.registry_model, registry_version: "1",
      model_hash: "0x" + root, measured_root: "0x" + root, precision: 2,
      decode_policy_hash: release.decode_policy_hash, backend_model_name: release.registry_model,
    },
    policy: {
      region_country: placement.region_country, verification: "signed-session",
      wire_version: "flop.chat-turn.v1",
    },
    checkpoint_dir: join(placement.cache_root, "checkpoints", `${scheme}-${root}-${digest.slice("sha256:".length)}`),
    oci: {
      registry: "https://registry.flop.network", repository: release.repository,
      descriptor: descriptorPath, signature: join(route.proof_dir, "signature.json"),
      trusted_keys: [placement.trusted_key], profile: profilePath, expected: expectedPath,
      cache_root: placement.cache_root, capacity_bytes: placement.capacity_bytes,
      io_bytes_per_second: placement.io_bytes_per_second, redirect_origins: [],
    },
    image: release.runtime.image, decode_policy: decodePolicy, escrow_raw: "500000000000000000",
    sla: { max_turns: 1024, max_duration_blocks: 1200, reattest_every: 0 },
    estimated_ready_after_ms: 900000, max_model_len: decodePolicy.serving.max_model_len,
    gpu_count: 1, expert_parallel: false,
  });
}

const exclusive = [
  slots.map((slot) => slot.id), slots.map((slot) => slot.gpu_ids[0].toLowerCase()),
  slots.flatMap((slot) => [slot.backend_port, slot.session_port]), slots.map((slot) => slot.session_url),
  selections.map((selection) => selection.model),
];
if (exclusive.some((values) => new Set(values).size !== values.length)) {
  throw new Error("Select distinct slot IDs, GPUs, ports, session origins and models");
}

const catalog = join(output, "approved-models.json");
const selection = join(output, "provision.json");
if ([catalog, selection].some(existsSync)) throw new Error("Use a fresh output directory");
function writeJson(file, value) {
  writeFileSync(file, JSON.stringify(value, null, 2) + "\n", { mode: 0o600, flag: "wx" });
}
writeJson(catalog, { state_file: join(output, "model-loads.json"), slots, models });
writeJson(selection, { catalog, key_dir: placement.key_dir, routes: selections });
