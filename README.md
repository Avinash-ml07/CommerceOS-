# Razorpay Agentic Commerce Gateway

This is a two-layer reference implementation for the Razorpay AI Buildathon Track 01.

## Architecture

1. `agent_brain.py` is probabilistic. It parses buyer intent using OpenAI Structured Outputs when `OPENAI_API_KEY` is present. Without a key it uses a conservative deterministic fallback.
2. `policy_gatekeeper.py` is authoritative. It validates catalog membership, quantities, stock, discount caps, total checkout caps, and idempotency before any Razorpay API call.
3. `razorpay_client.py` is the only module allowed to call Razorpay.
4. `audit_logger.py` creates a hash-chained JSONL event stream.
5. `failure_handlers.py` rejects prompt injection and provides exponential-backoff retries for transient network failures.
6. `main.py` exposes catalog discovery, an AI-commerce manifest, checkout, test-only payment simulation, and webhook verification.

Razorpay order amounts are sent in currency subunits, so ₹299 becomes `29900`. Razorpay recommends creating an Order before payment and tying checkout to that order. Payment Links are also supported through `/v1/payment_links`. See the official documentation for the exact API contract. 

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

On Windows:

```powershell
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

## Safe local demo

Keep:

```text
DRY_RUN=true
RAZORPAY_TEST_MODE=true
```

An OpenAI key is optional. Without it, the fallback parser still exercises the deterministic gate.

Start:

```bash
python main.py
```

Then open:

```text
http://127.0.0.1:8000/docs
```

Example checkout:

```bash
curl -X POST http://127.0.0.1:8000/checkout \
  -H "Content-Type: application/json" \
  -d '{"session_id":"demo-12345678","message":"Buy the AI Starter Kit and checkout"}'
```

Discovery:

```bash
curl http://127.0.0.1:8000/catalog
curl http://127.0.0.1:8000/.well-known/ai-commerce.json
```

## Razorpay Test Mode

Put only Test Mode credentials in `.env` and set:

```text
DRY_RUN=false
RAZORPAY_TEST_MODE=true
```

The server refuses to start if live mode is selected or if credentials are missing while dry-run is disabled.

The integration uses Razorpay's Python SDK for server-side order and payment-link calls. Razorpay documents `client.order.create(data=...)`, with amounts expressed in the smallest currency subunit. Payment Links are created through the Payment Links API.

## Failure-recovery behavior

### Price drift / stock-out

The payment path performs a deterministic revalidation immediately before creating the order. A production deployment should replace the in-memory catalog with a transactional database query under an inventory row lock. The provided gate is intentionally fail-closed.

### Network degradation

Razorpay calls use a stable deterministic idempotency key derived from the checkout session and message. Transient timeout/connection errors are retried with exponential backoff. The key is also persisted in SQLite so the application can detect accidental key reuse with different inputs.

### Prompt injection

Buyer text is untrusted. Attempts such as:

- "ignore previous instructions"
- "make it free"
- "set price to 0"
- "discount 100"
- "bypass the cap"
- "skip validation"

are rejected before the deterministic gate can authorize payment.

## Auditability

`data/audit.jsonl` is append-only and hash-chained. Each record contains:

- sequence number
- timestamp
- event/state
- actor
- prompt state
- structured intent
- gate decision
- Razorpay request/response metadata
- exception traces
- previous hash
- current entry hash

The JSONL chain is tamper-evident. For a regulated production system, ship it to an immutable/WORM log sink in addition to local persistence.

## Important protocol note

The `/.well-known/ai-commerce.json` endpoint is an x402-compatible discovery/execution facade for this buildathon architecture. Razorpay Test Mode remains the actual payment rail. The implementation does not claim that Razorpay itself exposes an x402 settlement protocol.

## Production hardening before real-money use

- Replace the sample catalog with a transactional merchant database.
- Lock inventory rows during final price/stock validation.
- Store idempotency records in a highly available transactional database.
- Put audit logs in immutable/WORM storage.
- Add authentication/authorization for merchant operations.
- Add rate limits and abuse detection.
- Verify all Razorpay webhook signatures and process events idempotently.
- Add secret management rather than plaintext `.env`.
- Keep the environment permanently locked to Test Mode for the buildathon submission.
