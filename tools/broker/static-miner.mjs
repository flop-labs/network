#!/usr/bin/env node
// Read-only discovery for an API-key broker. Signs nothing and sends no transaction.
//   node static-miner.mjs list <model-id>
//   node static-miner.mjs admit <model-id> <miner-ss58> <https-endpoint> [output file]
// `admit` proves the endpoint belongs to that miner, then writes the broker's miners file.
import { renameSync, writeFileSync } from "node:fs";
import { computeChannel as cc, listDirectSessionOffers, readMeasuredRoot } from "@flop-labs/sdk";
import { CATALOG, OFFERS, connect, flop, getJson } from "./lib.mjs";

const PRECISIONS = ["FP32", "FP16", "BF16", "INT8", "INT4", "Mixed"];
const PAGE = 100;
const MAX_PAGES = 50;
// What the broker may reserve for one request and hold a channel for. Lower them to tighten spend.
const maxBudgetFlop = Number(process.env.MAX_BUDGET_FLOP ?? 1);
const maxDurationBlocks = Number(process.env.MAX_DURATION_BLOCKS ?? 3600);
// The broker drops the route after this long. Run `admit` again to renew it.
const ADMISSION_HOURS = 24;

const hex = (bytes) => `0x${Buffer.from(bytes).toString("hex")}`;
const bytes = (value) => Buffer.from(value.slice(2), "hex");

async function main() {
  const [command, model, miner, endpoint, out = "miners/static-miners.json"] = process.argv.slice(2);
  if (!["list", "admit"].includes(command) || !model || (command === "admit" && (!miner || !endpoint))) {
    throw new Error("usage: static-miner.mjs list <model-id> | admit <model-id> <miner-ss58> <https-endpoint> [file]");
  }
  if (!(maxBudgetFlop > 0) || !Number.isSafeInteger(maxDurationBlocks) || maxDurationBlocks < 1) {
    throw new Error("MAX_BUDGET_FLOP and MAX_DURATION_BLOCKS must be positive");
  }
  const entry = (await getJson(`${CATALOG}/v1/models`)).data.find((row) => row.id === model);
  if (!entry) throw new Error(`${model} is not in ${CATALOG}/v1/models`);
  const listed = entry["x-flop"];
  const api = await connect();
  try {
    await cc.ready();
    const head = await api.rpc.chain.getFinalizedHead();
    const at = await api.at(head);
    const block = (await api.rpc.chain.getHeader(head)).number.toNumber();
    // An API-key broker takes only offers whose minimum escrow is at most one unit of work.
    const basePerTurn = BigInt(at.consts.computeChannel.basePerTurn.toString());
    const limit = cc.forceSettlePayable(basePerTurn, 1, 1n, await cc.readModelPricePerGn(at, listed.model_hash));
    const blockMs = Number(at.consts.babe.expectedBlockTime.toString());
    // It also needs 60 s for the turn after keeping back a quarter of the window to close.
    const usable = (offer) => BigInt(offer.minEscrow) > 0n && BigInt(offer.minEscrow) <= limit
      && Number(offer.maxDuration) <= maxDurationBlocks && Number(offer.maxDuration) * blockMs * 0.75 >= 60_000;

    if (command === "list") {
      const miners = new Map();
      let seen = 0;
      for (let page = 0; page < MAX_PAGES; page++) {
        const query = new URLSearchParams({ model: listed.model_hash, minExpiry: String(block + 30), limit: String(PAGE), offset: String(page * PAGE) });
        const { data, pagination } = await getJson(`${OFFERS}/api/session-offers?${query}`);
        seen += data.length;
        for (const { offer, onChainFacts } of data) {
          if (offer.precision !== listed.precision || offer.forward || !usable(offer)) continue;
          const at = onChainFacts?.recentPaidSettlementAt;
          miners.set(offer.miner, { offers: (miners.get(offer.miner)?.offers ?? 0) + 1, at });
        }
        if (!pagination.hasMore) break;
      }
      console.log(`${seen} live offers for ${model}; ${miners.size} miners have one this broker can use (minimum escrow up to ${flop(limit)} FLOP)`);
      for (const [address, { offers, at }] of miners) {
        console.log(`${address}  offers=${offers}  last paid settlement=${at ? new Date(at).toISOString() : "none recent"}`);
      }
      return;
    }

    const url = new URL(endpoint);
    if (url.protocol !== "https:" || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
      throw new Error("the endpoint must be a bare https:// origin");
    }
    const measuredRoot = await readMeasuredRoot(at, listed.model_hash, PRECISIONS[listed.precision]);
    if (!measuredRoot) throw new Error(`${model} has no measured root on chain`);
    const { offers } = await listDirectSessionOffers({ api, indexerUrl: OFFERS, miner, maxFlop: limit,
      modelHash: bytes(listed.model_hash), precision: listed.precision });
    const signed = offers.find(({ offer }) => usable(offer));
    if (!signed) throw new Error(`${miner} has no valid signed offer this broker can use for ${model}`);

    const modelIdentity = {
      requestedSlug: model, registryModel: listed.registry_model, registryVersion: listed.registry_version,
      modelHash: listed.model_hash, precision: listed.precision, decodePolicyHash: listed.decode_policy_hash,
      measuredRoot, backendModelName: listed.backend_model_name,
    };
    // The miner answers a fresh random challenge, signed by the session key in its offer.
    const info = await cc.fetchProvenSessionInfo(url.origin, {
      genesisHash: api.genesisHash.toU8a(), account: api.registry.createType("AccountId", miner).toU8a(),
      minerAddress: miner, enclaveKey: signed.offer.enclaveKey,
      modelIdentity: { ...modelIdentity, modelHash: bytes(modelIdentity.modelHash),
        decodePolicyHash: bytes(modelIdentity.decodePolicyHash), measuredRoot: bytes(measuredRoot) },
    });
    const now = Date.now();
    const file = { schema: "flop-static-miners/v1", catalog: [], entries: [{
      endpoint: url.origin, channelSigned: true, minerAddress: miner, enclaveKey: hex(signed.offer.enclaveKey), modelIdentity,
      maxBudgetFlop, maxDurationBlocks,
      // ZZ is the user-assigned code for "unknown": nothing here measured the miner's location.
      deployment: { countryCode: "ZZ", source: "operator-checked:info-proof", observedAt: new Date(now).toISOString(),
        expiresAt: new Date(now + ADMISSION_HOURS * 3_600_000).toISOString() },
    }] };
    writeFileSync(`${out}.tmp`, `${JSON.stringify(file, null, 2)}\n`, { mode: 0o644 });
    renameSync(`${out}.tmp`, out);
    console.log(`${miner} proved ${model} at ${url.origin} (worker ${info.image.version || "unstamped"}); wrote ${out}`);
  } finally {
    await api.disconnect();
  }
}

main().catch((error) => {
  console.error(`static-miner: ${error instanceof Error ? error.message : String(error)}`);
  process.exitCode = 1;
});
