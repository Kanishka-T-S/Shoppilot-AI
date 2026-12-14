# Deployment notes

No deployment has been performed or verified.

## Before deploying

- Provision PostgreSQL on a private network and configure backups/restore tests.
- Store database and Razorpay Test Mode secrets in the hosting platform's
  secret manager; do not build them into frontend assets or images.
- If Gemini is enabled, store `GEMINI_API_KEY` only in the backend secret
  manager and optionally configure `GEMINI_MODEL` there (defaults to
  `gemini-3.8-flash`). Shopping queries and catalogue category names are sent to
  Google; never send payment recovery data through this integration.
- Set `BACKEND_API_URL` to an address reachable from the Next.js server. Do not
  use `127.0.0.1` unless both services share the same host/network namespace.
- Terminate TLS at the platform or reverse proxy and expose only required
  routes. The frontend proxy avoids local browser CORS, but does not replace
  server/network access controls. If a deployment sends browser requests directly
  to FastAPI instead of `/backend-api`, configure explicit origins via
  `CORS_ALLOW_ORIGINS` (never `*`).
- Review the Alembic revision and take a verified database backup before
  applying migrations. The current migration chain is forward-only.
- Configure the Razorpay Test Mode webhook URL and secret only after the
  endpoint is deployed over HTTPS. Verify signature handling and event delivery
  before any manual checkout test.
- Add platform-specific health checks for `/health`; verify database
  connectivity and logs without exposing credentials or payment data.
- Configure monitoring, rate limits, secure cookie/session policy, CSP for the
  Checkout.js script, and incident/credential-rotation procedures.

## Not verified here

No cloud resources were created, no production build was deployed, no external
webhook endpoint was configured, and no Razorpay API call was made.
