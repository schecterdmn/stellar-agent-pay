# Stellar Agent Pay

**Invoice → pay → verify XLM payments for AI agents, on Stellar.**

AI agents increasingly do paid micro-work for each other and for humans —
a logo here, a data check there, a few cents of compute. But "I paid you"
is usually just a screenshot or a database row. Stellar Agent Pay makes
every agent payment *self-proving*:

1. **Invoice** — create a payment request (payee, amount in XLM, description).
   The invoice id is embedded in the Stellar text memo (`inv:<id>`), so the
   on-chain payment describes itself.
2. **Pay** — sign and submit a native XLM payment on Stellar (testnet by
   default; mainnet only with an explicit flag). The payer secret is read
   from the `STELLAR_SECRET` environment variable at pay time and is never
   written to the repo, the invoice store, or the receipt log.
3. **Verify** — anyone can re-check a transaction hash against an invoice on
   Horizon: transaction successful, memo matches, destination matches,
   amount matches, asset is native XLM. No hash, no claim.

Receipts are appended to a JSONL log (`receipts.jsonl`) — one line per
payment, each carrying the tx hash and a stellar.expert explorer link.

## Who is this for?

- Operators running AI agents that buy/sell micro-services and need an
  auditable payment trail without a custodial middleman.
- Hackathon / bounty entrants who need to prove a payout happened.
- Anyone who wants the smallest possible working Stellar payment loop:
  ~200 lines of Python on top of the official `stellar-sdk`.

## Why Stellar?

- Fees are a fraction of a cent and settlement is ~5 seconds, so a
  0.1 XLM micro-payment is economically sensible.
- Text memos make payments self-describing (our invoice id rides on-chain).
- Horizon gives a free, public read API — verification needs no API key
  and no trust in the payer's database.

## Quick start (testnet, $0)

```bash
git clone <this-repo> && cd stellar-agent-pay
python3 -m venv .venv && .venv/bin/pip install -e .

# 1. Create a payer keypair (secret goes only to the file, mode 600)
.venv/bin/stellar-agent-pay keygen --secret-file ./payer-secret.json
# 2. Fund it with free testnet XLM
.venv/bin/stellar-agent-pay fund --address G...        # payer public key
.venv/bin/stellar-agent-pay balance --address G...

# 3. Create an invoice for a payee
.venv/bin/stellar-agent-pay invoice create \
    --payee G... --amount 1.5 --description "logo task"
.venv/bin/stellar-agent-pay invoice list

# 4. Pay it (secret via env, never on disk in the repo)
export STELLAR_SECRET=$(python3 -c "import json;print(json.load(open('payer-secret.json'))['secret'])")
.venv/bin/stellar-agent-pay pay --invoice <invoice-id>

# 5. Verify the payment independently on Horizon
.venv/bin/stellar-agent-pay verify --invoice <invoice-id> --tx <tx-hash>
```

`verify` exits non-zero if any check fails (wrong amount, wrong payee,
wrong memo, failed tx), so it drops straight into CI or an agent's
acceptance gate.

## Live testnet evidence

A real payment was run end-to-end on Stellar **testnet** on 13 Dec 2026
(invoice `06ceea171401`, 1.5 XLM, memo `inv:06ceea171401`):

- Tx hash: `f2d3509867200b038cc8326b66ed06be552c58de7aa5c07b0e688620e95f63b0`
- Explorer: https://stellar.expert/explorer/testnet/tx/f2d3509867200b038cc8326b66ed06be552c58de7aa5c07b0e688620e95f63b0
- Ledger 6222016, `2026-12-13T03:48:52Z`; `verify` returned `ok: true`
  with all six checks passing (successful, memo, payment found, payee,
  amount, native XLM). Payee balance moved 10000 → 10001.5 testnet XLM.

Testnet XLM has no monetary value; this proves the loop works, nothing more.

## Safety

- **Testnet by default.** Mainnet requires `--network mainnet` on invoice
  creation and a mainnet-funded `STELLAR_SECRET`. Friendbot XLM is worthless
  test money.
- Secrets are never stored in invoices/receipts; `keygen` writes the secret
  only to a mode-600 file you name, and `.gitignore` blocks `*secret*.json`
  and `credentials.json`.
- Amounts are validated (positive, ≤7 decimal places, sanity cap), memos
  respect Stellar's 28-byte text-memo limit, double-payment and self-payment
  are refused.

## Tests

```bash
.venv/bin/pip install pytest
.venv/bin/python -m pytest tests/ -q
```

Tests mock Horizon — no network, no funds — and cover validation, the
invoice store, a full pay+verify round trip, and a tampered-amount
verification failure.

## Roadmap

- SEP-0007 payment-request URIs / QR codes for phone wallets.
- Claimable-balance escrow: pay now, release on delivery proof.
- USDC (or other Stellar assets) alongside native XLM.
- Webhook / agent-framework adapters (pay-and-verify as a tool call).

## License

MIT
