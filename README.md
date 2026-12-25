# Agent Invoice Auditor on Stellar

AI agents are starting to pay for things — API calls, compute, other agents'
work. Before an agent's payment request is settled, someone (or something)
should check it: Is the amount sane? Is it within the agreed limit? Does it
say what it's for? Has this exact invoice already been paid?

**Agent Invoice Auditor** is a small, working prototype of that check. It
audits an agent payment request and, only if the audit passes, settles it as
a real payment on the **Stellar testnet**, recording the transaction hash in
an append-only audit log. Rejected invoices settle nothing.

Built for Stellar Hacks: Full Orbit. Testnet only — the Horizon endpoint and
network passphrase are hard-coded to testnet, and accounts are funded with
free test XLM from friendbot. No mainnet, no real funds.

## Live testnet proof

A real audit + settlement run on 2026-12-24:

- **Transaction:** [`5738a44b86be5913caad51851f4b1a1193e723d9c57869b0d0390d2a750e9b9c`](https://stellar.expert/explorer/testnet/tx/5738a44b86be5913caad51851f4b1a1193e723d9c57869b0d0390d2a750e9b9c)
- **Ledger:** 6412970 · **Status:** successful
- **Payment:** 2.5 XLM (testnet), memo `agent task: invoice audit`
- **Payer (auditor account):** `GA46SLUNDYQAYG3MPTVWDI6SDTGFLF2NUWRSD7FS3I63U4UK32T7ABWZ`
- **Payee:** `GC6NTTSLQOWMKEVMH2VBMOWMUKXF65GPWIOKTT7YOIW42J6R6J33US3Q`
- **Invoice hash:** `1f7e8f802f14871f2a6ffc96d12bcaaa0e9ae786ce442ad174a46b057747d082`

Verify it yourself:

```bash
curl https://horizon-testnet.stellar.org/transactions/5738a44b86be5913caad51851f4b1a1193e723d9c57869b0d0390d2a750e9b9c
```

Submitting the same invoice a second time is rejected as a duplicate — see
`audit_log.jsonl` in this repo for both entries.

## How it works

1. **Audit** (pure, no network): the invoice is checked against the rules
   below and hashed (SHA-256 of the canonical invoice) for duplicate
   detection against previously approved invoices in `audit_log.jsonl`.
2. **Fund**: on first run, payer/payee testnet keypairs are generated and
   stored locally in `.keys.json` (mode `600`, gitignored, never printed);
   accounts are funded via [friendbot](https://friendbot.stellar.org).
3. **Settle**: if approved, a native-XLM payment with the invoice memo is
   built and signed locally with
   [stellar-sdk](https://github.com/StellarCN/py-stellar-base), then
   submitted to Horizon testnet (`POST /transactions`). Account sequence and
   submission use plain REST with explicit timeouts.
4. **Log + verify**: the result (invoice, hash, verdict, payer, tx hash,
   ledger, explorer link) is appended to `audit_log.jsonl`, and the
   transaction is fetched back from Horizon to prove it landed.

## Audit rules

An invoice is rejected if any of these fail:

| Rule | Detail |
|---|---|
| Amount | Must be a number, `> 0` |
| Limit | Must be `<= limit` XLM (default `1000`, per-invoice override) |
| Memo | Required, `<= 28` bytes (Stellar text-memo limit) |
| Destination | If given, must be a valid Stellar public key (`G...`) |
| Duplicate | Invoice hash must not match a previously approved invoice |

## Run it

Requires Python 3.10+.

```bash
pip install -r requirements.txt

# Full demo: create + friendbot-fund testnet accounts,
# audit a sample 2.5 XLM invoice, settle it, verify on Horizon
python3 auditor.py demo        # (plain `python3 auditor.py` does the same)

# Audit only — no settlement, no keys needed
python3 auditor.py audit '{"amount":"2.5","memo":"agent task","invoice_id":"inv-1"}'
python3 auditor.py audit '{"amount":5000,"memo":"","destination":"GTEST"}'
# -> rejected: over limit, missing memo, invalid destination

# Audit + settle your own invoice on testnet
python3 auditor.py settle '{"invoice_id":"inv-2","amount":"1.5","memo":"agent task: data pull"}'
```

Invoice fields: `amount` (XLM), `memo`, optional `destination` (defaults to
the stored testnet payee), optional `invoice_id`, optional `limit`.

Exit code is `0` only when the audit passes and the Horizon verification
reports `successful: true`; rejected invoices exit `1` and settle nothing.

## Files

- `auditor.py` — the whole prototype (audit, friendbot funding, settlement,
  verification). Standard library + `stellar-sdk` for local signing.
- `requirements.txt` — `stellar-sdk`
- `audit_log.jsonl` — append-only audit trail (public testnet data only)
- `.keys.json` — local testnet secrets, mode `600`, gitignored, never
  committed or printed

## Why Stellar

Agent payments need to be fast, cheap, and auditable. Stellar settles in
seconds for a fraction of a cent, memos carry the "what was this for"
context on-chain, and Horizon makes the audit trail trivially verifiable by
anyone. The auditor pattern generalises: per-agent limits, allow-listed
destinations, and duplicate protection are exactly the guardrails agent
wallets will need.

## Roadmap

- Per-agent policies (limits, destination allow-lists, velocity caps)
- Soroban contract enforcing the audit rules on-chain
- HTTP API so agents can request audited settlement directly
- Mainnet mode behind explicit configuration (never the default)

## License

MIT
