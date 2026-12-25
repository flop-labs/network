import assert from "node:assert/strict";
import test from "node:test";
import { openingLimit } from "../tools/broker/escrow.mjs";

const oneGn = 20_000_000_001n;
const limits = (opening, exposure) => ({
  GATEWAY_BROKER_MAX_OPENING_ESCROW_FLOP: opening,
  GATEWAY_BROKER_MAX_EXPOSURE_FLOP: exposure,
});

test("ordinary API keys retain the chain's one-unit limit", () => {
  assert.equal(openingLimit({}, oneGn), oneGn);
});

test("the opening cap filters offers, independently of aggregate exposure", () => {
  assert.equal(openingLimit(limits("10", "40"), oneGn), 10n ** 19n);
  assert.equal(openingLimit(limits("0.500000000000000001", "1"), oneGn), 500000000000000001n);
  assert.equal(openingLimit(limits("0.000000000000000001", "1"), oneGn), 1n);
});

test("incomplete, malformed and over-budget limits fail closed", () => {
  for (const [opening, exposure] of [
    ["1", undefined], [undefined, "10"], ["", "10"], ["0", "10"], ["1e0", "10"],
    ["10.000000000000000001", "20"], ["10", "9.999999999999999999"], ["1", "1.0000000000000000000"],
  ]) assert.throws(() => openingLimit(limits(opening, exposure), oneGn));
});
