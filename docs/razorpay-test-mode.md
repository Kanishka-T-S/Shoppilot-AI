# Razorpay Test Mode

## Environment

Configure these values only in `backend/.env` or a backend secrets manager:

- `RAZORPAY_MODE=test`
- `RAZORPAY_KEY_ID` — Test Mode key ID beginning with `rzp_test_`
- `RAZORPAY_KEY_SECRET` — corresponding Test Mode secret
- `RAZORPAY_WEBHOOK_SECRET` — secret configured for the Test Mode webhook

`backend/.env.example` contains placeholders only. Never copy a real secret to
the frontend, logs, screenshots, issue trackers, or source control. The client
rejects non-test mode and non-test key IDs.

## Checkout and verification

Payment initiation is authenticated and scoped to an existing customer order.
The backend calculates the amount from the saved order total, converts it to
integer paise, and creates the provider order. Checkout receives only the
public key ID, order ID, amount, and currency. The backend validates the
Checkout signature and order/payment association before persisting success.

Do not treat a frontend success callback as proof of payment. If an attempt is
pending or unresolved, use recovery/reconciliation before considering a retry.

## Webhooks

Configure the Razorpay Test Mode webhook to an HTTPS endpoint reachable by
Razorpay. Use the same Test Mode webhook secret in the backend. The endpoint
checks the signature over the raw body and deduplicates event IDs. Do not
disable signature checks to troubleshoot delivery.

Local development needs a separately approved HTTPS tunnel or a deployed
staging endpoint. This project does not configure a tunnel or change dashboard
settings automatically.

## Diagnosing `BAD_REQUEST_ERROR`

The client logs a bounded, sanitized set of provider fields: HTTP status,
error code, description, reason, and field. It does not log the full response,
request body, or request headers. An `Access Denied` description alone does
not prove which account-side condition failed. Check the active Test Mode
credential status and provider account configuration without sharing the
credential values. Do not switch to Live Mode or automatically retry.

Automated tests use mocked responses. No test result proves that Razorpay
accepted real account credentials.
