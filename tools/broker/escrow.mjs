// Match the Testnet broker's opt-in prepaid limits exactly, in raw units.
function raw(value, name) {
  const match = /^(\d{1,18})(?:\.(\d{1,18}))?$/.exec(value.trim());
  if (!match) throw new Error(`${name} must be a non-negative decimal with up to 18 places`);
  return BigInt(match[1]) * 10n ** 18n + BigInt((match[2] ?? "").padEnd(18, "0"));
}

export function openingLimit(env, oneGn) {
  const opening = env.GATEWAY_BROKER_MAX_OPENING_ESCROW_FLOP;
  const exposure = env.GATEWAY_BROKER_MAX_EXPOSURE_FLOP;
  if (opening === undefined && exposure === undefined) return oneGn;
  if (opening === undefined || exposure === undefined) {
    throw new Error("set GATEWAY_BROKER_MAX_OPENING_ESCROW_FLOP and GATEWAY_BROKER_MAX_EXPOSURE_FLOP together");
  }
  const limit = raw(opening, "GATEWAY_BROKER_MAX_OPENING_ESCROW_FLOP");
  if (limit <= 0n || limit > 10n * 10n ** 18n || limit > raw(exposure, "GATEWAY_BROKER_MAX_EXPOSURE_FLOP")) {
    throw new Error("opening escrow must be positive, at most 10 FLOP and within aggregate exposure");
  }
  return limit;
}
