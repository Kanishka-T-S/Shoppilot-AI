"use client";

import Script from "next/script";
import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ProductThumbnail } from "@/components/product-thumbnail";
import {
  ApiError,
  Cart,
  CustomerOrder,
  DemoPaymentMethod,
  DemoPaymentResult,
  PaymentAttempt,
  PaymentRecovery,
  PaymentVerification,
  Product,
  ProductCompareResponse,
  ShoppingChatResponse,
  addCartItem,
  cancelOrder,
  compareProducts,
  createOrder,
  getCart,
  getOrder,
  getPaymentRecovery,
  listOrders,
  listProducts,
  login,
  logout,
  reconcilePayment,
  registerCustomer,
  removeCartItem,
  shoppingChat,
  startPayment,
  submitDemoPayment,
  updateCartItem,
  verifyPayment,
} from "@/lib/shop-api";

const TOKEN_KEY = "shoppilot.customer.access-token";
const EMAIL_KEY = "shoppilot.customer.email";
const ORDER_INTENT_KEY = "shoppilot.order.intent";
const PAGE_SIZE = 12;
const PENDING_POLL_INTERVAL_MS = 5000;
const MAX_PENDING_POLLS = 6;
const FOCUS_REFRESH_COOLDOWN_MS = 3000;

interface RazorpaySuccessResponse {
  razorpay_order_id: string;
  razorpay_payment_id: string;
  razorpay_signature: string;
}

interface RazorpayFailureResponse {
  error?: {
    description?: string;
    reason?: string;
  };
}

interface RazorpayCheckout {
  open(): void;
  close(): void;
  on(
    event: "payment.failed",
    handler: (response: RazorpayFailureResponse) => void,
  ): void;
}

interface RazorpayOptions {
  key: string;
  amount: number;
  currency: string;
  name: string;
  description: string;
  order_id: string;
  prefill: { email: string };
  handler(response: RazorpaySuccessResponse): void;
  modal: { ondismiss(): void };
}

declare global {
  interface Window {
    Razorpay?: new (options: RazorpayOptions) => RazorpayCheckout;
  }
}

type AuthMode = "login" | "register";
type Feedback = { tone: "success" | "error" | "info"; message: string };

const emptyCart: Cart = {
  items: [],
  subtotal: "0",
  currency: null,
  merchant_id: null,
};

function messageFrom(error: unknown): string {
  if (error instanceof Error) return error.message;
  return "Something went wrong. Please try again.";
}

function money(value: string, currency = "INR"): string {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency,
    maximumFractionDigits: 2,
  }).format(Number(value));
}

function makeIdempotencyKey(): string {
  return crypto.randomUUID();
}

function isPaymentRetryDisabled(
  order: CustomerOrder,
  recovery: PaymentRecovery | null,
): boolean {
  if (order.payment_status === "paid" || order.status !== "pending") {
    return true;
  }
  if (order.payment_attention_required) {
    return true;
  }
  if (recovery && recovery.payment_attention_required) {
    return true;
  }
  if (
    recovery &&
    !recovery.can_retry &&
    recovery.action !== "continue_payment"
  ) {
    return true;
  }
  return false;
}

export default function ShopApp() {
  const [hydrated, setHydrated] = useState(false);
  const [authToken, setAuthToken] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [phone, setPhone] = useState("");

  const [products, setProducts] = useState<Product[]>([]);
  const [productsLoading, setProductsLoading] = useState(true);
  const [productsError, setProductsError] = useState<string | null>(null);
  const [productOffset, setProductOffset] = useState(0);
  const [hasMoreProducts, setHasMoreProducts] = useState(false);

  const [cart, setCart] = useState<Cart>(emptyCart);
  const [orders, setOrders] = useState<CustomerOrder[]>([]);
  const [activeOrder, setActiveOrder] = useState<CustomerOrder | null>(null);
  const [showAllOrders, setShowAllOrders] = useState(false);
  const [expandedOrderId, setExpandedOrderId] = useState<string | null>(null);

  const [searchText, setSearchText] = useState("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [minimumPrice, setMinimumPrice] = useState("");
  const [maximumPrice, setMaximumPrice] = useState("");

  const [assistantQuery, setAssistantQuery] = useState("");
  const [assistantResult, setAssistantResult] =
    useState<ShoppingChatResponse | null>(null);
  const [selectedCompareProducts, setSelectedCompareProducts] = useState<
    Array<{ id: string; name: string }>
  >([]);
  const [compareFocus, setCompareFocus] = useState("");
  const [compareResult, setCompareResult] =
    useState<ProductCompareResponse | null>(null);
  const [compareLoading, setCompareLoading] = useState(false);
  const [compareError, setCompareError] = useState<string | null>(null);
  const [compareOpen, setCompareOpen] = useState(false);
  const [recoveryGuidance, setRecoveryGuidance] = useState<{
    orderId: string;
    result: PaymentRecovery;
  } | null>(null);

  const [demoCheckout, setDemoCheckout] = useState<{
    order: CustomerOrder;
    idempotencyKey: string;
  } | null>(null);
  const [demoMethod, setDemoMethod] = useState<DemoPaymentMethod>("upi");
  const [demoSuccess, setDemoSuccess] = useState<DemoPaymentResult | null>(null);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [razorpayReady, setRazorpayReady] = useState(false);
  const [razorpayLoadError, setRazorpayLoadError] = useState(false);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const paymentLocked = useRef(false);
  const authTokenRef = useRef<string | null>(null);
  const activeOrderIdRef = useRef<string | null>(null);
  const recoveryOrderIdRef = useRef<string | null>(null);
  const pendingPollCountRef = useRef(0);
  const lastFocusRefreshRef = useRef(0);

  useEffect(() => {
    authTokenRef.current = authToken;
    activeOrderIdRef.current = activeOrder?.id ?? null;
    recoveryOrderIdRef.current = recoveryGuidance?.orderId ?? null;
  }, [authToken, activeOrder, recoveryGuidance]);

  const clearAuthentication = useCallback(() => {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(EMAIL_KEY);
    sessionStorage.removeItem(ORDER_INTENT_KEY);
    authTokenRef.current = null;
    paymentLocked.current = false;
    pendingPollCountRef.current = 0;
    setAuthToken(null);
    setEmail("");
    setName("");
    setPassword("");
    setPhone("");
    setCart(emptyCart);
    setOrders([]);
    setActiveOrder(null);
    setShowAllOrders(false);
    setExpandedOrderId(null);
    setAssistantQuery("");
    setAssistantResult(null);
    setRecoveryGuidance(null);
    setDemoCheckout(null);
    setDemoSuccess(null);
  }, []);

  const handleAuthenticatedError = useCallback(
    (error: unknown): boolean => {
      if (error instanceof ApiError && error.status === 401) {
        clearAuthentication();
        setBusyAction(null);
        setFeedback({
          tone: "error",
          message:
            "Your session has expired or was signed out. Please sign in again.",
        });
        return true;
      }
      return false;
    },
    [clearAuthentication],
  );

  const fetchProductsPage = useCallback(
    async (
      filters: {
        query?: string;
        category?: string;
        minPrice?: string;
        maxPrice?: string;
        offset?: number;
      } = {},
    ) => {
      const offset = filters.offset ?? 0;
      setProductsLoading(true);
      setProductsError(null);
      try {
        const result = await listProducts({
          query: filters.query,
          category: filters.category,
          minPrice: filters.minPrice,
          maxPrice: filters.maxPrice,
          limit: PAGE_SIZE + 1,
          offset,
        });
        const hasMore = result.length > PAGE_SIZE;
        const pageItems = hasMore ? result.slice(0, PAGE_SIZE) : result;
        setProducts(pageItems);
        setHasMoreProducts(hasMore);
        setProductOffset(offset);
        return pageItems;
      } catch (error) {
        const msg = messageFrom(error);
        setProductsError(msg);
        throw error;
      } finally {
        setProductsLoading(false);
      }
    },
    [],
  );

  const syncAssistantStockFromCatalogue = useCallback(
    (catalogueItems: Product[]) => {
      if (!catalogueItems.length) return;
      const stockById = new Map(
        catalogueItems.map((item) => [item.id, item.stock_quantity]),
      );
      setAssistantResult((current) => {
        if (!current) return current;
        return {
          ...current,
          recommendations: current.recommendations.map((rec) => {
            const updatedStock = stockById.get(rec.product_id);
            return updatedStock === undefined
              ? rec
              : { ...rec, stock_quantity: updatedStock };
          }),
        };
      });
    },
    [],
  );

  const loadCustomerData = useCallback(async (token: string) => {
    const [nextCart, nextOrders] = await Promise.all([
      getCart(token),
      listOrders(token),
    ]);
    if (authTokenRef.current && authTokenRef.current !== token) return;
    setCart(nextCart);
    setOrders(nextOrders);

    const savedIntent = sessionStorage.getItem(ORDER_INTENT_KEY);
    let resumedOrder: CustomerOrder | undefined;
    if (savedIntent) {
      try {
        const intent = JSON.parse(savedIntent) as { key?: string };
        resumedOrder = nextOrders.find(
          (order) => order.idempotency_key === intent.key,
        );
        if (resumedOrder) sessionStorage.removeItem(ORDER_INTENT_KEY);
      } catch {
        sessionStorage.removeItem(ORDER_INTENT_KEY);
      }
    }
    const attentionOrder = nextOrders.find(
      (order) => order.payment_attention_required,
    );
    const resumableOrder =
      resumedOrder ??
      attentionOrder ??
      nextOrders.find(
        (order) =>
          order.status === "pending" && order.payment_status !== "paid",
      );
    setActiveOrder(resumableOrder ?? null);
  }, []);

  const syncOrderAndHistory = useCallback(
    async (token: string, orderId?: string) => {
      const targetOrderId = orderId ?? activeOrderIdRef.current;
      const [nextOrders, refreshedOrder] = await Promise.all([
        listOrders(token),
        targetOrderId ? getOrder(token, targetOrderId) : Promise.resolve(null),
      ]);
      if (authTokenRef.current !== token) return null;
      setOrders(nextOrders);

      const resolvedOrder =
        refreshedOrder ??
        (targetOrderId
          ? nextOrders.find((order) => order.id === targetOrderId) ?? null
          : null);
      if (resolvedOrder) {
        setActiveOrder(resolvedOrder);
      }
      if (targetOrderId && recoveryOrderIdRef.current === targetOrderId) {
        try {
          const recovery = await getPaymentRecovery(token, targetOrderId);
          if (authTokenRef.current === token) {
            setRecoveryGuidance({ orderId: targetOrderId, result: recovery });
          }
        } catch (recoveryError) {
          if (handleAuthenticatedError(recoveryError)) return null;
        }
      }
      return resolvedOrder;
    },
    [handleAuthenticatedError],
  );

  useEffect(() => {
    let cancelled = false;
    void listProducts({ limit: PAGE_SIZE + 1, offset: 0 })
      .then((result) => {
        if (cancelled) return;
        const hasMore = result.length > PAGE_SIZE;
        setProducts(hasMore ? result.slice(0, PAGE_SIZE) : result);
        setHasMoreProducts(hasMore);
        setProductOffset(0);
      })
      .catch((error: unknown) => {
        if (!cancelled) {
          setProductsError(messageFrom(error));
        }
      })
      .finally(() => {
        if (!cancelled) setProductsLoading(false);
      });

    void (async () => {
      const savedToken = sessionStorage.getItem(TOKEN_KEY);
      const savedEmail = sessionStorage.getItem(EMAIL_KEY) ?? "";

      if (savedToken) {
        try {
          authTokenRef.current = savedToken;
          await loadCustomerData(savedToken);
          if (cancelled) return;
          setAuthToken(savedToken);
          setEmail(savedEmail);
        } catch (error) {
          if (cancelled) return;
          authTokenRef.current = null;
          if (error instanceof ApiError && error.status === 401) {
            sessionStorage.removeItem(TOKEN_KEY);
            sessionStorage.removeItem(EMAIL_KEY);
            sessionStorage.removeItem(ORDER_INTENT_KEY);
            setFeedback({
              tone: "error",
              message:
                "Your session has expired or was signed out. Please sign in again.",
            });
          } else {
            setFeedback({ tone: "error", message: messageFrom(error) });
          }
        }
      }
      if (!cancelled) setHydrated(true);
    })();

    return () => {
      cancelled = true;
    };
  }, [loadCustomerData]);

  // Bounded polling & focus refresh while an active order is pending payment confirmation.
  const activeOrderId = activeOrder?.id ?? null;
  const activePaymentStatus = activeOrder?.payment_status ?? null;

  useEffect(() => {
    pendingPollCountRef.current = 0;
    if (!authToken || !activeOrderId || activePaymentStatus !== "pending") {
      return;
    }

    let cancelled = false;
    const token = authToken;
    const orderId = activeOrderId;

    const refreshPending = async () => {
      if (cancelled || paymentLocked.current || authTokenRef.current !== token) {
        return;
      }
      try {
        const updated = await syncOrderAndHistory(token, orderId);
        if (cancelled || !updated) return;
        if (updated.payment_status === "paid") {
          setFeedback({
            tone: updated.payment_attention_required ? "error" : "success",
            message: updated.payment_attention_required
              ? `Payment received for order ${updated.order_number}, but manual review is required. Do not retry payment.`
              : `Payment confirmed for order ${updated.order_number}.`,
          });
        } else if (updated.payment_status === "failed") {
          setFeedback({
            tone: "error",
            message: `Payment failed for order ${updated.order_number}. You can review recovery guidance or retry payment.`,
          });
        }
      } catch (error) {
        if (!cancelled) {
          handleAuthenticatedError(error);
        }
      }
    };

    const intervalId = window.setInterval(() => {
      if (pendingPollCountRef.current >= MAX_PENDING_POLLS) {
        window.clearInterval(intervalId);
        return;
      }
      pendingPollCountRef.current += 1;
      void refreshPending();
    }, PENDING_POLL_INTERVAL_MS);

    const handleFocus = () => {
      const now = Date.now();
      if (now - lastFocusRefreshRef.current < FOCUS_REFRESH_COOLDOWN_MS) {
        return;
      }
      lastFocusRefreshRef.current = now;
      void refreshPending();
    };

    window.addEventListener("focus", handleFocus);
    return () => {
      cancelled = true;
      window.clearInterval(intervalId);
      window.removeEventListener("focus", handleFocus);
    };
  }, [
    authToken,
    activeOrderId,
    activePaymentStatus,
    handleAuthenticatedError,
    syncOrderAndHistory,
  ]);

  async function handleAuthentication(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusyAction("auth");
    setFeedback(null);
    try {
      const normalizedEmail = email.trim();
      const session =
        authMode === "login"
          ? await login(normalizedEmail, password)
          : await registerCustomer({
              name: name.trim(),
              email: normalizedEmail,
              password,
              phone: phone.trim() || undefined,
            });
      sessionStorage.setItem(TOKEN_KEY, session.access_token);
      sessionStorage.setItem(EMAIL_KEY, normalizedEmail);
      authTokenRef.current = session.access_token;
      setAuthToken(session.access_token);
      setEmail(normalizedEmail);
      setPassword("");
      setName("");
      setPhone("");
      await loadCustomerData(session.access_token);
      setFeedback({ tone: "success", message: "You’re signed in." });
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleLogout() {
    if (authToken) {
      try {
        await logout(authToken);
      } catch (error) {
        if (!(error instanceof ApiError && error.status === 401)) {
          setFeedback({
            tone: "error",
            message: `Sign-out could not be confirmed: ${messageFrom(error)}`,
          });
          return;
        }
      }
    }
    clearAuthentication();
    setFeedback({ tone: "info", message: "You’re signed out." });
  }

  async function searchProducts(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const minPrice = minimumPrice.trim();
    const maxPrice = maximumPrice.trim();
    if (
      minPrice &&
      maxPrice &&
      Number.isFinite(Number(minPrice)) &&
      Number.isFinite(Number(maxPrice)) &&
      Number(minPrice) > Number(maxPrice)
    ) {
      setFeedback({
        tone: "error",
        message: "Minimum price cannot be greater than maximum price.",
      });
      return;
    }

    setBusyAction("search");
    setFeedback(null);
    try {
      await fetchProductsPage({
        query: searchText,
        category: categoryFilter,
        minPrice,
        maxPrice,
        offset: 0,
      });
    } catch (error) {
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  async function clearFilters() {
    setSearchText("");
    setCategoryFilter("");
    setMinimumPrice("");
    setMaximumPrice("");
    setBusyAction("search");
    setFeedback(null);
    try {
      await fetchProductsPage({ offset: 0 });
    } catch (error) {
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  async function changeProductPage(nextOffset: number) {
    setBusyAction("search");
    setFeedback(null);
    try {
      await fetchProductsPage({
        query: searchText,
        category: categoryFilter,
        minPrice: minimumPrice.trim(),
        maxPrice: maximumPrice.trim(),
        offset: Math.max(0, nextOffset),
      });
    } catch (error) {
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  async function askShoppingAssistant(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const query = assistantQuery.trim();
    if (query.length < 3) {
      setFeedback({
        tone: "error",
        message: "Enter at least 3 characters for the shopping assistant.",
      });
      return;
    }

    setBusyAction("assistant");
    setFeedback(null);
    try {
      setAssistantResult(await shoppingChat(query));
    } catch (error) {
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  async function addProduct(productId: string) {
    if (!authToken) return;
    setBusyAction(`add-${productId}`);
    setFeedback(null);
    try {
      setCart(await addCartItem(authToken, productId));
      setFeedback({ tone: "success", message: "Added to your cart." });
    } catch (error) {
      if (handleAuthenticatedError(error)) return;
      setFeedback({ tone: "error", message: messageFrom(error) });
      try {
        setCart(await getCart(authToken));
      } catch (cartError) {
        handleAuthenticatedError(cartError);
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function changeQuantity(productId: string, quantity: number) {
    if (!authToken) return;
    setBusyAction(`cart-${productId}`);
    setFeedback(null);
    try {
      setCart(await updateCartItem(authToken, productId, quantity));
    } catch (error) {
      if (handleAuthenticatedError(error)) return;
      setFeedback({ tone: "error", message: messageFrom(error) });
      try {
        setCart(await getCart(authToken));
      } catch (cartError) {
        handleAuthenticatedError(cartError);
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function deleteCartItem(productId: string) {
    if (!authToken) return;
    setBusyAction(`cart-${productId}`);
    setFeedback(null);
    try {
      await removeCartItem(authToken, productId);
      setCart(await getCart(authToken));
    } catch (error) {
      if (handleAuthenticatedError(error)) return;
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  async function verifyCheckoutResponse(
    order: CustomerOrder,
    attempt: PaymentAttempt,
    checkoutResponse: RazorpaySuccessResponse,
  ) {
    const token = authTokenRef.current;
    if (!token) {
      paymentLocked.current = false;
      setBusyAction(null);
      return;
    }
    setFeedback({
      tone: "info",
      message: "Payment submitted. Waiting for ShopPilot verification…",
    });
    try {
      const verification: PaymentVerification = await verifyPayment(token, {
        attempt_id: attempt.id,
        razorpay_order_id: checkoutResponse.razorpay_order_id,
        razorpay_payment_id: checkoutResponse.razorpay_payment_id,
        razorpay_signature: checkoutResponse.razorpay_signature,
      });

      const verifiedPaid =
        verification.payment_status === "paid" &&
        verification.attempt_status === "paid";

      let synced = false;
      try {
        await syncOrderAndHistory(token, order.id);
        synced = true;
      } catch (syncError) {
        if (handleAuthenticatedError(syncError)) return;
      }

      if (!synced) {
        setActiveOrder({
          ...order,
          payment_status: verification.payment_status,
          payment_attention_required: verification.attention_required,
        });
      }

      if (verification.attention_required) {
        try {
          const recovery = await getPaymentRecovery(token, order.id);
          if (authTokenRef.current === token) {
            setRecoveryGuidance({ orderId: order.id, result: recovery });
          }
        } catch (recoveryError) {
          if (handleAuthenticatedError(recoveryError)) return;
        }
        setFeedback({
          tone: "error",
          message: verifiedPaid
            ? `Payment verified for order ${order.order_number}, but manual review is required. Do not retry payment.`
            : `Order ${order.order_number} requires manual payment review. Do not retry payment.`,
        });
      } else if (verifiedPaid) {
        setFeedback({
          tone: "success",
          message: synced
            ? `Payment verified for order ${order.order_number}.`
            : `Payment verified for order ${order.order_number}. The order list could not be refreshed.`,
        });
      } else if (
        verification.payment_status === "failed" ||
        verification.attempt_status === "failed"
      ) {
        setFeedback({
          tone: "error",
          message: `Payment failed for order ${order.order_number}. You can review recovery options or retry payment on this order.`,
        });
      } else {
        setFeedback({
          tone: "info",
          message:
            "ShopPilot has not confirmed this payment as paid. Do not retry until you check the order status.",
        });
      }
    } catch (error) {
      if (handleAuthenticatedError(error)) return;
      setFeedback({
        tone: "error",
        message: `Payment could not be verified by ShopPilot. The order is not confirmed as paid. ${messageFrom(error)}`,
      });
      try {
        await syncOrderAndHistory(token, order.id);
      } catch (syncError) {
        handleAuthenticatedError(syncError);
      }
    } finally {
      paymentLocked.current = false;
      setBusyAction(null);
    }
  }

  async function beginPayment(order: CustomerOrder) {
    const token = authTokenRef.current;
    if (!token || paymentLocked.current) return;
    if (order.payment_attention_required) {
      setFeedback({
        tone: "error",
        message:
          "This order requires manual payment review. Do not retry payment.",
      });
      return;
    }
    if (!razorpayReady || !window.Razorpay) {
      setFeedback({
        tone: "error",
        message: razorpayLoadError
          ? `Order ${order.order_number} is saved, but Razorpay Checkout could not be loaded. Retry checkout once it is available.`
          : `Razorpay Checkout is still loading. Your order ${order.order_number} is saved; please try Continue to payment shortly.`,
      });
      return;
    }

    paymentLocked.current = true;
    setBusyAction("payment");
    setFeedback(null);
    let checkoutOpened = false;
    try {
      if (order.payment_status === "paid") {
        const currentOrder = await syncOrderAndHistory(token, order.id);
        const resolved = currentOrder ?? order;
        setFeedback({
          tone: resolved.payment_attention_required
            ? "error"
            : resolved.payment_status === "paid"
              ? "success"
              : "info",
          message: resolved.payment_attention_required
            ? `Order ${resolved.order_number} requires manual payment review. Do not retry payment.`
            : resolved.payment_status === "paid"
              ? `Payment verified for order ${resolved.order_number}.`
              : "ShopPilot has not confirmed this order as paid.",
        });
        return;
      }

      const attempt = await startPayment(
        token,
        order.id,
        makeIdempotencyKey(),
      );
      if (attempt.status === "paid") {
        const currentOrder = await syncOrderAndHistory(token, order.id);
        const resolved = currentOrder ?? order;
        setFeedback({
          tone: resolved.payment_attention_required
            ? "error"
            : resolved.payment_status === "paid"
              ? "success"
              : "info",
          message: resolved.payment_attention_required
            ? `Payment recorded for order ${resolved.order_number}, but manual review is required.`
            : resolved.payment_status === "paid"
              ? `Payment verified for order ${resolved.order_number}.`
              : "ShopPilot has not confirmed this order as paid.",
        });
        return;
      }
      if (
        attempt.status !== "pending" ||
        !attempt.razorpay_order_id
      ) {
        await syncOrderAndHistory(token, order.id);
        setFeedback({
          tone: "info",
          message:
            "This payment attempt is still being reconciled. No new Razorpay order was created. Check its status before trying again.",
        });
        return;
      }

      let verificationStarted = false;
      let paymentFailed = false;
      const checkout = new window.Razorpay({
        key: attempt.key_id,
        amount: attempt.amount_paise,
        currency: attempt.currency,
        name: "ShopPilot AI",
        description: `Order ${order.order_number}`,
        order_id: attempt.razorpay_order_id,
        prefill: { email },
        handler: (response) => {
          if (verificationStarted || paymentFailed) return;
          verificationStarted = true;
          void verifyCheckoutResponse(order, attempt, response);
        },
        modal: {
          ondismiss: () => {
            if (paymentFailed) return;
            paymentLocked.current = false;
            setBusyAction(null);
            setFeedback({
              tone: "info",
              message:
                "Checkout was closed. Your order remains awaiting payment; you can safely continue with the same order.",
            });
            const activeToken = authTokenRef.current;
            if (activeToken) {
              void syncOrderAndHistory(activeToken, order.id).catch(
                (syncError) => {
                  handleAuthenticatedError(syncError);
                },
              );
            }
          },
        },
      });
      checkout.on("payment.failed", (response) => {
        if (paymentFailed) return;
        paymentFailed = true;
        checkout.close();
        paymentLocked.current = false;
        setBusyAction(null);
        setFeedback({
          tone: "error",
          message:
            response.error?.description ||
            "Razorpay reported a payment failure. Your order has not been marked paid.",
        });
        const activeToken = authTokenRef.current;
        if (activeToken) {
          void (async () => {
            try {
              await reconcilePayment(activeToken, order.id);
            } catch (reconcileError) {
              if (handleAuthenticatedError(reconcileError)) return;
            }
            try {
              await syncOrderAndHistory(activeToken, order.id);
            } catch (syncError) {
              handleAuthenticatedError(syncError);
            }
          })();
        }
      });
      checkout.open();
      checkoutOpened = true;
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
        try {
          await syncOrderAndHistory(token, order.id);
        } catch (syncError) {
          handleAuthenticatedError(syncError);
        }
      }
    } finally {
      if (!checkoutOpened) {
        paymentLocked.current = false;
        setBusyAction(null);
      }
    }
  }

  async function createOrderAndPay() {
    if (!authToken || cart.items.length === 0 || paymentLocked.current) return;
    if (
      cart.items.some(
        (item) =>
          item.available_stock <= 0 || item.quantity > item.available_stock,
      )
    ) {
      setFeedback({
        tone: "error",
        message:
          "Some cart items exceed available stock. Adjust or remove them before creating an order.",
      });
      return;
    }

    setBusyAction("order");
    setFeedback(null);
    const fingerprint = cart.items
      .map((item) => `${item.product_id}:${item.quantity}`)
      .sort()
      .join("|");
    let intent: { fingerprint: string; key: string } | null = null;
    try {
      const stored = sessionStorage.getItem(ORDER_INTENT_KEY);
      if (stored) {
        try {
          intent = JSON.parse(stored) as {
            fingerprint: string;
            key: string;
          };
        } catch {
          sessionStorage.removeItem(ORDER_INTENT_KEY);
        }
      }
      if (!intent || intent.fingerprint !== fingerprint) {
        intent = { fingerprint, key: makeIdempotencyKey() };
        sessionStorage.setItem(ORDER_INTENT_KEY, JSON.stringify(intent));
      }

      const order = await createOrder(authToken, intent.key);
      sessionStorage.removeItem(ORDER_INTENT_KEY);
      setActiveOrder(order);
      setOrders((current) => [
        order,
        ...current.filter((existing) => existing.id !== order.id),
      ]);
      setCart(emptyCart);
      setRecoveryGuidance(null);
      setBusyAction(null);

      try {
        const refreshedProducts = await fetchProductsPage({
          query: searchText,
          category: categoryFilter,
          minPrice: minimumPrice.trim(),
          maxPrice: maximumPrice.trim(),
          offset: productOffset,
        });
        syncAssistantStockFromCatalogue(refreshedProducts);
      } catch {
        // Order succeeded; catalogue refresh failure should not block checkout.
      }

      openDemoCheckout(order);
    } catch (error) {
      setBusyAction(null);
      if (handleAuthenticatedError(error)) return;
      if (error instanceof ApiError && error.status === 409) {
        sessionStorage.removeItem(ORDER_INTENT_KEY);
        try {
          const [refreshedCart, refreshedProducts] = await Promise.all([
            getCart(authToken),
            fetchProductsPage({
              query: searchText,
              category: categoryFilter,
              minPrice: minimumPrice.trim(),
              maxPrice: maximumPrice.trim(),
              offset: productOffset,
            }),
          ]);
          setCart(refreshedCart);
          syncAssistantStockFromCatalogue(refreshedProducts);
        } catch (refreshError) {
          handleAuthenticatedError(refreshError);
        }
      }
      setFeedback({ tone: "error", message: messageFrom(error) });
    }
  }

  function openDemoCheckout(order: CustomerOrder) {
    if (order.payment_attention_required) {
      setFeedback({
        tone: "error",
        message:
          "This order requires manual payment review. Do not retry payment.",
      });
      return;
    }
    if (order.payment_status === "paid" || order.status !== "pending") {
      setFeedback({
        tone: "info",
        message: "Only pending unpaid orders can use Demo Checkout.",
      });
      return;
    }
    setDemoSuccess(null);
    setDemoMethod("upi");
    setDemoCheckout({ order, idempotencyKey: makeIdempotencyKey() });
  }

  async function handleDemoPayNow() {
    const token = authTokenRef.current;
    if (!token || !demoCheckout || busyAction !== null) return;
    const { order, idempotencyKey } = demoCheckout;
    setBusyAction("demo-payment");
    setFeedback(null);
    try {
      const result = await submitDemoPayment(
        token,
        order.id,
        demoMethod,
        idempotencyKey,
      );
      setDemoCheckout(null);
      setDemoSuccess(result);
      await syncOrderAndHistory(token, order.id);
      setFeedback({
        tone: "success",
        message: `DEMO payment completed for order ${result.order_number} (${result.transaction_reference}).`,
      });
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
        try {
          await syncOrderAndHistory(token, order.id);
        } catch (syncError) {
          handleAuthenticatedError(syncError);
        }
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function checkPaymentStatus(order: CustomerOrder) {
    if (!authToken) return;
    setBusyAction("reconcile");
    setFeedback(null);
    try {
      const result = await reconcilePayment(authToken, order.id);
      const currentOrder = await syncOrderAndHistory(authToken, order.id);
      const resolved = currentOrder ?? order;

      try {
        const recovery = await getPaymentRecovery(authToken, order.id);
        if (authTokenRef.current === authToken) {
          setRecoveryGuidance({ orderId: order.id, result: recovery });
        }
      } catch (recoveryError) {
        if (handleAuthenticatedError(recoveryError)) return;
      }

      if (resolved.payment_attention_required) {
        setFeedback({
          tone: "error",
          message: `Order ${resolved.order_number} requires manual payment review (${result.outcome}). Do not retry payment.`,
        });
      } else if (resolved.payment_status === "paid") {
        setFeedback({
          tone: "success",
          message: `Payment verified for order ${resolved.order_number}.`,
        });
      } else if (resolved.payment_status === "failed") {
        setFeedback({
          tone: "error",
          message: `Payment status checked (${result.outcome}): payment failed for order ${resolved.order_number}.`,
        });
      } else if (result.outcome === "already_linked") {
        setFeedback({
          tone: "info",
          message:
            "This order is linked to a Razorpay payment order and is still awaiting confirmation. Refresh after completing checkout or receiving a webhook.",
        });
      } else {
        setFeedback({
          tone: "info",
          message: `Payment status checked (${result.outcome}). The order is not confirmed as paid.`,
        });
      }
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function loadPaymentRecovery(order: CustomerOrder) {
    if (!authToken) return;
    setBusyAction("recovery");
    setFeedback(null);
    try {
      const result = await getPaymentRecovery(authToken, order.id);
      setRecoveryGuidance({ orderId: order.id, result });
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleRefreshOrders() {
    if (!authToken) return;
    setBusyAction("orders-refresh");
    setFeedback(null);
    try {
      await syncOrderAndHistory(authToken);
      setFeedback({ tone: "info", message: "Orders refreshed." });
    } catch (error) {
      if (!handleAuthenticatedError(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleCancelOrder(order: CustomerOrder) {
    if (!authToken) return;
    setBusyAction(`cancel-${order.id}`);
    setFeedback(null);
    try {
      const cancelled = await cancelOrder(authToken, order.id);
      setOrders((current) =>
        current.map((item) => (item.id === cancelled.id ? cancelled : item)),
      );
      if (activeOrder?.id === cancelled.id) {
        setActiveOrder(
          cancelled.payment_attention_required ? cancelled : null,
        );
      }
      if (recoveryGuidance?.orderId === cancelled.id) {
        const recovery = await getPaymentRecovery(authToken, cancelled.id);
        setRecoveryGuidance({ orderId: cancelled.id, result: recovery });
      }
      try {
        const refreshedProducts = await fetchProductsPage({
          query: searchText,
          category: categoryFilter,
          minPrice: minimumPrice.trim(),
          maxPrice: maximumPrice.trim(),
          offset: productOffset,
        });
        syncAssistantStockFromCatalogue(refreshedProducts);
      } catch {
        // Order cancellation succeeded; ignore secondary catalogue refresh error.
      }
      setFeedback({
        tone: "info",
        message: `Order ${cancelled.order_number} was cancelled and stock has been restored.`,
      });
    } catch (error) {
      if (handleAuthenticatedError(error)) return;
      try {
        await syncOrderAndHistory(authToken, order.id);
      } catch (syncError) {
        if (handleAuthenticatedError(syncError)) return;
      }
      setFeedback({ tone: "error", message: messageFrom(error) });
    } finally {
      setBusyAction(null);
    }
  }

  function toggleCompareProduct(productId: string, productName: string) {
    setCompareError(null);
    const exists = selectedCompareProducts.some((item) => item.id === productId);
    if (exists) {
      const next = selectedCompareProducts.filter(
        (item) => item.id !== productId,
      );
      setSelectedCompareProducts(next);
      if (next.length < 2) {
        setCompareOpen(false);
        setCompareResult(null);
      }
      return;
    }
    if (selectedCompareProducts.length >= 4) {
      setFeedback({
        tone: "info",
        message: "You can compare up to 4 products at a time.",
      });
      return;
    }
    setSelectedCompareProducts([
      ...selectedCompareProducts,
      { id: productId, name: productName },
    ]);
  }

  function clearComparison() {
    setSelectedCompareProducts([]);
    setCompareResult(null);
    setCompareError(null);
    setCompareOpen(false);
    setCompareFocus("");
  }

  async function handleRunComparison() {
    if (selectedCompareProducts.length < 2) {
      setCompareError("Select at least 2 products to compare.");
      return;
    }
    setCompareOpen(true);
    setCompareLoading(true);
    setCompareError(null);
    try {
      const result = await compareProducts(
        selectedCompareProducts.map((item) => item.id),
        compareFocus,
      );
      setCompareResult(result);
    } catch (error) {
      setCompareError(messageFrom(error));
    } finally {
      setCompareLoading(false);
    }
  }

  const hasActiveFilters = Boolean(
    searchText.trim() ||
      categoryFilter.trim() ||
      minimumPrice.trim() ||
      maximumPrice.trim(),
  );
  const hasCartStockIssue = cart.items.some(
    (item) => item.available_stock <= 0 || item.quantity > item.available_stock,
  );
  const activeRecovery =
    activeOrder && recoveryGuidance?.orderId === activeOrder.id
      ? recoveryGuidance.result
      : null;
  const visibleOrders = showAllOrders ? orders : orders.slice(0, 5);

  if (!hydrated) {
    return (
      <main className="grid min-h-screen place-items-center bg-[#f7f8fa] text-slate-700">
        <p>Loading ShopPilot AI…</p>
      </main>
    );
  }

  return (
    <>
      <Script
        src="https://checkout.razorpay.com/v1/checkout.js"
        strategy="afterInteractive"
        onReady={() => {
          setRazorpayReady(true);
          setRazorpayLoadError(false);
        }}
        onError={() => {
          setRazorpayReady(false);
          setRazorpayLoadError(true);
          setFeedback({
            tone: "error",
            message:
              "Razorpay Checkout could not be loaded. You can still manage your cart and create orders, then retry payment later.",
          });
        }}
      />
      <main className="min-h-screen bg-[#f7f8fa] text-slate-900">
        <header className="border-b border-slate-200 bg-white">
          <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-5 py-4 sm:px-8 sm:py-5">
            <Link
              href="/"
              className="text-xl font-black tracking-tight text-indigo-700"
            >
              ShopPilot<span className="text-slate-900"> AI</span>
            </Link>
            <div className="flex items-center gap-4">
              <Link
                href="/merchant"
                className="rounded-full border border-indigo-200 bg-indigo-50 px-3.5 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
              >
                Merchant portal
              </Link>
              {authToken ? (
                <div className="flex items-center gap-3 text-sm">
                  <span className="hidden text-slate-500 sm:inline">{email}</span>
                  <button
                    type="button"
                    onClick={() => void handleLogout()}
                    className="rounded-full border border-slate-300 px-4 py-2 font-semibold hover:bg-slate-50"
                  >
                    Sign out
                  </button>
                </div>
              ) : (
                <span className="hidden text-sm font-medium text-slate-500 sm:inline">
                  Secure Test Mode checkout
                </span>
              )}
            </div>
          </div>
        </header>

        <div className="mx-auto max-w-7xl px-5 py-8 sm:px-8 sm:py-12">
          <section className="mb-8 rounded-3xl bg-gradient-to-r from-indigo-700 to-violet-600 px-6 py-8 text-white shadow-sm sm:px-10 sm:py-10">
            <p className="mb-2 text-sm font-bold uppercase tracking-[0.18em] text-indigo-100">
              Discover · Decide · Checkout
            </p>
            <h1 className="max-w-2xl text-3xl font-black tracking-tight sm:text-4xl">
              Find what you need. Pay with confidence.
            </h1>
            <p className="mt-3 max-w-2xl text-indigo-100">
              Your order is charged only through Razorpay Checkout and is shown
              as paid only after ShopPilot verifies it.
            </p>
          </section>

          {feedback && (
            <div
              role="status"
              className={`mb-6 rounded-xl border px-4 py-3 text-sm ${
                feedback.tone === "success"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                  : feedback.tone === "error"
                    ? "border-rose-200 bg-rose-50 text-rose-800"
                    : "border-indigo-200 bg-indigo-50 text-indigo-800"
              }`}
            >
              {feedback.message}
            </div>
          )}

          {demoSuccess && (
            <section
              aria-label="Demo payment confirmation"
              className="mb-6 rounded-2xl border border-emerald-200 bg-white p-6 shadow-sm"
            >
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <span className="inline-flex items-center rounded-full bg-amber-100 px-3 py-1 text-xs font-bold uppercase tracking-wider text-amber-900">
                    DEMO · Simulated Payment
                  </span>
                  <h2 className="mt-2 text-2xl font-bold text-emerald-800">
                    Payment Successful
                  </h2>
                  <p className="mt-1 text-sm text-slate-600">
                    Simulated DEMO transaction — not processed by Razorpay.
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => setDemoSuccess(null)}
                  className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                >
                  Dismiss
                </button>
              </div>
              <dl className="mt-4 grid gap-3 rounded-xl bg-slate-50 p-4 text-sm sm:grid-cols-2 lg:grid-cols-4">
                <div>
                  <dt className="text-xs font-semibold uppercase text-slate-500">
                    Order
                  </dt>
                  <dd className="mt-0.5 font-semibold text-slate-900">
                    {demoSuccess.order_number}
                  </dd>
                  <dd className="text-xs text-slate-500">
                    ID: {demoSuccess.order_id}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-semibold uppercase text-slate-500">
                    Demo Transaction Ref
                  </dt>
                  <dd className="mt-0.5 font-mono font-semibold text-slate-900">
                    {demoSuccess.transaction_reference}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-semibold uppercase text-slate-500">
                    Demo Method
                  </dt>
                  <dd className="mt-0.5 font-semibold uppercase text-slate-900">
                    {demoSuccess.payment_method.replace("_", " ")}
                  </dd>
                </div>
                <div>
                  <dt className="text-xs font-semibold uppercase text-slate-500">
                    Amount
                  </dt>
                  <dd className="mt-0.5 font-bold text-emerald-700">
                    {money(
                      (demoSuccess.amount_paise / 100).toFixed(2),
                      demoSuccess.currency,
                    )}
                  </dd>
                </div>
              </dl>
            </section>
          )}

          {!authToken ? (
            <section className="mx-auto grid max-w-4xl overflow-hidden rounded-3xl bg-white shadow-sm md:grid-cols-2">
              <div className="bg-slate-900 p-8 text-white sm:p-10">
                <p className="text-sm font-bold uppercase tracking-widest text-indigo-300">
                  Your shopping space
                </p>
                <h2 className="mt-4 text-3xl font-bold">
                  Sign in to shop and check out securely.
                </h2>
                <p className="mt-4 leading-7 text-slate-300">
                  Your cart and orders are tied to your customer account. We
                  keep the session for this browser tab only.
                </p>
                <div className="mt-8 rounded-xl border border-slate-700 p-4 text-sm text-slate-300">
                  Razorpay payment details are verified by the ShopPilot
                  backend—not by the browser.
                </div>
              </div>
              <form
                onSubmit={handleAuthentication}
                className="space-y-4 p-8 sm:p-10"
              >
                <div>
                  <h2 className="text-2xl font-bold">
                    {authMode === "login" ? "Welcome back" : "Create account"}
                  </h2>
                  <p className="mt-1 text-sm text-slate-500">
                    {authMode === "login"
                      ? "Use your ShopPilot customer account."
                      : "Create a customer account to continue."}
                  </p>
                </div>
                {authMode === "register" && (
                  <>
                    <label className="block text-sm font-semibold">
                      Name
                      <input
                        required
                        maxLength={200}
                        value={name}
                        onChange={(event) => setName(event.target.value)}
                        className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2.5 font-normal outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                      />
                    </label>
                    <label className="block text-sm font-semibold">
                      Phone{" "}
                      <span className="font-normal text-slate-400">
                        (optional)
                      </span>
                      <input
                        type="tel"
                        maxLength={32}
                        value={phone}
                        onChange={(event) => setPhone(event.target.value)}
                        className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2.5 font-normal outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                      />
                    </label>
                  </>
                )}
                <label className="block text-sm font-semibold">
                  Email
                  <input
                    type="email"
                    required
                    maxLength={320}
                    autoComplete="email"
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                    className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2.5 font-normal outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                  />
                </label>
                <label className="block text-sm font-semibold">
                  Password
                  <input
                    type="password"
                    required
                    minLength={authMode === "register" ? 12 : 1}
                    maxLength={256}
                    autoComplete={
                      authMode === "login" ? "current-password" : "new-password"
                    }
                    value={password}
                    onChange={(event) => setPassword(event.target.value)}
                    className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2.5 font-normal outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                  />
                  {authMode === "register" && (
                    <span className="mt-1 block text-xs font-normal text-slate-500">
                      Use at least 12 characters.
                    </span>
                  )}
                </label>
                <button
                  type="submit"
                  disabled={busyAction === "auth"}
                  className="w-full rounded-xl bg-indigo-700 px-4 py-3 font-bold text-white hover:bg-indigo-800 disabled:cursor-wait disabled:opacity-60"
                >
                  {busyAction === "auth"
                    ? "Please wait…"
                    : authMode === "login"
                      ? "Sign in"
                      : "Create account"}
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setAuthMode(authMode === "login" ? "register" : "login");
                    setFeedback(null);
                  }}
                  className="w-full py-2 text-sm font-semibold text-indigo-700 hover:text-indigo-900"
                >
                  {authMode === "login"
                    ? "New to ShopPilot? Create an account"
                    : "Already have an account? Sign in"}
                </button>
              </form>
            </section>
          ) : (
            <>
              <form
                onSubmit={searchProducts}
                className="mb-6 grid gap-3 rounded-2xl bg-white p-4 shadow-sm sm:grid-cols-2 xl:grid-cols-6"
              >
                <input
                  aria-label="Search products"
                  id="product-search"
                  maxLength={200}
                  value={searchText}
                  onChange={(event) => setSearchText(event.target.value)}
                  placeholder="Name or keyword"
                  className="min-w-0 rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                />
                <input
                  aria-label="Filter by category"
                  maxLength={100}
                  value={categoryFilter}
                  onChange={(event) => setCategoryFilter(event.target.value)}
                  placeholder="Category"
                  className="min-w-0 rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                />
                <input
                  aria-label="Minimum price"
                  type="number"
                  min="0"
                  step="0.01"
                  value={minimumPrice}
                  onChange={(event) => setMinimumPrice(event.target.value)}
                  placeholder="Min price"
                  className="min-w-0 rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                />
                <input
                  aria-label="Maximum price"
                  type="number"
                  min="0"
                  step="0.01"
                  value={maximumPrice}
                  onChange={(event) => setMaximumPrice(event.target.value)}
                  placeholder="Max price"
                  className="min-w-0 rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                />
                <button
                  type="submit"
                  disabled={busyAction !== null}
                  className="rounded-xl bg-slate-900 px-6 py-3 font-semibold text-white hover:bg-slate-800 disabled:cursor-wait disabled:opacity-60"
                >
                  {busyAction === "search" ? "Searching…" : "Search"}
                </button>
                <button
                  type="button"
                  onClick={() => void clearFilters()}
                  disabled={!hasActiveFilters || busyAction !== null}
                  className="rounded-xl border border-slate-200 px-4 py-3 font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                >
                  Clear filters
                </button>
              </form>

              <section className="mb-8 rounded-2xl border border-indigo-100 bg-white p-5 shadow-sm sm:p-6">
                <div>
                  <p className="text-xs font-bold uppercase tracking-widest text-indigo-700">
                    ShopPilot assistant
                  </p>
                  <h2 className="mt-1 text-xl font-bold">
                    Describe what you need
                  </h2>
                  <p className="mt-1 text-sm text-slate-500">
                    Uses optional Google Gemini AI (when configured on the
                    backend) with deterministic catalogue matching as fallback.
                    All product prices, stock, and recommendations come directly
                    from our PostgreSQL catalogue.
                  </p>
                </div>
                <form
                  onSubmit={askShoppingAssistant}
                  className="mt-4 flex flex-col gap-3 sm:flex-row"
                >
                  <label htmlFor="assistant-query" className="sr-only">
                    Describe what you are shopping for
                  </label>
                  <input
                    id="assistant-query"
                    required
                    minLength={3}
                    maxLength={1000}
                    value={assistantQuery}
                    onChange={(event) => setAssistantQuery(event.target.value)}
                    placeholder="For example: a laptop for programming under ₹50,000"
                    className="min-w-0 flex-1 rounded-xl border border-slate-200 px-4 py-3 outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                  />
                  <button
                    type="submit"
                    disabled={
                      busyAction !== null || assistantQuery.trim().length < 3
                    }
                    className="rounded-xl bg-indigo-700 px-6 py-3 font-semibold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-60"
                  >
                    {busyAction === "assistant"
                      ? "Searching catalogue…"
                      : "Get suggestions"}
                  </button>
                </form>
                {assistantQuery.trim().length > 0 &&
                  assistantQuery.trim().length < 3 && (
                    <p className="mt-2 text-xs text-slate-500">
                      Enter at least 3 characters to ask the assistant.
                    </p>
                  )}
                {assistantResult && (
                  <div
                    className="mt-5 border-t border-slate-100 pt-4"
                    aria-live="polite"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="text-sm text-slate-700">
                        {assistantResult.message}
                      </p>
                      <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-semibold text-slate-600">
                        {assistantResult.status.replace(/_/g, " ")}
                      </span>
                    </div>
                    {(assistantResult.requirements.category ||
                      assistantResult.requirements.min_budget ||
                      assistantResult.requirements.max_budget ||
                      assistantResult.requirements.keywords.length > 0) && (
                      <div className="mt-2 flex flex-wrap gap-2 text-xs text-slate-600">
                        {assistantResult.requirements.category && (
                          <span className="rounded-md bg-indigo-50 px-2 py-1 text-indigo-700">
                            Category: {assistantResult.requirements.category}
                          </span>
                        )}
                        {assistantResult.requirements.min_budget && (
                          <span className="rounded-md bg-slate-100 px-2 py-1">
                            Min:{" "}
                            {money(assistantResult.requirements.min_budget)}
                          </span>
                        )}
                        {assistantResult.requirements.max_budget && (
                          <span className="rounded-md bg-slate-100 px-2 py-1">
                            Max:{" "}
                            {money(assistantResult.requirements.max_budget)}
                          </span>
                        )}
                        {assistantResult.requirements.keywords.length > 0 && (
                          <span className="rounded-md bg-slate-100 px-2 py-1">
                            Keywords:{" "}
                            {assistantResult.requirements.keywords.join(", ")}
                          </span>
                        )}
                      </div>
                    )}
                    {assistantResult.recommendations.length > 0 && (
                      <div className="mt-4 grid gap-3 md:grid-cols-2 xl:grid-cols-3">
                        {assistantResult.recommendations.map(
                          (recommendation) => (
                            <article
                              key={recommendation.product_id}
                              className="rounded-xl border border-slate-200 p-4"
                            >
                              <ProductThumbnail
                                name={recommendation.name}
                                category={recommendation.category}
                                imageUrl={recommendation.image_url}
                                compact
                              />
                              <p className="text-xs font-semibold uppercase tracking-wide text-indigo-700">
                                {recommendation.category}
                              </p>
                              <h3 className="mt-1 font-bold">
                                {recommendation.name}
                              </h3>
                              <p className="mt-2 text-sm text-slate-600">
                                {recommendation.explanation}
                              </p>
                              <div className="mt-3 flex items-center justify-between gap-3">
                                <span className="font-bold">
                                  {money(
                                    recommendation.price,
                                    recommendation.currency,
                                  )}
                                </span>
                                <span className="text-xs text-slate-500">
                                  {recommendation.stock_quantity > 0
                                    ? `${recommendation.stock_quantity} in stock`
                                    : "Out of stock"}
                                </span>
                              </div>
                              <div className="mt-3 flex gap-2">
                                <button
                                  type="button"
                                  onClick={() =>
                                    void addProduct(recommendation.product_id)
                                  }
                                  disabled={
                                    recommendation.stock_quantity < 1 ||
                                    busyAction !== null
                                  }
                                  className="flex-1 rounded-lg border border-indigo-200 px-3 py-2 text-sm font-semibold text-indigo-700 hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                  {recommendation.stock_quantity < 1
                                    ? "Out of stock"
                                    : busyAction ===
                                        `add-${recommendation.product_id}`
                                      ? "Adding…"
                                      : "Add to cart"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() =>
                                    toggleCompareProduct(
                                      recommendation.product_id,
                                      recommendation.name,
                                    )
                                  }
                                  className={`rounded-lg border px-3 py-2 text-xs font-semibold ${
                                    selectedCompareProducts.some(
                                      (item) =>
                                        item.id === recommendation.product_id,
                                    )
                                      ? "border-indigo-700 bg-indigo-700 text-white"
                                      : "border-slate-200 text-slate-700 hover:bg-slate-50"
                                  }`}
                                >
                                  {selectedCompareProducts.some(
                                    (item) =>
                                      item.id === recommendation.product_id,
                                  )
                                    ? "Selected"
                                    : "Compare"}
                                </button>
                              </div>
                            </article>
                          ),
                        )}
                      </div>
                    )}
                  </div>
                )}
              </section>

              {selectedCompareProducts.length > 0 && (
                <section
                  aria-label="Comparison bar"
                  className="mb-6 rounded-2xl border border-indigo-200 bg-white p-4 shadow-sm"
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-xs font-bold uppercase tracking-wider text-indigo-700">
                        Compare ({selectedCompareProducts.length}/4)
                      </span>
                      {selectedCompareProducts.map((item) => (
                        <span
                          key={item.id}
                          className="inline-flex items-center gap-1.5 rounded-full bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-900"
                        >
                          {item.name}
                          <button
                            type="button"
                            aria-label={`Remove ${item.name} from comparison`}
                            onClick={() =>
                              toggleCompareProduct(item.id, item.name)
                            }
                            className="text-indigo-700 hover:text-indigo-950"
                          >
                            ×
                          </button>
                        </span>
                      ))}
                      {selectedCompareProducts.length < 2 && (
                        <span className="text-xs text-slate-500">
                          Select at least 2 products to compare.
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <input
                        aria-label="Comparison focus"
                        value={compareFocus}
                        onChange={(event) =>
                          setCompareFocus(event.target.value)
                        }
                        placeholder="Optional focus (e.g. battery)"
                        className="rounded-xl border border-slate-200 px-3 py-1.5 text-xs outline-none focus:border-indigo-500"
                      />
                      <button
                        type="button"
                        onClick={() => void handleRunComparison()}
                        disabled={
                          selectedCompareProducts.length < 2 || compareLoading
                        }
                        className="rounded-xl bg-indigo-700 px-4 py-1.5 text-xs font-bold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        {compareLoading ? "Comparing…" : "Compare now"}
                      </button>
                      <button
                        type="button"
                        onClick={clearComparison}
                        className="rounded-xl border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                      >
                        Clear
                      </button>
                    </div>
                  </div>
                </section>
              )}

              {compareOpen && (
                <section
                  aria-label="Product comparison"
                  className="mb-8 rounded-2xl border border-slate-200 bg-white p-6 shadow-sm"
                >
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <p className="text-xs font-bold uppercase tracking-widest text-indigo-700">
                        Side-by-side comparison
                      </p>
                      <h2 className="mt-1 text-xl font-bold">
                        Product Comparison
                      </h2>
                    </div>
                    <div className="flex items-center gap-2">
                      {compareResult && (
                        <span
                          className={`rounded-full px-3 py-1 text-xs font-bold ${
                            compareResult.source === "gemini"
                              ? "bg-indigo-100 text-indigo-800"
                              : "bg-slate-100 text-slate-700"
                          }`}
                        >
                          {compareResult.source === "gemini"
                            ? "AI-generated (Gemini)"
                            : "Deterministic comparison"}
                        </span>
                      )}
                      <button
                        type="button"
                        onClick={() => setCompareOpen(false)}
                        className="rounded-lg border border-slate-200 px-3 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                      >
                        Close
                      </button>
                    </div>
                  </div>

                  {compareLoading ? (
                    <p className="mt-4 text-sm text-slate-500">
                      Comparing selected products…
                    </p>
                  ) : compareError ? (
                    <div className="mt-4 rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
                      <p className="font-semibold">
                        Unable to compare products: {compareError}
                      </p>
                      <button
                        type="button"
                        onClick={() => void handleRunComparison()}
                        className="mt-2 rounded-lg border border-rose-300 bg-white px-3 py-1 text-xs font-semibold text-rose-800 hover:bg-rose-100"
                      >
                        Retry comparison
                      </button>
                    </div>
                  ) : !compareResult || compareResult.products.length === 0 ? (
                    <p className="mt-4 text-sm text-slate-500">
                      Select 2 to 4 products to view a side-by-side comparison.
                    </p>
                  ) : (
                    <div className="mt-4 space-y-4">
                      <div className="rounded-xl bg-slate-50 p-4 text-sm text-slate-700">
                        <p className="font-semibold text-slate-900">
                          {compareResult.summary}
                        </p>
                        {compareResult.trade_offs.length > 0 && (
                          <ul className="mt-2 list-disc space-y-1 pl-5 text-xs text-slate-600">
                            {compareResult.trade_offs.map((point) => (
                              <li key={point}>{point}</li>
                            ))}
                          </ul>
                        )}
                      </div>

                      <div className="overflow-x-auto">
                        <table className="w-full min-w-[600px] border-collapse text-left text-sm">
                          <thead>
                            <tr className="border-b border-slate-200">
                              <th className="w-40 py-3 pr-4 text-xs font-bold uppercase tracking-wider text-slate-500">
                                Attribute
                              </th>
                              {compareResult.products.map((item) => (
                                <th
                                  key={item.id}
                                  className="min-w-[180px] px-3 py-3 align-top"
                                >
                                  <ProductThumbnail
                                    name={item.name}
                                    category={item.category}
                                    imageUrl={item.image_url}
                                    compact
                                  />
                                  <p className="mt-1 font-bold text-slate-900">
                                    {item.name}
                                  </p>
                                  <p className="text-xs font-normal text-slate-500">
                                    {item.category}
                                  </p>
                                  <button
                                    type="button"
                                    onClick={() => void addProduct(item.id)}
                                    disabled={
                                      !item.in_stock || busyAction !== null
                                    }
                                    className="mt-2 w-full rounded-lg border border-indigo-200 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"
                                  >
                                    {item.in_stock
                                      ? busyAction === `add-${item.id}`
                                        ? "Adding…"
                                        : "Add to cart"
                                      : "Out of stock"}
                                  </button>
                                </th>
                              ))}
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-slate-100">
                            {compareResult.comparison_rows.map((row) => (
                              <tr key={row.key}>
                                <th className="py-2.5 pr-4 text-xs font-semibold text-slate-600">
                                  {row.label}
                                </th>
                                {compareResult.products.map((item) => {
                                  const cell =
                                    row.values[item.id] ?? "Not available";
                                  return (
                                    <td
                                      key={item.id}
                                      className={`px-3 py-2.5 text-xs ${
                                        cell === "Not available"
                                          ? "italic text-slate-400"
                                          : "text-slate-800"
                                      }`}
                                    >
                                      {cell}
                                    </td>
                                  );
                                })}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    </div>
                  )}
                </section>
              )}

              <div className="grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_380px]">
                <section>
                  <div className="mb-4 flex items-end justify-between">
                    <div>
                      <p className="text-sm font-semibold uppercase tracking-widest text-indigo-700">
                        Catalogue
                      </p>
                      <h2 className="mt-1 text-2xl font-bold">Shop products</h2>
                    </div>
                    <span className="text-sm text-slate-500">
                      {productsLoading
                        ? "Loading…"
                        : `${products.length} shown`}
                    </span>
                  </div>
                  {productsLoading ? (
                    <div className="rounded-2xl border border-slate-200 bg-white p-10 text-center text-slate-500">
                      Loading catalogue…
                    </div>
                  ) : productsError && products.length === 0 ? (
                    <div className="rounded-2xl border border-rose-200 bg-rose-50 p-8 text-center text-rose-800">
                      <p className="font-semibold">
                        Unable to load products: {productsError}
                      </p>
                      <button
                        type="button"
                        onClick={() => void changeProductPage(productOffset)}
                        className="mt-4 rounded-xl border border-rose-300 bg-white px-4 py-2 text-sm font-semibold text-rose-800 hover:bg-rose-100"
                      >
                        Retry
                      </button>
                    </div>
                  ) : products.length === 0 ? (
                    <div className="rounded-2xl border border-dashed border-slate-300 bg-white p-10 text-center text-slate-500">
                      <p>No products found. Try another search.</p>
                      {hasActiveFilters && (
                        <button
                          type="button"
                          onClick={() => void clearFilters()}
                          className="mt-3 rounded-lg border border-slate-300 px-3 py-1.5 text-sm font-semibold text-slate-700 hover:bg-slate-50"
                        >
                          Clear filters
                        </button>
                      )}
                    </div>
                  ) : (
                    <>
                      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                        {products.map((product) => {
                          const differentSeller =
                            Boolean(cart.merchant_id) &&
                            Boolean(product.merchant_id) &&
                            cart.merchant_id !== product.merchant_id;
                          const differentCurrency =
                            Boolean(cart.currency) &&
                            cart.currency !== product.currency;
                          const cartConstraintBlocked =
                            differentSeller || differentCurrency;

                          return (
                            <article
                              key={product.id}
                              className="flex flex-col rounded-2xl border border-slate-100 bg-white p-5 shadow-sm"
                            >
                              <ProductThumbnail
                                name={product.name}
                                category={product.category}
                                imageUrl={product.image_url}
                              />
                              <p className="text-xs font-bold uppercase tracking-widest text-indigo-700">
                                {product.category}
                              </p>
                              <h3 className="mt-1 text-lg font-bold">
                                {product.name}
                              </h3>
                              <p className="mt-2 line-clamp-3 min-h-12 text-sm leading-6 text-slate-500">
                                {product.description ||
                                  "A great find from our catalogue."}
                              </p>
                              {product.specifications &&
                                Object.keys(product.specifications).length >
                                  0 && (
                                  <div className="mt-2 flex flex-wrap gap-1.5">
                                    {Object.entries(product.specifications)
                                      .slice(0, 3)
                                      .map(([specKey, specVal]) => (
                                        <span
                                          key={specKey}
                                          className="rounded-md bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-700"
                                        >
                                          {specKey}: {specVal}
                                        </span>
                                      ))}
                                  </div>
                                )}
                              <div className="mt-4 flex items-center justify-between">
                                <span className="text-lg font-extrabold">
                                  {money(product.price, product.currency)}
                                </span>
                                <span className="text-xs text-slate-500">
                                  {product.stock_quantity > 0
                                    ? `${product.stock_quantity} in stock`
                                    : "Out of stock"}
                                </span>
                              </div>
                              {cartConstraintBlocked && (
                                <p className="mt-2 text-xs text-amber-700">
                                  Cart allows one seller and currency at a time.
                                </p>
                              )}
                              <div className="mt-4 flex gap-2">
                                <button
                                  type="button"
                                  onClick={() => void addProduct(product.id)}
                                  disabled={
                                    product.stock_quantity < 1 ||
                                    cartConstraintBlocked ||
                                    busyAction !== null
                                  }
                                  className="flex-1 rounded-xl border border-indigo-200 px-4 py-2.5 font-semibold text-indigo-700 hover:bg-indigo-50 disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                  {busyAction === `add-${product.id}`
                                    ? "Adding…"
                                    : product.stock_quantity < 1
                                      ? "Out of stock"
                                      : cartConstraintBlocked
                                        ? "Different seller"
                                        : "Add to cart"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() =>
                                    toggleCompareProduct(
                                      product.id,
                                      product.name,
                                    )
                                  }
                                  aria-pressed={selectedCompareProducts.some(
                                    (item) => item.id === product.id,
                                  )}
                                  className={`rounded-xl border px-3 py-2.5 text-xs font-semibold ${
                                    selectedCompareProducts.some(
                                      (item) => item.id === product.id,
                                    )
                                      ? "border-indigo-700 bg-indigo-700 text-white"
                                      : "border-slate-200 text-slate-700 hover:bg-slate-50"
                                  }`}
                                >
                                  {selectedCompareProducts.some(
                                    (item) => item.id === product.id,
                                  )
                                    ? "Selected"
                                    : "Compare"}
                                </button>
                              </div>
                            </article>
                          );
                        })}
                      </div>
                      {(productOffset > 0 || hasMoreProducts) && (
                        <div className="mt-6 flex items-center justify-between">
                          <button
                            type="button"
                            onClick={() =>
                              void changeProductPage(productOffset - PAGE_SIZE)
                            }
                            disabled={productOffset === 0 || busyAction !== null}
                            className="rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            Previous
                          </button>
                          <span className="text-xs text-slate-500">
                            Page {Math.floor(productOffset / PAGE_SIZE) + 1}
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              void changeProductPage(productOffset + PAGE_SIZE)
                            }
                            disabled={!hasMoreProducts || busyAction !== null}
                            className="rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            Next
                          </button>
                        </div>
                      )}
                    </>
                  )}
                </section>

                <aside className="space-y-5">
                  <section className="rounded-2xl bg-white p-5 shadow-sm">
                    <div className="flex items-center justify-between">
                      <h2 className="text-xl font-bold">Your cart</h2>
                      <span className="rounded-full bg-indigo-50 px-3 py-1 text-sm font-bold text-indigo-700">
                        {cart.items.reduce(
                          (total, item) => total + item.quantity,
                          0,
                        )}
                      </span>
                    </div>
                    {cart.items.length === 0 ? (
                      <p className="py-8 text-center text-sm text-slate-500">
                        Your cart is empty. Add a product to get started.
                      </p>
                    ) : (
                      <>
                        <ul className="mt-4 divide-y divide-slate-100">
                          {cart.items.map((item) => {
                            const outOfStock = item.available_stock <= 0;
                            const exceedsStock =
                              !outOfStock &&
                              item.quantity > item.available_stock;
                            return (
                              <li key={item.product_id} className="py-4">
                                <div className="flex justify-between gap-3">
                                  <div>
                                    <p className="font-semibold">
                                      {item.product_name}
                                    </p>
                                    <p className="mt-1 text-sm text-slate-500">
                                      {money(item.unit_price, item.currency)}{" "}
                                      each
                                    </p>
                                  </div>
                                  <button
                                    type="button"
                                    onClick={() =>
                                      void deleteCartItem(item.product_id)
                                    }
                                    disabled={busyAction !== null}
                                    aria-label={`Remove ${item.product_name}`}
                                    className="text-sm font-semibold text-rose-600 hover:text-rose-800 disabled:opacity-50"
                                  >
                                    Remove
                                  </button>
                                </div>
                                {outOfStock && (
                                  <p className="mt-2 text-xs font-medium text-rose-700">
                                    Out of stock — remove this item before
                                    checkout.
                                  </p>
                                )}
                                {exceedsStock && (
                                  <p className="mt-2 text-xs font-medium text-rose-700">
                                    Only {item.available_stock} in stock —
                                    reduce quantity before checkout.
                                  </p>
                                )}
                                <div className="mt-3 flex items-center justify-between">
                                  <div className="flex items-center rounded-lg border border-slate-200">
                                    <button
                                      type="button"
                                      aria-label={`Decrease ${item.product_name} quantity`}
                                      disabled={
                                        item.quantity <= 1 ||
                                        busyAction !== null
                                      }
                                      onClick={() =>
                                        void changeQuantity(
                                          item.product_id,
                                          item.quantity - 1,
                                        )
                                      }
                                      className="px-3 py-1.5 disabled:opacity-40"
                                    >
                                      −
                                    </button>
                                    <span className="min-w-8 text-center text-sm font-semibold">
                                      {item.quantity}
                                    </span>
                                    <button
                                      type="button"
                                      aria-label={`Increase ${item.product_name} quantity`}
                                      disabled={
                                        item.quantity >= item.available_stock ||
                                        busyAction !== null
                                      }
                                      onClick={() =>
                                        void changeQuantity(
                                          item.product_id,
                                          item.quantity + 1,
                                        )
                                      }
                                      className="px-3 py-1.5 disabled:opacity-40"
                                    >
                                      +
                                    </button>
                                  </div>
                                  <span className="font-bold">
                                    {money(item.subtotal, item.currency)}
                                  </span>
                                </div>
                              </li>
                            );
                          })}
                        </ul>
                        <div className="flex justify-between border-t border-slate-100 pt-4 font-bold">
                          <span>Subtotal</span>
                          <span>
                            {money(cart.subtotal, cart.currency || "INR")}
                          </span>
                        </div>
                        <p className="mt-2 text-xs leading-5 text-slate-500">
                          Final prices and stock are validated by the backend
                          when your order is created.
                        </p>
                        {hasCartStockIssue && (
                          <p className="mt-2 text-xs font-semibold text-rose-700">
                            Resolve stock warnings above before creating your
                            order.
                          </p>
                        )}
                        <button
                          type="button"
                          onClick={() => void createOrderAndPay()}
                          disabled={
                            cart.items.length === 0 ||
                            hasCartStockIssue ||
                            busyAction !== null
                          }
                          className="mt-5 w-full rounded-xl bg-indigo-700 px-4 py-3 font-bold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {busyAction === "order"
                            ? "Creating secure order…"
                            : "Create order & pay"}
                        </button>
                      </>
                    )}
                  </section>

                  {activeOrder &&
                    (activeOrder.payment_status !== "paid" ||
                      activeOrder.payment_attention_required) && (
                      <section className="rounded-2xl border border-indigo-100 bg-indigo-50 p-5">
                        <p className="text-xs font-bold uppercase tracking-widest text-indigo-700">
                          {activeOrder.payment_attention_required
                            ? "Payment attention required"
                            : "Continue your order"}
                        </p>
                        <h2 className="mt-2 text-lg font-bold">
                          {activeOrder.order_number}
                        </h2>
                        <p className="mt-1 text-sm text-slate-600">
                          {money(activeOrder.total, activeOrder.currency)} ·{" "}
                          {activeOrder.status} · payment{" "}
                          {activeOrder.payment_status}
                        </p>
                        {activeOrder.payment_attention_required && (
                          <div
                            role="alert"
                            className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs font-medium text-amber-900"
                          >
                            Manual attention required: this order has a payment
                            discrepancy (such as a late or duplicate capture).
                            Do not retry payment.
                          </div>
                        )}
                        <button
                          type="button"
                          onClick={() => openDemoCheckout(activeOrder)}
                          disabled={
                            busyAction !== null ||
                            isPaymentRetryDisabled(activeOrder, activeRecovery)
                          }
                          className="mt-4 w-full rounded-xl bg-indigo-700 px-4 py-3 font-bold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          Continue to payment
                        </button>
                        <button
                          type="button"
                          onClick={() => void beginPayment(activeOrder)}
                          disabled={
                            busyAction !== null ||
                            !razorpayReady ||
                            isPaymentRetryDisabled(activeOrder, activeRecovery)
                          }
                          className="mt-2 w-full rounded-xl border border-slate-300 bg-white px-4 py-2.5 text-sm font-semibold text-slate-800 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                          {busyAction === "payment"
                            ? "Preparing Razorpay…"
                            : "Pay with Razorpay (Test Mode)"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void checkPaymentStatus(activeOrder)}
                          disabled={busyAction !== null}
                          className="mt-2 w-full rounded-xl border border-indigo-200 px-4 py-2.5 text-sm font-semibold text-indigo-800 hover:bg-white disabled:opacity-50"
                        >
                          {busyAction === "reconcile"
                            ? "Checking status…"
                            : "Check payment status"}
                        </button>
                        <button
                          type="button"
                          onClick={() => void loadPaymentRecovery(activeOrder)}
                          disabled={busyAction !== null}
                          className="mt-2 w-full rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                        >
                          {busyAction === "recovery"
                            ? "Loading guidance…"
                            : "View payment recovery guidance"}
                        </button>
                        {activeOrder.status === "pending" &&
                          activeOrder.payment_status !== "paid" && (
                            <button
                              type="button"
                              onClick={() => void handleCancelOrder(activeOrder)}
                              disabled={busyAction !== null}
                              className="mt-2 w-full rounded-xl border border-rose-200 px-4 py-2.5 text-sm font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                            >
                              {busyAction === `cancel-${activeOrder.id}`
                                ? "Cancelling order…"
                                : "Cancel order"}
                            </button>
                          )}
                        {activeRecovery && (
                          <div
                            className="mt-3 rounded-xl bg-white p-3 text-sm text-slate-700"
                            aria-live="polite"
                          >
                            <p>
                              <span className="font-semibold">
                                {activeRecovery.action.replace(/_/g, " ")}:{" "}
                              </span>
                              {activeRecovery.message}
                            </p>
                            {activeRecovery.payment_attention_required && (
                              <p className="mt-1 text-xs font-semibold text-amber-800">
                                Manual review flagged on this order.
                              </p>
                            )}
                          </div>
                        )}
                      </section>
                    )}

                  <section className="rounded-2xl bg-white p-5 shadow-sm">
                    <div className="flex items-center justify-between gap-2">
                      <h2 className="font-bold">Recent orders</h2>
                      <button
                        type="button"
                        onClick={() => void handleRefreshOrders()}
                        disabled={busyAction !== null}
                        className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        {busyAction === "orders-refresh"
                          ? "Refreshing…"
                          : "Refresh orders"}
                      </button>
                    </div>
                    {orders.length === 0 ? (
                      <p className="mt-3 text-sm text-slate-500">
                        Your orders will appear here.
                      </p>
                    ) : (
                      <>
                        <ul className="mt-3 space-y-3">
                          {visibleOrders.map((order) => {
                            const isExpanded = expandedOrderId === order.id;
                            const canSelect =
                              (order.status === "pending" &&
                                order.payment_status !== "paid") ||
                              order.payment_attention_required;
                            const canCancel =
                              order.status === "pending" &&
                              order.payment_status !== "paid";
                            return (
                              <li
                                key={order.id}
                                className="border-t border-slate-100 pt-3 text-sm"
                              >
                                <div className="flex items-start justify-between gap-2">
                                  <div>
                                    <p className="font-semibold">
                                      {order.order_number}
                                    </p>
                                    <p className="mt-0.5 text-xs text-slate-500">
                                      {new Date(
                                        order.created_at,
                                      ).toLocaleDateString()}{" "}
                                      · {money(order.total, order.currency)} ·{" "}
                                      {order.status}
                                    </p>
                                    {order.paid_at && (
                                      <p className="mt-0.5 text-xs text-emerald-700">
                                        Paid{" "}
                                        {new Date(
                                          order.paid_at,
                                        ).toLocaleString()}
                                      </p>
                                    )}
                                    {order.payment_attention_required && (
                                      <p className="mt-0.5 text-xs font-semibold text-amber-800">
                                        Attention required
                                      </p>
                                    )}
                                  </div>
                                  <div className="flex flex-wrap items-center justify-end gap-1.5">
                                    <span
                                      className={
                                        order.payment_status === "paid"
                                          ? "font-semibold text-emerald-700"
                                          : order.payment_status === "failed"
                                            ? "font-semibold text-rose-700"
                                            : "font-semibold text-slate-500"
                                      }
                                    >
                                      {order.payment_status}
                                    </span>
                                    {canSelect && (
                                      <button
                                        type="button"
                                        onClick={() => setActiveOrder(order)}
                                        disabled={busyAction !== null}
                                        aria-pressed={
                                          activeOrder?.id === order.id
                                        }
                                        className="rounded-lg border border-indigo-200 px-2 py-1 text-xs font-semibold text-indigo-800 hover:bg-indigo-50 disabled:opacity-50"
                                      >
                                        {activeOrder?.id === order.id
                                          ? "Selected"
                                          : "Select"}
                                      </button>
                                    )}
                                    {canCancel && (
                                      <button
                                        type="button"
                                        onClick={() =>
                                          void handleCancelOrder(order)
                                        }
                                        disabled={busyAction !== null}
                                        className="rounded-lg border border-rose-200 px-2 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                                      >
                                        {busyAction === `cancel-${order.id}`
                                          ? "Cancelling…"
                                          : "Cancel"}
                                      </button>
                                    )}
                                  </div>
                                </div>
                                {order.items.length > 0 && (
                                  <div className="mt-1.5">
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setExpandedOrderId(
                                          isExpanded ? null : order.id,
                                        )
                                      }
                                      className="text-xs font-semibold text-indigo-700 hover:text-indigo-900"
                                    >
                                      {isExpanded
                                        ? "Hide items"
                                        : `View items (${order.items.length})`}
                                    </button>
                                    {isExpanded && (
                                      <ul className="mt-1.5 space-y-1 rounded-lg bg-slate-50 p-2 text-xs text-slate-600">
                                        {order.items.map((item) => (
                                          <li
                                            key={`${order.id}-${item.product_id}`}
                                            className="flex justify-between gap-2"
                                          >
                                            <span>
                                              {item.product_name || "Product"} ×{" "}
                                              {item.quantity}
                                            </span>
                                            <span>
                                              {money(
                                                item.unit_price,
                                                order.currency,
                                              )}
                                            </span>
                                          </li>
                                        ))}
                                      </ul>
                                    )}
                                  </div>
                                )}
                              </li>
                            );
                          })}
                        </ul>
                        {orders.length > 5 && (
                          <button
                            type="button"
                            onClick={() => setShowAllOrders((prev) => !prev)}
                            className="mt-3 w-full rounded-lg border border-slate-200 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                          >
                            {showAllOrders
                              ? "Show recent (5)"
                              : `View all orders (${orders.length})`}
                          </button>
                        )}
                      </>
                    )}
                  </section>
                </aside>
              </div>
            </>
          )}
        </div>
        <footer className="border-t border-slate-200 bg-white px-5 py-5 text-center text-xs text-slate-500">
          ShopPilot AI · Demo Checkout &amp; Razorpay Test Mode
        </footer>
      </main>
      {demoCheckout && (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby="demo-checkout-title"
          className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4"
        >
          <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
            <span className="inline-flex items-center rounded-full bg-amber-100 px-3 py-1 text-xs font-bold uppercase tracking-wider text-amber-900">
              DEMO CHECKOUT · Simulated Payment
            </span>
            <h2
              id="demo-checkout-title"
              className="mt-3 text-xl font-bold text-slate-900"
            >
              Complete Demo Payment
            </h2>
            <p className="mt-1 text-xs text-slate-500">
              Simulated transaction for demonstration only. Not processed by
              Razorpay.
            </p>
            <div className="mt-4 rounded-xl bg-slate-50 p-4">
              <div className="flex items-center justify-between text-sm">
                <span className="text-slate-600">Order</span>
                <span className="font-semibold text-slate-900">
                  {demoCheckout.order.order_number}
                </span>
              </div>
              <div className="mt-2 flex items-center justify-between">
                <span className="text-sm text-slate-600">Amount</span>
                <span className="text-lg font-extrabold text-indigo-700">
                  {money(
                    demoCheckout.order.total,
                    demoCheckout.order.currency,
                  )}
                </span>
              </div>
            </div>
            <fieldset className="mt-4">
              <legend className="text-sm font-semibold text-slate-800">
                Select demo payment method
              </legend>
              <div className="mt-2 grid grid-cols-3 gap-2">
                {(
                  [
                    { id: "upi", label: "UPI" },
                    { id: "card", label: "Card" },
                    { id: "net_banking", label: "Net Banking" },
                  ] as const
                ).map((method) => (
                  <label
                    key={method.id}
                    className={`flex cursor-pointer items-center justify-center rounded-xl border px-3 py-2.5 text-center text-sm font-semibold ${
                      demoMethod === method.id
                        ? "border-indigo-600 bg-indigo-50 text-indigo-800"
                        : "border-slate-200 text-slate-700 hover:bg-slate-50"
                    }`}
                  >
                    <input
                      type="radio"
                      name="demo-payment-method"
                      value={method.id}
                      checked={demoMethod === method.id}
                      onChange={() => setDemoMethod(method.id)}
                      className="sr-only"
                    />
                    {method.label}
                  </label>
                ))}
              </div>
            </fieldset>
            <div className="mt-6 flex gap-3">
              <button
                type="button"
                onClick={() => setDemoCheckout(null)}
                disabled={busyAction === "demo-payment"}
                className="flex-1 rounded-xl border border-slate-300 px-4 py-2.5 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleDemoPayNow()}
                disabled={busyAction !== null}
                className="flex-1 rounded-xl bg-indigo-700 px-4 py-2.5 text-sm font-bold text-white hover:bg-indigo-800 disabled:opacity-50"
              >
                {busyAction === "demo-payment" ? "Processing…" : "Pay Now"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
