# Run a Testnet broker

A broker gives your users an OpenAI-compatible API and pays miners for them. It opens a payment
channel to a miner from its own wallet, checks each signed answer and settles the channel on
chain. Your users hold API keys that you issue. They need no wallet.

This guide ends with one paid request that you can check on the public explorer.

> **You need a miner's HTTPS endpoint.** Public offers name each miner, its price and its session
> key. They do not include the address of its inference endpoint, and there is no public directory
> of endpoints yet. Use a miner you run, or one whose operator has published or given you its
> endpoint. Without one, you can finish the setup but not send a request.

## What you need

- A host with Docker and the Compose plugin. The broker image is built for linux/amd64 only. On an
  arm64 host it runs under emulation, which is enough for a trial.
- Node.js 22 or later, `curl`, `jq` and `openssl` on the same host.
- [cosign](https://docs.sigstore.dev/cosign/system_config/installation/), to check who built the image.
- Outbound HTTPS and WebSocket access. Nothing needs to be open to the internet for this guide.
- A wallet used by this broker only, with Test FLOP. [Check the live cost](#check-the-live-cost)
  before you fund it.

## Set up

Copy the [broker files](../tools/broker/) out of a checkout of this repository, so your secrets
never sit inside it.

```bash
git clone https://github.com/flop-labs/network.git
cp -R network/tools/broker ~/flop-broker
cd ~/flop-broker
mkdir -p miners
npm init -y
npm install '@flop-labs/cli@^0.12.2' '@flop-labs/sdk@^0.17.2'
npx flop --network testnet network status
```

The last command must show the genesis hash in [testnet.md](testnet.md). Warnings that
`@polkadot` packages have multiple versions are harmless.

This guide is written for broker image 0.1.770. Pin it by digest, download it and check that the
FLOP build workflow signed it. No registry login is needed. Do not use the `latest` tag, which is
older.

```bash
export BROKER_IMAGE=ghcr.io/flop-labs/flop-core/broker-gateway@sha256:771e45a3027e58177d311a55fac0cbcb1e523ef88a4f20717f362d2371b1cf7e
echo "BROKER_IMAGE=$BROKER_IMAGE" > .env
docker pull --platform linux/amd64 "$BROKER_IMAGE"
cosign verify "$BROKER_IMAGE" \
  --certificate-identity-regexp '^https://github\.com/flop-labs/[^/]+/\.github/workflows/build-services\.yml@refs/heads/main$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com > /dev/null && echo verified
```

Create the broker's wallet and its configuration. Both files hold secrets, so only your user can
read them. Use a new wallet: the broker must be the only thing that signs with it.

```bash
(
umask 077
set -eu
if [ -e wallet.secret.json ] || [ -e broker.env ]; then echo 'wallet or broker.env already exists' >&2; exit 1; fi
npx flop keys generate --type sr25519 --show-secret --json > wallet.secret.json 2>/dev/null
cat > broker.env <<EOF
FLOP_NETWORK=testnet
FLOP_EXPECTED_GENESIS=0x918abd58fb16306b30ef3886514cfaebffecb4de43e82b6f8ec4795c43cfd800
WS_ENDPOINT=wss://testnet.flop.network
PUBLIC_GATEWAY_URL=https://broker.example.com/v1
FLOP_INDEXER_URL=https://mailbox.testnet.flop.network
GATEWAY_CATALOG_PRICING=chain
GATEWAY_BROKER_SIGNER_URI=$(jq -er .mnemonic wallet.secret.json)
GATEWAY_ADMIN_KEY=$(openssl rand -hex 32)
EOF
)
jq -r .address wallet.secret.json
```

The last line prints the wallet's public address. Back up `wallet.secret.json` offline.
`PUBLIC_GATEWAY_URL` must be `https://<host>/v1`. Set it to the hostname you will publish later.
The example value is fine while the broker is on loopback.

## Fund the broker wallet

### Check the live cost

The broker pays two things when it opens a channel: the transaction fee and the channel's escrow.
The fee moves with network load and can be much larger than the price of a short answer. This
read-only command shows the fee multiplier now and what recent openings paid:

```bash
node cost.mjs 30
```

Read the fees, not the escrows: other payers often lock far more than this broker does. Closing
the channel is a further transaction.

**This setup has no fee limit.** FLOP's published clients
refuse to open a channel when the multiplier is above their own limit, 50x by default. The broker
pays whatever the chain charges. Run `cost.mjs` before you send traffic, and wait if the fee is
more than you want to pay.

### Get Test FLOP

Claim from the Testnet faucet with the broker's wallet:

```bash
read -rsp 'New keystore password: ' FLOP_PW; echo; export FLOP_PW
WALLET_SECRET="$(jq -er .mnemonic wallet.secret.json)" npx flop keys import --type sr25519 \
  --secret-env WALLET_SECRET --password-env FLOP_PW --out wallet.json
npx flop --network testnet --keystore wallet.json --password-env FLOP_PW faucet request
npx flop --network testnet balance "$(jq -r .address wallet.secret.json)"
```

The faucet decides the amount. A first grant can be less than one opening costs, and later grants
depend on paid inference. If the balance is short, send Test FLOP from another wallet you hold or
wait for fees to fall. Keep enough for the opening, the escrow and the close. Claim before you
start the broker, so two programs never sign with this wallet at the same time.

## Find a miner

List the models on offer, then the miners this broker can pay for one of them:

```bash
curl -fsS https://gateway.testnet.flop.network/v1/models | jq -r '.data[].id'
MODEL=qwen/qwen3-8b
node static-miner.mjs list "$MODEL"
```

The broker accepts only offers whose minimum escrow is at most one unit of work, so many live
offers do not qualify. `last paid settlement` is the best public sign that a miner is serving.

Choose a miner on that list whose endpoint you have, then admit it:

```bash
MINER=<miner SS58 address>
ENDPOINT=https://miner.example.com
MAX_BUDGET_FLOP=1 node static-miner.mjs admit "$MODEL" "$MINER" "$ENDPOINT"
```

`admit` checks the miner's signed offer, sends the endpoint a random challenge and checks that the
session key in the offer signed the reply for this model. Only then does it write
`miners/static-miners.json`. It spends nothing. `MAX_BUDGET_FLOP` limits what
one request may be charged. It does not limit transaction fees.

The route lasts 24 hours. Run `admit` again to renew it, or with another miner to replace it. The
broker rereads the file without a restart.

## Start the broker

```bash
docker compose up -d
docker compose logs -f broker
```

Wait for the broker to report that it is listening, press Ctrl-C, then check it:

```bash
curl -fsS http://127.0.0.1:3210/health/live
curl -sS http://127.0.0.1:3210/health/ready | jq '.dependencies'
curl -fsS http://127.0.0.1:3210/v1/models | jq -r '.data[].id'
```

`catalog` and `storage` must be `ok`, and your model must be listed. `/health/ready` itself keeps
answering 503: it also wants an indexer and a settlement health URL, and FLOP publishes neither
yet. Docker may show the container as `unhealthy` for the same reason. This does not block requests
made with your API keys.

Issue one key. The quota is in FLOP and must be at least 1, or every request is refused. It limits
what the key is charged for inference, not the network fees your wallet pays.

`model_allowlist` takes the model's registry name, such as `Qwen/Qwen3-8B`, not the lowercase ID you
send in requests. The first command looks it up in your broker's model list.

```bash
REGISTRY_MODEL="$(curl -fsS http://127.0.0.1:3210/v1/models |
  jq -er --arg model "$MODEL" '.data[] | select(.id == $model) | ."x-flop".registry_model')" &&
(
umask 077
ADMIN="$(sed -n 's/^GATEWAY_ADMIN_KEY=//p' broker.env)"
jq -n --arg model "$REGISTRY_MODEL" '{owner: "first-test", quota: 2, rate_limit: 10, model_allowlist: [$model]}' |
  curl -fsS http://127.0.0.1:3210/admin/keys -H "X-Gateway-Admin-Key: $ADMIN" \
    -H 'Content-Type: application/json' --data @- > key.json
)
jq '{id, prefix, quota}' key.json
```

The full key is in `key.json` and is shown only once.

## Send one verified request

This spends Test FLOP. Run `node cost.mjs` first. `x-flop-miner` pins the miner, so the broker
fails rather than choosing another one.

```bash
KEY="$(jq -r .key key.json)"
REQUEST_ID="$(node -p 'crypto.randomUUID()')"
jq -n --arg model "$MODEL" '{model: $model, max_tokens: 64, messages: [{role: "user", content: "Name three primes."}]}' |
  curl -sS --max-time 300 http://127.0.0.1:3210/v1/chat/completions \
    -H "Authorization: Bearer $KEY" -H "Idempotency-Key: $REQUEST_ID" -H "x-flop-miner: $MINER" \
    -H 'Content-Type: application/json' --data @- > answer.json
jq '{error, answer: .choices[0].message.content, receipt: .x_flop_receipt}' answer.json
```

If the connection drops, do not send a new request: the first may have been paid. Look up its
receipt with the same `REQUEST_ID`.

The channel stays open for about three minutes in case you send more, then the broker closes it.
Wait, then read the receipt until `state` is `settled`:

```bash
curl -sS "http://127.0.0.1:3210/v1/keys/me/receipts/$REQUEST_ID" -H "Authorization: Bearer $KEY" |
  jq '{state, channel_id, settled_spend}'
```

That is your broker's own record. Now check the chain through the public explorer, which your
broker does not control:

```bash
CHANNEL="$(jq -r .x_flop_receipt.channelId answer.json)"
curl -fsS "https://testnet.flopscan.io/api/compute-channels/$CHANNEL" |
  jq '{miner, agent, status, paymentStatus, observationHead, minerPaid, tx: .settlement.extrinsicHash}'
echo "https://testnet.flopscan.io/channels/$CHANNEL"
```

The request is verified when all of these hold:

| Field | Expected | What it shows |
|---|---|---|
| `miner` | Your `$MINER` | The miner you chose was paid |
| `agent` | Your broker wallet's address | Your broker paid it |
| `status` and `paymentStatus` | `settled` and `PAID` | The channel closed and paid out |
| `observationHead` | `finalized` | The result cannot be rolled back |
| `minerPaid` | More than zero | The miner received Test FLOP |

The broker accepts an answer only if it is signed by the session key you checked in `admit`. This
shows which miner answered and that it was paid. It does not prove which hardware the miner used.

## Keep it running

- Run one broker per wallet. Never start a second broker on the same wallet or data volume.
- Never run `docker compose down -v` while a channel is open. The volume holds the key ledger and
  the records needed to close channels. Stop the broker, then back up the whole volume in one copy.
- To stop, end traffic, wait for every receipt to settle, then run `docker compose stop`.
- To go public, put a TLS proxy in front of port 3210 and pass only the `/v1` routes your users
  need. Keep `/admin` and `/health` private.
- To upgrade, read the release notes, change the digest in `.env` and keep the same wallet and volume.

## Troubleshooting

Startup errors are in `docker compose logs broker`. The container restarts after each one, so run
`docker compose stop` while you fix it.

| Message | Cause and fix |
|---|---|
| `GATEWAY_BROKER_SIGNER_URI is required` | The wallet line in `broker.env` is missing or empty. |
| `GATEWAY_BROKER_SIGNER_URI account is not funded` | The broker wallet has no Test FLOP. Fund the address in `wallet.secret.json`. |
| `PUBLIC_GATEWAY_URL must be https://<host>/v1` | Add the `/v1` ending and use `https`. |
| `FLOP_EXPECTED_GENESIS=… contradicts the pinned genesis` | Copy the genesis hash from [testnet.md](testnet.md). |
| `static miner projection is missing or invalid` | Run `admit` before you start, and make `miners/` readable by the container. |
| `static miner projection rejected; retaining the previous configuration` | The new miners file is not valid. The broker kept the old one. Run `admit` again. |
| `credential database is bound to genesis …` | The data volume belongs to another network. Use a separate Compose project for each network. |

These come from `static-miner.mjs`:

| Message | Cause and fix |
|---|---|
| `has no valid signed offer this broker can use` | The miner's offers expired or ask for more escrow than this broker accepts. Pick another from `list`. |
| `info proof refused: HTTP …` | The endpoint is not a FLOP miner, or the miner refused. Check the URL. |
| `miner has no valid ready info proof for its pinned identity` | The miner is not ready, serves another model or is not the miner you named. |

These come from requests:

| Status and code | Cause and fix |
|---|---|
| 401 `invalid_admin_credential`, 503 `admin_api_disabled` | The admin key is wrong, or `GATEWAY_ADMIN_KEY` is not set. |
| 402 `quota_exceeded` | The key has less than 1 FLOP of quota left, or less than the request could cost. |
| 401 `model_not_allowed` | The model's registry name is not in the key's `model_allowlist`. The lowercase model ID does not match. Issue a new key with `x-flop.registry_model` from `/v1/models`. |
| 409 `request_in_progress` | The first request with this ID is still running. Read its receipt. |
| 409 `miner_unavailable` | The pinned miner is unavailable. Admit it again or pick another. |
| 429 `miner_capacity_reserved` | Other channels hold all of the miner's capacity. Wait or pick another miner. |
| 503 `model_pricing_unavailable` or `model_feed_unavailable` | The broker has no current price or route. Check that the admission has not expired. |
| 503 `provider_error` with `no valid miner-signed standing offer` | The miner has no usable offer now. Run `list` again. |
| 404 `receipt_not_found` | No record for that key and ID. Paid work may still have happened, so check the wallet's channels before you retry. |

To list the wallet's channels:

```bash
curl -fsS "https://testnet.flopscan.io/api/compute-channels?limit=20&agent=$(jq -r .address wallet.secret.json)" |
  jq '.data[] | {channelId, miner, status, paymentStatus}'
```

If the public explorer or offer service answers 503, wait a minute and try again. Report other
problems as a [gateway issue](../../../issues/new?template=gateway.yml). Leave out keys, secrets and
the contents of `broker.env`.
