# ShopPilot AI

ShopPilot AI is a commerce application with a FastAPI/PostgreSQL backend and a
Next.js frontend. It includes customer and merchant authentication, catalogue
search, carts, orders, and a Razorpay **Test Mode only** payment flow.

## What is implemented

- Customer and merchant sessions use hashed passwords and hashed bearer tokens.
- Product catalogue search supports keyword, category, price range, pagination,
  and merchant-owned product management.
- Customers can manage a stock-checked cart, create idempotent orders, view
  order history, and resume payment for existing orders.
- The shopping assistant can use Google Gemini to extract shopping
  requirements, then searches real catalogue rows and returns database-backed
  prices and stock. Set `GEMINI_API_KEY` in `backend/.env` to enable Gemini;
  otherwise, or if it is unavailable, the deterministic extractor is used.
  When enabled, the shopping query and catalogue category names are sent to
  Google. Product/customer/payment records and payment recovery data are not
  sent. Queries containing obvious email, credential-assignment, or card-number
  patterns use the local fallback instead.
- Razorpay order creation, Checkout signature verification, signed webhooks,
  event deduplication, capture tracking, recovery, and reconciliation are
  implemented in Test Mode.
- The browser calls the Next.js `/backend-api` rewrite, which forwards requests
  to the configured backend URL.

The application has not been deployed. See [known limitations](#known-limitations)
and [deployment notes](docs/deployment.md).

## Requirements

- Python 3.12
- PostgreSQL
- Node.js and npm compatible with the versions in `frontend/package.json`
- Razorpay Test Mode credentials only, when manually exercising checkout

## Local setup (PowerShell)

### Backend

Create a local environment file only if one does not already exist. Never
replace a working `.env` with the example:

```powershell
Set-Location C:\Users\kavin\Desktop\ShopPilot-AI\backend
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
py -3.12 -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
```

Edit `backend/.env` locally with the PostgreSQL connection values. For payment
testing, use the Test Mode variables described in
[docs/razorpay-test-mode.md](docs/razorpay-test-mode.md). To enable Gemini,
set `GEMINI_API_KEY` and optionally `GEMINI_MODEL` (defaults to
`gemini-3.8-flash`) in `backend/.env`. Never put secrets in frontend files or
commit `.env`.

Create the configured local database if needed, then from `backend/` run:

```powershell
.\venv\Scripts\python.exe -m app.init_db
.\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The migration command upgrades the configured database to the latest Alembic
revision. Back up important data and verify the target database before running
it. Check `http://127.0.0.1:8000/health` and open
`http://127.0.0.1:8000/docs`.

### Frontend

In another PowerShell terminal:

```powershell
Set-Location C:\Users\kavin\Desktop\ShopPilot-AI\frontend
if (-not (Test-Path .env.local)) { Copy-Item .env.example .env.local }
npm ci
npm run dev
```

Open `http://localhost:3000`. `BACKEND_API_URL` is used by the Next.js rewrite;
use an address reachable from the Next.js server in non-local deployments.

## Tests and checks

The backend integration suite uses the configured PostgreSQL database, runs
Alembic initialization, and creates/deletes uniquely named test records. Run it
only against a dedicated disposable test database—not a production or
customer-data database. For example, after creating `shoppilot_test_db` and
configuring the remaining database variables in `backend/.env`:

```powershell
Set-Location C:\Users\kavin\Desktop\ShopPilot-AI\backend
$env:DB_NAME = "shoppilot_test_db"
.\venv\Scripts\python.exe -m pytest -q
Remove-Item Env:DB_NAME
```

The frontend checks are:

```powershell
Set-Location C:\Users\kavin\Desktop\ShopPilot-AI\frontend
npm run lint
npm run build
```

Provider behavior in automated tests is mocked. The tests do not establish that
Razorpay has accepted a particular account key pair. Gemini is also mocked;
the test suite makes no Gemini API calls.

## Architecture

See [docs/architecture.md](docs/architecture.md) for the application flow,
database ownership, security boundaries, and current AI capabilities.

## Payment safety

Razorpay is restricted to Test Mode. A payment is marked paid only after
server-side verification or a valid signed webhook. Keep the key secret and
webhook secret exclusively in the backend environment. Do not retry an
uncertain payment until recovery/reconciliation confirms its state.

See [docs/razorpay-test-mode.md](docs/razorpay-test-mode.md) for configuration
and manual verification guidance.

## Known limitations

- Gemini requirement extraction is stateless and optional. It requires a
  backend API key and sends shopping queries plus catalogue category names to
  Google; payment recovery remains database-backed and does not use Gemini.
- Products have no structured technical-specification fields, so reliable
  specification comparisons are not available.
- Local webhook delivery requires a separately configured, reachable HTTPS
  endpoint; no tunnel or Razorpay dashboard settings are configured here.
- Deployment infrastructure and production secrets management have not been
  provisioned or verified. See [docs/deployment.md](docs/deployment.md).
