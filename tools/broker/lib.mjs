import { connectFlopApi, getFlopNetworkProfile } from "@flop-labs/sdk";

export const FLOP = 10n ** 18n;
export const CATALOG = process.env.FLOP_CATALOG_URL ?? "https://gateway.testnet.flop.network";
export const OFFERS = process.env.FLOP_INDEXER_URL ?? "https://mailbox.testnet.flop.network";

export const flop = (raw) => {
  const text = raw.toString().padStart(19, "0");
  return `${text.slice(0, -18)}.${text.slice(-18)}`.replace(/\.?0+$/, "");
};

/** Read-only connection that refuses any chain but FLOP Testnet. */
export function connect() {
  const profile = getFlopNetworkProfile("testnet");
  return connectFlopApi(process.env.FLOP_RPC ?? profile.rpc, undefined, { expectedGenesisHash: profile.expectedGenesisHash });
}

/** GET JSON, trying again when a public service is briefly overloaded. */
export async function getJson(url) {
  for (let attempt = 1; ; attempt++) {
    const response = await fetch(url, { signal: AbortSignal.timeout(30_000) });
    if (response.ok) return response.json();
    if (attempt === 4 || ![429, 502, 503, 504].includes(response.status)) throw new Error(`${url} answered HTTP ${response.status}`);
    await new Promise((resolve) => setTimeout(resolve, attempt * 3_000));
  }
}
