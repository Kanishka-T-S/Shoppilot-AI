# Architecture

```mermaid
flowchart LR
  Browser[Next.js customer UI] -->|same-origin /backend-api/*| Next[Next.js rewrite]
  Next -->|BACKEND_API_URL| API[FastAPI]
  API --> Routes[Auth, products, cart/orders, shopping, payments]
  Routes --> Services[Domain services]
  Services --> DB[(PostgreSQL)]
  API -->|Test Mode only| Razorpay[Razorpay API]
  Browser -->|Test Checkout.js| Checkout[Razorpay Checkout]
  Checkout -->|order, payment, signature| API
  Razorpay -->|signed webhook| API
```

## Backend

- `app/routers/` defines FastAPI endpoints and authentication dependencies.
- `app/services/` owns catalogue, order, shopping-assistant, and payment
  workflows.
- `app/models.py` and Alembic revisions define the PostgreSQL schema.
- `app/database.py` loads `backend/.env` by resolving the path relative to the
  module, then creates the SQLAlchemy engine lazily.
- `app/services/razorpay.py` is Test Mode guarded and constructs the HTTP Basic
  auth tuple from `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET`.

## Customer and order flow

The browser stores the customer bearer token in `sessionStorage`. Protected
customer routes validate a hashed session token and ownership before accessing
cart, orders, or payment attempts. The backend derives order totals from
database cart/product values rather than trusting client-supplied amounts.

## Payment flow

1. The backend locks the customer's order and creates or reuses the appropriate
   payment attempt using the idempotency key and attempt state.
2. The backend sends the amount in integer paise and INR to the Razorpay Orders
   endpoint using the Test Mode key pair.
3. The frontend receives only the public key ID, amount, currency, and provider
   order ID needed by Checkout.js.
4. The backend verifies the Checkout HMAC and provider/order association before
   changing payment state.
5. Webhooks are verified against the raw request body before deduplicated event
   processing. Reconciliation checks existing provider orders and payments;
   pending or failed linked attempts are refreshed with read-only provider
   requests. A Checkout failure callback triggers this reconciliation instead
   of being trusted as a payment-state update. It does not create another
   provider order or invent a successful payment.

## Shopping assistant

When `GEMINI_API_KEY` is configured, the backend sends the current shopping
query and catalogue category names to the configured Gemini Flash model
(`GEMINI_MODEL`, defaulting to `gemini-3.8-flash`) via the Gemini Developer
API `generateContent` endpoint to extract category, budget, keywords, and
preferences. Without a key, or when Gemini is unavailable or returns invalid
data, the existing deterministic extractor is used. The validated requirements
are applied to PostgreSQL; only database products and stock are returned as
recommendations. Product records, customer/order/payment data, and payment
recovery details are not sent to Gemini. Obvious email,
credential-assignment, or card-number patterns also disable provider use for
that request. The endpoint is stateless and does not retain conversation
context.

## Network boundaries

The browser uses the Next.js rewrite to avoid a direct cross-origin API call in
local development. Razorpay Checkout.js is loaded in the browser, but the
secret key remains backend-only. A production deployment must provide a
backend URL reachable from Next.js and a separately configured HTTPS webhook
endpoint.
