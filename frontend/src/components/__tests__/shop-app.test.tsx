import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useEffect, useRef } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import ShopApp from "@/components/shop-app";
import type {
  Cart,
  CustomerOrder,
  PaymentAttempt,
  PaymentRecovery,
  PaymentVerification,
  Product,
  ShoppingChatResponse,
} from "@/lib/shop-api";

let scriptShouldFail = false;

vi.mock("next/script", () => ({
  default: function MockScript({
    onReady,
    onError,
  }: {
    onReady?: () => void;
    onError?: () => void;
  }) {
    const fired = useRef(false);
    useEffect(() => {
      if (fired.current) return;
      fired.current = true;
      if (scriptShouldFail) {
        onError?.();
      } else {
        onReady?.();
      }
    });
    return null;
  },
}));

const sampleProducts: Product[] = [
  {
    id: "prod-1",
    name: "ProBook Laptop",
    description: "Programming laptop",
    price: "48000.00",
    category: "Laptops",
    stock_quantity: 5,
    currency: "INR",
    image_url: "https://example.com/probook.png",
    merchant_id: "merch-1",
  },
  {
    id: "prod-2",
    name: "Travel Projector",
    description: "Out of stock projector",
    price: "9000.00",
    category: "Projectors",
    stock_quantity: 0,
    currency: "INR",
    image_url: null,
    merchant_id: "merch-1",
  },
  {
    id: "prod-3",
    name: "Other Seller Headphones",
    description: "From another merchant",
    price: "4000.00",
    category: "Audio",
    stock_quantity: 4,
    currency: "INR",
    image_url: "javascript:alert(1)",
    merchant_id: "merch-2",
  },
];

const emptyCart: Cart = {
  items: [],
  subtotal: "0.00",
  currency: null,
  merchant_id: null,
};

function makeOrder(overrides: Partial<CustomerOrder> = {}): CustomerOrder {
  return {
    id: "order-1",
    order_number: "SP-ORDER-001",
    status: "pending",
    payment_status: "unpaid",
    paid_at: null,
    payment_attention_required: false,
    currency: "INR",
    subtotal: "48000.00",
    total: "48000.00",
    idempotency_key: "intent-key-1",
    created_at: "2026-12-12T05:00:00Z",
    updated_at: "2026-12-12T05:00:00Z",
    items: [
      {
        product_id: "prod-1",
        product_name: "ProBook Laptop",
        quantity: 1,
        unit_price: "48000.00",
      },
    ],
    ...overrides,
  };
}

type MockHandler = (
  url: string,
  init?: RequestInit,
) => Promise<Response> | Response;

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function setupFetch(handler: MockHandler) {
  const spy = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    return handler(url, init);
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

function installRazorpayMock(
  behavior: "success" | "failed" | "dismiss",
) {
  const calls: Array<{
    options: {
      order_id: string;
      handler: (resp: {
        razorpay_order_id: string;
        razorpay_payment_id: string;
        razorpay_signature: string;
      }) => void;
      modal: { ondismiss: () => void };
    };
  }> = [];

  class MockRazorpay {
    private failedHandler?: (resp: {
      error?: { description?: string };
    }) => void;
    private readonly options;

    constructor(options: {
      order_id: string;
      handler: (resp: {
        razorpay_order_id: string;
        razorpay_payment_id: string;
        razorpay_signature: string;
      }) => void;
      modal: { ondismiss: () => void };
    }) {
      this.options = options;
      calls.push({ options });
    }

    on(
      event: string,
      handler: (resp: { error?: { description?: string } }) => void,
    ) {
      if (event === "payment.failed") {
        this.failedHandler = handler;
      }
    }

    open() {
      if (behavior === "success") {
        this.options.handler({
          razorpay_order_id: this.options.order_id,
          razorpay_payment_id: "pay_test_123",
          razorpay_signature: "sig_test_123",
        });
      } else if (behavior === "failed") {
        this.failedHandler?.({
          error: { description: "Card declined in Test Mode." },
        });
      } else if (behavior === "dismiss") {
        this.options.modal.ondismiss();
      }
    }

    close() {
      // No-op mock
    }
  }

  window.Razorpay = MockRazorpay as unknown as typeof window.Razorpay;
  return calls;
}

function seedSignedInSession() {
  sessionStorage.setItem("shoppilot.customer.access-token", "tok_test_valid");
  sessionStorage.setItem("shoppilot.customer.email", "ada@example.com");
}

describe("ShopApp integration", () => {
  beforeEach(() => {
    scriptShouldFail = false;
    sessionStorage.clear();
  });

  it("handles authentication, expired 401 on boot, and runtime 401 logout", async () => {
    const user = userEvent.setup();
    sessionStorage.setItem("shoppilot.customer.access-token", "expired-tok");
    sessionStorage.setItem("shoppilot.customer.email", "old@example.com");
    sessionStorage.setItem(
      "shoppilot.order.intent",
      JSON.stringify({ fingerprint: "x", key: "k" }),
    );

    let phase: "boot" | "signed_in" | "expired" = "boot";
    setupFetch(async (url, init) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/customer-auth/login") {
        phase = "signed_in";
        return jsonResponse({
          access_token: "fresh-token",
          expires_at: "2026-12-13T00:00:00Z",
          customer_id: "cust-1",
        });
      }
      if (url === "/backend-api/cart" && (!init?.method || init.method === "GET")) {
        if (phase === "boot") {
          return jsonResponse({ detail: "Invalid or expired session." }, 401);
        }
        return jsonResponse(emptyCart);
      }
      if (url === "/backend-api/orders") {
        if (phase === "boot") {
          return jsonResponse({ detail: "Invalid or expired session." }, 401);
        }
        return jsonResponse([]);
      }
      if (url === "/backend-api/cart/items") {
        phase = "expired";
        return jsonResponse({ detail: "Session expired." }, 401);
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    expect(
      await screen.findByText(/Your session has expired or was signed out/i),
    ).toBeInTheDocument();
    expect(sessionStorage.getItem("shoppilot.customer.access-token")).toBeNull();
    expect(sessionStorage.getItem("shoppilot.order.intent")).toBeNull();

    await user.type(screen.getByLabelText("Email"), "ada@example.com");
    await user.type(screen.getByLabelText("Password"), "StrongPassword123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("You’re signed in.")).toBeInTheDocument();
    expect(screen.getByText("ProBook Laptop")).toBeInTheDocument();

    // Runtime 401 clears auth state cleanly
    const addButtons = screen.getAllByRole("button", { name: "Add to cart" });
    await user.click(addButtons[0]);

    expect(
      await screen.findByText(/Your session has expired or was signed out/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Sign in" }),
    ).toBeInTheDocument();
    expect(sessionStorage.getItem("shoppilot.customer.access-token")).toBeNull();
  });

  it("validates shopping assistant input and shows Gemini/fallback copy and results", async () => {
    const user = userEvent.setup();
    seedSignedInSession();
    const chatResponse: ShoppingChatResponse = {
      status: "success",
      message: "Here are the best matches.",
      requirements: {
        category: "Laptops",
        min_budget: null,
        max_budget: "50000",
        keywords: ["programming"],
        preferences: ["portable"],
        budget_conflict: false,
      },
      recommendations: [
        {
          product_id: "prod-1",
          name: "ProBook Laptop",
          price: "48000.00",
          currency: "INR",
          description: "Programming laptop",
          category: "Laptops",
          stock_quantity: 5,
          image_url: "https://example.com/probook.png",
          explanation: "Matches Laptops category; 5 in stock.",
        },
        {
          product_id: "prod-2",
          name: "Travel Projector",
          price: "9000.00",
          currency: "INR",
          description: null,
          category: "Projectors",
          stock_quantity: 0,
          image_url: null,
          explanation: "Out of stock item.",
        },
      ],
    };

    const fetchSpy = setupFetch(async (url) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(emptyCart);
      if (url === "/backend-api/orders") return jsonResponse([]);
      if (url === "/backend-api/shopping/chat") {
        return jsonResponse(chatResponse);
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    expect(
      await screen.findByText(/Uses optional Google Gemini AI/i),
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/no external AI provider is configured/i),
    ).not.toBeInTheDocument();

    const input = screen.getByPlaceholderText(/laptop for programming/i);
    await user.type(input, "hi");
    expect(
      screen.getByText(/Enter at least 3 characters to ask the assistant/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Get suggestions" }),
    ).toBeDisabled();

    await user.clear(input);
    await user.type(input, "laptop under 50000");
    await user.click(screen.getByRole("button", { name: "Get suggestions" }));

    expect(
      await screen.findByText("Here are the best matches."),
    ).toBeInTheDocument();
    expect(screen.getByText("Category: Laptops")).toBeInTheDocument();
    expect(screen.getByText("Keywords: programming")).toBeInTheDocument();
    expect(fetchSpy).toHaveBeenCalledWith(
      "/backend-api/shopping/chat",
      expect.objectContaining({ method: "POST" }),
    );
  });

  it("handles loading, error+retry, empty catalogue, filters, and cart stock warnings", async () => {
    const user = userEvent.setup();
    seedSignedInSession();

    let productCalls = 0;
    const staleStockCart: Cart = {
      items: [
        {
          product_id: "prod-1",
          product_name: "ProBook Laptop",
          quantity: 3,
          unit_price: "48000.00",
          subtotal: "144000.00",
          currency: "INR",
          available_stock: 1,
        },
      ],
      subtotal: "144000.00",
      currency: "INR",
      merchant_id: "merch-1",
    };

    setupFetch(async (url) => {
      if (url.startsWith("/backend-api/products")) {
        productCalls += 1;
        if (productCalls === 1) {
          return jsonResponse({ detail: "Database unavailable" }, 500);
        }
        if (url.includes("q=nonexistent")) {
          return jsonResponse([]);
        }
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(staleStockCart);
      if (url === "/backend-api/orders") return jsonResponse([]);
      return jsonResponse({});
    });

    render(<ShopApp />);

    expect(
      await screen.findByText(/Unable to load products: Database unavailable/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    expect(
      await screen.findByRole("heading", { name: "ProBook Laptop" }),
    ).toBeInTheDocument();

    // Unsafe javascript: image URL is blocked, safe https image URL is rendered
    const images = screen.getAllByRole("img");
    expect(images).toHaveLength(1);
    expect(images[0]).toHaveAttribute("src", "https://example.com/probook.png");

    // Cart shows insufficient stock warning and blocks checkout
    expect(
      screen.getByText(/Only 1 in stock — reduce quantity before checkout/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Create order & pay" }),
    ).toBeDisabled();

    // Different seller product is flagged
    expect(
      screen.getByText(/Cart allows one seller and currency at a time/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Different seller" }),
    ).toBeDisabled();

    // Empty search + Clear filters
    await user.type(screen.getByLabelText("Search products"), "nonexistent");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(
      await screen.findByText(/No products found\. Try another search\./i),
    ).toBeInTheDocument();
    await user.click(
      screen.getAllByRole("button", { name: "Clear filters" })[0],
    );
    expect(
      await screen.findByRole("heading", { name: "ProBook Laptop" }),
    ).toBeInTheDocument();
  });

  it("creates order even when Razorpay script fails and refreshes catalogue stock", async () => {
    const user = userEvent.setup();
    scriptShouldFail = true;
    seedSignedInSession();

    const cartWithOne: Cart = {
      items: [
        {
          product_id: "prod-1",
          product_name: "ProBook Laptop",
          quantity: 1,
          unit_price: "48000.00",
          subtotal: "48000.00",
          currency: "INR",
          available_stock: 5,
        },
      ],
      subtotal: "48000.00",
      currency: "INR",
      merchant_id: "merch-1",
    };
    let orderCreated = false;

    setupFetch(async (url, init) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(
          orderCreated
            ? [{ ...sampleProducts[0], stock_quantity: 4 }]
            : sampleProducts,
        );
      }
      if (url === "/backend-api/cart") {
        return jsonResponse(orderCreated ? emptyCart : cartWithOne);
      }
      if (url === "/backend-api/orders" && init?.method === "POST") {
        orderCreated = true;
        return jsonResponse(makeOrder(), 201);
      }
      if (url === "/backend-api/orders") {
        return jsonResponse(orderCreated ? [makeOrder()] : []);
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    const createBtn = await screen.findByRole("button", {
      name: "Create order & pay",
    });
    expect(createBtn).toBeEnabled();
    await user.click(createBtn);

    expect(
      await screen.findByRole("dialog"),
    ).toHaveTextContent(/Complete Demo Payment/i);
    expect(screen.getByText("4 in stock")).toBeInTheDocument();
  });

  it("handles payment success, verification attention_required, failure, and dismissal", async () => {
    const user = userEvent.setup();
    seedSignedInSession();

    let currentOrder = makeOrder();
    let verifyPayload: PaymentVerification = {
      attempt_id: "att-1",
      order_id: "order-1",
      payment_status: "paid",
      attempt_status: "paid",
      attention_required: false,
    };
    let failureReconciliations = 0;

    const attempt: PaymentAttempt = {
      id: "att-1",
      order_id: "order-1",
      amount_paise: 4800000,
      currency: "INR",
      status: "pending",
      razorpay_order_id: "order_rzp_1",
      key_id: "rzp_test_key",
    };

    setupFetch(async (url, init) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(emptyCart);
      if (url === "/backend-api/orders" && (!init?.method || init.method === "GET")) {
        return jsonResponse([currentOrder]);
      }
      if (url === "/backend-api/orders/order-1") {
        return jsonResponse(currentOrder);
      }
      if (url === "/backend-api/orders/order-1/payments") {
        currentOrder = { ...currentOrder, payment_status: "pending" };
        return jsonResponse(attempt, 201);
      }
      if (url === "/backend-api/orders/order-1/payments/reconcile") {
        failureReconciliations += 1;
        currentOrder = { ...currentOrder, payment_status: "failed" };
        return jsonResponse({
          outcome: "failed",
          attempt_id: attempt.id,
          order_id: "order-1",
          attempt_status: "failed",
          razorpay_order_id: attempt.razorpay_order_id,
        });
      }
      if (url === "/backend-api/payments/verify") {
        currentOrder = {
          ...currentOrder,
          status: verifyPayload.payment_status === "paid" ? "processing" : "pending",
          payment_status: verifyPayload.payment_status,
          payment_attention_required: verifyPayload.attention_required,
        };
        return jsonResponse(verifyPayload);
      }
      if (url === "/backend-api/orders/order-1/payment-recovery") {
        const recovery: PaymentRecovery = {
          order_id: "order-1",
          order_status: currentOrder.status,
          payment_status: currentOrder.payment_status,
          action: currentOrder.payment_attention_required
            ? "manual_reconciliation"
            : "continue_payment",
          message: currentOrder.payment_attention_required
            ? "Contact support; do not retry."
            : "Continue the existing Razorpay payment attempt.",
          can_retry: false,
          payment_attention_required: currentOrder.payment_attention_required,
          latest_attempt_id: "att-1",
        };
        return jsonResponse(recovery);
      }
      return jsonResponse({});
    });

    // 1) Dismiss checkout -> syncs pending status
    installRazorpayMock("dismiss");
    const { unmount } = render(<ShopApp />);
    const razorpayBtn = await screen.findByRole("button", {
      name: "Pay with Razorpay (Test Mode)",
    });
    await user.click(razorpayBtn);
    expect(
      await screen.findByText(/Checkout was closed/i),
    ).toBeInTheDocument();
    expect(await screen.findByText(/payment pending/i)).toBeInTheDocument();

    // 2) Payment failed event
    installRazorpayMock("failed");
    await user.click(
      screen.getByRole("button", { name: "Pay with Razorpay (Test Mode)" }),
    );
    expect(
      await screen.findByText("Card declined in Test Mode."),
    ).toBeInTheDocument();
    await waitFor(() => expect(failureReconciliations).toBe(1));
    expect(currentOrder.payment_status).toBe("failed");

    // 3) Paid with attention_required -> keeps panel open & disables retry
    verifyPayload = {
      attempt_id: "att-1",
      order_id: "order-1",
      payment_status: "paid",
      attempt_status: "paid",
      attention_required: true,
    };
    installRazorpayMock("success");
    await user.click(
      screen.getByRole("button", { name: "Pay with Razorpay (Test Mode)" }),
    );
    expect(
      await screen.findByText(/manual review is required\. Do not retry/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("alert"),
    ).toHaveTextContent(/Manual attention required/i);
    expect(
      screen.getByRole("button", { name: "Continue to payment" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", { name: "Pay with Razorpay (Test Mode)" }),
    ).toBeDisabled();
    unmount();

    // 4) Clean paid verification
    currentOrder = makeOrder();
    verifyPayload = {
      attempt_id: "att-1",
      order_id: "order-1",
      payment_status: "paid",
      attempt_status: "paid",
      attention_required: false,
    };
    installRazorpayMock("success");
    render(<ShopApp />);
    await user.click(
      await screen.findByRole("button", { name: "Pay with Razorpay (Test Mode)" }),
    );
    expect(
      await screen.findByText("Payment verified for order SP-ORDER-001."),
    ).toBeInTheDocument();
  });

  it("supports payment recovery, reconciliation, order history view-all, and cancellation", async () => {
    const user = userEvent.setup();
    seedSignedInSession();

    const manyOrders: CustomerOrder[] = Array.from({ length: 6 }, (_, idx) =>
      makeOrder({
        id: `order-${idx + 1}`,
        order_number: `SP-ORDER-00${idx + 1}`,
        status: idx === 0 ? "pending" : "delivered",
        payment_status: idx === 0 ? "pending" : "paid",
        paid_at: idx === 0 ? null : "2026-12-12T05:10:00Z",
      }),
    );

    setupFetch(async (url, init) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(emptyCart);
      if (url === "/backend-api/orders" && (!init?.method || init.method === "GET")) {
        return jsonResponse(manyOrders);
      }
      if (url === "/backend-api/orders/order-1") {
        return jsonResponse(manyOrders[0]);
      }
      if (url === "/backend-api/orders/order-1/payment-recovery") {
        return jsonResponse({
          order_id: "order-1",
          order_status: "pending",
          payment_status: "pending",
          action: "await_reconciliation",
          message:
            "Payment status is not yet confirmed. Do not start another attempt; check the payment status to reconcile the existing provider order.",
          can_retry: false,
          payment_attention_required: false,
          latest_attempt_id: "att-1",
        } satisfies PaymentRecovery);
      }
      if (url === "/backend-api/orders/order-1/payments/reconcile") {
        return jsonResponse({
          outcome: "already_linked",
          attempt_id: "att-1",
          order_id: "order-1",
          attempt_status: "pending",
          razorpay_order_id: null,
        });
      }
      if (url === "/backend-api/orders/order-1/cancel") {
        manyOrders[0] = { ...manyOrders[0], status: "cancelled" };
        return jsonResponse(manyOrders[0]);
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    // Recovery guidance disables Continue to payment when await_reconciliation
    await user.click(
      await screen.findByRole("button", {
        name: "View payment recovery guidance",
      }),
    );
    expect(
      await screen.findByText(/await reconciliation:/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Continue to payment" }),
    ).toBeDisabled();

    // Check payment status handles an already-confirmed provider order clearly
    await user.click(
      screen.getByRole("button", { name: "Check payment status" }),
    );
    expect(
      await screen.findByText(
        /linked to a Razorpay payment order and is still awaiting confirmation/i,
      ),
    ).toBeInTheDocument();

    // View all orders & expand items
    expect(screen.queryByText("SP-ORDER-006")).not.toBeInTheDocument();
    await user.click(
      screen.getByRole("button", { name: "View all orders (6)" }),
    );
    expect(screen.getByText("SP-ORDER-006")).toBeInTheDocument();

    const recentSection = screen
      .getByRole("heading", { name: "Recent orders" })
      .closest("section")!;
    const itemButtons = within(recentSection).getAllByRole("button", {
      name: /View items/i,
    });
    await user.click(itemButtons[0]);
    expect(within(recentSection).getByText(/ProBook Laptop × 1/)).toBeInTheDocument();

    // Cancel pending order
    const cancelBtn = within(recentSection).getByRole("button", {
      name: "Cancel",
    });
    await user.click(cancelBtn);
    expect(
      await screen.findByText(
        "Order SP-ORDER-001 was cancelled and stock has been restored.",
      ),
    ).toBeInTheDocument();
  });

  it("polls pending orders with bounded interval and stops when paid", async () => {
    vi.useFakeTimers();
    seedSignedInSession();
    let orderState = makeOrder({ payment_status: "pending" });

    setupFetch(async (url) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(emptyCart);
      if (url === "/backend-api/orders") return jsonResponse([orderState]);
      if (url === "/backend-api/orders/order-1") {
        return jsonResponse(orderState);
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(
      screen.getByRole("heading", { name: "SP-ORDER-001" }),
    ).toBeInTheDocument();

    // Simulate webhook marking order paid before first poll fires
    orderState = makeOrder({
      status: "processing",
      payment_status: "paid",
      paid_at: "2026-12-12T05:15:00Z",
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });

    expect(
      screen.getByText("Payment confirmed for order SP-ORDER-001."),
    ).toBeInTheDocument();
    vi.useRealTimers();
  });

  it("completes demo payment flow on Continue to payment without calling Razorpay", async () => {
    const user = userEvent.setup();
    seedSignedInSession();
    const razorpaySpy = vi.fn();
    window.Razorpay = razorpaySpy as unknown as typeof window.Razorpay;

    let currentOrder = makeOrder();
    let demoBody: { payment_method?: string } | null = null;

    setupFetch(async (url, init) => {
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(sampleProducts);
      }
      if (url === "/backend-api/cart") return jsonResponse(emptyCart);
      if (url === "/backend-api/orders" && (!init?.method || init.method === "GET")) {
        return jsonResponse([currentOrder]);
      }
      if (url === "/backend-api/orders/order-1") {
        return jsonResponse(currentOrder);
      }
      if (url === "/backend-api/orders/order-1/demo-payment") {
        demoBody = JSON.parse(String(init?.body ?? "{}")) as {
          payment_method?: string;
        };
        currentOrder = makeOrder({
          status: "processing",
          payment_status: "paid",
          paid_at: "2026-12-14T15:30:00Z",
        });
        return jsonResponse({
          attempt_id: "att-demo-1",
          order_id: "order-1",
          order_number: "SP-ORDER-001",
          payment_status: "paid",
          order_status: "processing",
          attempt_status: "paid",
          amount_paise: 4800000,
          currency: "INR",
          payment_method: demoBody.payment_method ?? "upi",
          transaction_reference: "DEMO-ABC123DEF456",
          is_demo: true,
          paid_at: "2026-12-14T15:30:00Z",
        });
      }
      return jsonResponse({});
    });

    render(<ShopApp />);

    await user.click(
      await screen.findByRole("button", { name: "Continue to payment" }),
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent(/DEMO CHECKOUT/i);
    expect(dialog).toHaveTextContent("₹48,000");
    expect(within(dialog).getByLabelText("UPI")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Card")).toBeInTheDocument();
    expect(within(dialog).getByLabelText("Net Banking")).toBeInTheDocument();

    await user.click(within(dialog).getByLabelText("Card"));
    await user.click(within(dialog).getByRole("button", { name: "Pay Now" }));

    const confirmation = await screen.findByRole("region", {
      name: "Demo payment confirmation",
    });
    expect(confirmation).toHaveTextContent("Payment Successful");
    expect(confirmation).toHaveTextContent(
      /Simulated DEMO transaction — not processed by Razorpay/i,
    );
    expect(confirmation).toHaveTextContent("ID: order-1");
    expect(confirmation).toHaveTextContent("DEMO-ABC123DEF456");
    expect(demoBody).toEqual({ payment_method: "card" });
    expect(razorpaySpy).not.toHaveBeenCalled();

    const recentSection = screen
      .getByRole("heading", { name: "Recent orders" })
      .closest("section")!;
    expect(within(recentSection).getByText("paid")).toBeInTheDocument();
  });

  it("compares 2 to 4 products, enforces max 4, handles loading/error, and adds to cart", async () => {
    const user = userEvent.setup();
    sessionStorage.setItem("shoppilot.customer.access-token", "cust-token");
    sessionStorage.setItem(
      "shoppilot.customer.email",
      "customer@example.invalid",
    );

    const catalogue: Product[] = [
      {
        id: "p-1",
        name: "AeroBook Pro",
        description: "14-inch laptop",
        price: "79990.00",
        category: "Laptop",
        stock_quantity: 5,
        currency: "INR",
        image_url: null,
        merchant_id: "m-1",
        specifications: { Processor: "Core Ultra 7", RAM: "16 GB" },
      },
      {
        id: "p-2",
        name: "LiteBook Air",
        description: "13-inch laptop",
        price: "54990.00",
        category: "Laptop",
        stock_quantity: 3,
        currency: "INR",
        image_url: null,
        merchant_id: "m-1",
        specifications: { Processor: "Ryzen 5" },
      },
      {
        id: "p-3",
        name: "WorkBook 15",
        description: "Office laptop",
        price: "62000.00",
        category: "Laptop",
        stock_quantity: 2,
        currency: "INR",
        image_url: null,
        merchant_id: "m-1",
      },
      {
        id: "p-4",
        name: "DevBook X",
        description: "Developer laptop",
        price: "92000.00",
        category: "Laptop",
        stock_quantity: 4,
        currency: "INR",
        image_url: null,
        merchant_id: "m-1",
      },
      {
        id: "p-5",
        name: "ExtraBook Z",
        description: "Fifth laptop",
        price: "49000.00",
        category: "Laptop",
        stock_quantity: 6,
        currency: "INR",
        image_url: null,
        merchant_id: "m-1",
      },
    ];

    let compareCallCount = 0;
    let addedProductId: string | null = null;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.startsWith("/backend-api/products")) {
        return jsonResponse(catalogue);
      }
      if (url === "/backend-api/cart" && (!init?.method || init.method === "GET")) {
        return jsonResponse({
          items: [],
          subtotal: "0.00",
          currency: null,
          merchant_id: null,
        });
      }
      if (url === "/backend-api/orders") {
        return jsonResponse([]);
      }
      if (url === "/backend-api/shopping/compare") {
        compareCallCount += 1;
        if (compareCallCount === 1) {
          return jsonResponse({ detail: "Temporary comparison outage" }, 503);
        }
        const source = compareCallCount === 2 ? "gemini" : "deterministic";
        return jsonResponse({
          products: [
            {
              id: "p-1",
              sku: "SKU-1",
              name: "AeroBook Pro",
              description: "14-inch laptop",
              price: "79990.00",
              category: "Laptop",
              stock_quantity: 5,
              in_stock: true,
              image_url: null,
              currency: "INR",
              specifications: {
                Processor: "Core Ultra 7",
                RAM: "16 GB",
                Battery: "Not available",
              },
            },
            {
              id: "p-2",
              sku: "SKU-2",
              name: "LiteBook Air",
              description: "13-inch laptop",
              price: "54990.00",
              category: "Laptop",
              stock_quantity: 3,
              in_stock: true,
              image_url: null,
              currency: "INR",
              specifications: {
                Processor: "Ryzen 5",
                RAM: "Not available",
                Battery: "Not available",
              },
            },
          ],
          comparison_rows: [
            {
              key: "price",
              label: "Price",
              values: { "p-1": "₹79,990.00", "p-2": "₹54,990.00" },
            },
            {
              key: "spec:RAM",
              label: "RAM",
              values: { "p-1": "16 GB", "p-2": "Not available" },
            },
          ],
          summary:
            "LiteBook Air is ₹25,000 cheaper, while AeroBook Pro includes 16 GB RAM.",
          trade_offs: ["AeroBook Pro has 16 GB RAM; LiteBook Air RAM is Not available."],
          source,
        });
      }
      if (url === "/backend-api/cart/items" && init?.method === "POST") {
        const parsed = JSON.parse(String(init.body));
        addedProductId = parsed.product_id;
        return jsonResponse({
          items: [
            {
              product_id: parsed.product_id,
              product_name: "AeroBook Pro",
              quantity: 1,
              unit_price: "79990.00",
              subtotal: "79990.00",
              currency: "INR",
              available_stock: 5,
            },
          ],
          subtotal: "79990.00",
          currency: "INR",
          merchant_id: "m-1",
        });
      }
      return jsonResponse({});
    });

    render(<ShopApp />);
    const compareButtons = await screen.findAllByRole("button", {
      name: "Compare",
    });
    expect(compareButtons).toHaveLength(5);

    // Select 4 products, then try a 5th -> blocked
    await user.click(compareButtons[0]);
    await user.click(compareButtons[1]);
    await user.click(compareButtons[2]);
    await user.click(compareButtons[3]);
    await user.click(compareButtons[4]);

    expect(
      await screen.findByText("You can compare up to 4 products at a time."),
    ).toBeInTheDocument();
    const compareBar = screen.getByRole("region", { name: "Comparison bar" });
    expect(compareBar).toHaveTextContent("Compare (4/4)");

    // First compare triggers 503 error + retry
    await user.click(within(compareBar).getByRole("button", { name: "Compare now" }));
    const panel = await screen.findByRole("region", { name: "Product comparison" });
    expect(
      await within(panel).findByText(/Temporary comparison outage/i),
    ).toBeInTheDocument();

    // Retry succeeds with Gemini label and Not available cell
    await user.click(within(panel).getByRole("button", { name: "Retry comparison" }));
    expect(
      await within(panel).findByText("AI-generated (Gemini)"),
    ).toBeInTheDocument();
    expect(within(panel).getByText("16 GB")).toBeInTheDocument();
    expect(within(panel).getByText("Not available")).toBeInTheDocument();

    // Re-run gets deterministic fallback label
    await user.click(within(compareBar).getByRole("button", { name: "Compare now" }));
    expect(
      await within(panel).findByText("Deterministic comparison"),
    ).toBeInTheDocument();

    // Add to cart from comparison table
    const addButtons = within(panel).getAllByRole("button", { name: "Add to cart" });
    await user.click(addButtons[0]);
    await waitFor(() => expect(addedProductId).toBe("p-1"));

    // Clear resets comparison bar and panel
    await user.click(within(compareBar).getByRole("button", { name: "Clear" }));
    expect(screen.queryByRole("region", { name: "Comparison bar" })).toBeNull();
  });
});
