#!/usr/bin/env node
// Read-only: the live fee multiplier and what recent offer openings, the call a broker makes,
// cost their payers.
// Usage: node cost.mjs [blocks to scan, default 30]
import { connect, flop } from "./lib.mjs";

const blocks = Number(process.argv[2] ?? 30);
if (!Number.isInteger(blocks) || blocks < 1 || blocks > 300) throw new Error("blocks must be 1 to 300");

const api = await connect();
try {
  const header = await api.rpc.chain.getHeader(await api.rpc.chain.getFinalizedHead());
  let hash = header.hash;
  const at = await api.at(hash);
  const multiplier = (await at.query.transactionPayment.nextFeeMultiplier()).toBigInt();
  console.log(`finalized block ${header.number.toString()}, fee multiplier ${(Number(multiplier) / 1e18).toFixed(2)}x`);

  const costs = [];
  for (let n = 0; n < blocks; n++) {
    const view = await api.at(hash);
    const [events, { block }] = await Promise.all([view.query.system.events(), api.rpc.chain.getBlock(hash)]);
    const byExtrinsic = new Map();
    for (const { phase, event } of events) {
      if (!phase.isApplyExtrinsic) continue;
      const index = phase.asApplyExtrinsic.toNumber();
      byExtrinsic.set(index, [...(byExtrinsic.get(index) ?? []), event]);
    }
    for (const [index, own] of byExtrinsic) {
      const { section, method } = block.extrinsics[index].method;
      if (section !== "computeChannel" || method !== "openChannelWithProfiledOffer") continue;
      const opened = own.filter((e) => e.section === "computeChannel" && e.method === "ChannelOpened");
      const paid = own.find((e) => e.section === "transactionPayment" && e.method === "TransactionFeePaid");
      if (opened.length !== 1 || !paid) continue;
      costs.push({ fee: paid.data.actualFee.toBigInt(), escrow: opened[0].data.escrow.toBigInt() });
    }
    hash = block.header.parentHash;
  }
  if (!costs.length) console.log(`no offer openings in ${blocks} blocks; scan more`);
  for (const { fee, escrow } of costs.slice(0, 20)) {
    console.log(`opening fee ${flop(fee)} FLOP + escrow ${flop(escrow)} FLOP = ${flop(fee + escrow)} FLOP`);
  }
  if (costs.length) {
    const fees = costs.map((c) => c.fee).sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    console.log(`${fees.length} openings, median fee ${flop(fees[Math.floor(fees.length / 2)])} FLOP, highest ${flop(fees.at(-1))} FLOP`);
  }
} finally {
  await api.disconnect();
}
