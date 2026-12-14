export interface Product {
  id: string;
  sku?: string;
  name: string;
  description: string | null;
  price: string;
  category: string;
  stock_quantity: number;
  currency: string;
  image_url: string | null;
  specifications?: Record<string, string> | null;
  merchant_id?: string;
  created_at?: string;
}

export interface CartLine {
  product_id: string;
  product_name: string;
  quantity: number;
  unit_price: string;
  subtotal: string;
  currency: string;
  available_stock: number;
}

export interface Cart {
  items: CartLine[];
  subtotal: string;
  currency: string | null;
  merchant_id: string | null;
}

export interface OrderItem {
  product_id: string;
  product_name: string | null;
  quantity: number;
  unit_price: string;
}

export interface CustomerOrder {
  id: string;
  order_number: string;
  customer_id?: string;
  merchant_id?: string;
  status: "pending" | "processing" | "shipped" | "delivered" | "cancelled";
  payment_status: "unpaid" | "pending" | "failed" | "paid";
  paid_at: string | null;
  payment_attention_required: boolean;
  currency: string;
  subtotal: string;
  total: string;
  idempotency_key: string | null;
  created_at: string;
  updated_at: string;
  items: OrderItem[];
}

export interface CustomerSession {
  access_token: string;
  expires_at: string;
  customer_id: string;
}

export interface PaymentAttempt {
  id: string;
  order_id: string;
  attempt_number?: number;
  amount_paise: number;
  currency: string;
  status: "creating" | "pending" | "failed" | "paid" | "unresolved";
  razorpay_order_id: string | null;
  key_id: string;
}

export interface PaymentVerification {
  attempt_id: string;
  order_id: string;
  payment_status: "unpaid" | "pending" | "failed" | "paid";
  attempt_status: "creating" | "pending" | "failed" | "paid" | "unresolved";
  attention_required: boolean;
}

export type DemoPaymentMethod = "upi" | "card" | "net_banking";

export interface DemoPaymentResult {
  attempt_id: string;
  order_id: string;
  order_number: string;
  payment_status: "paid";
  order_status: "processing";
  attempt_status: "paid";
  amount_paise: number;
  currency: string;
  payment_method: DemoPaymentMethod;
  transaction_reference: string;
  is_demo: true;
  paid_at: string;
}

export interface PaymentReconciliation {
  outcome:
    | "recovered"
    | "failed"
    | "paid"
    | "not_found"
    | "ambiguous"
    | "mismatch"
    | "provider_unavailable"
    | "in_progress"
    | "already_linked"
    | "not_reconcilable";
  attempt_id: string;
  order_id: string;
  attempt_status: "creating" | "pending" | "failed" | "paid" | "unresolved";
  razorpay_order_id: string | null;
}

export interface ShoppingRequirements {
  category: string | null;
  min_budget: string | null;
  max_budget: string | null;
  keywords: string[];
  preferences: string[];
  budget_conflict: boolean;
}

export interface ShoppingRecommendation {
  product_id: string;
  name: string;
  price: string;
  currency: string;
  description: string | null;
  category: string;
  stock_quantity: number;
  image_url: string | null;
  explanation: string;
}

export interface ShoppingChatResponse {
  status:
    | "success"
    | "no_matches"
    | "out_of_stock"
    | "needs_clarification";
  message: string;
  requirements: ShoppingRequirements;
  recommendations: ShoppingRecommendation[];
}

export interface PaymentRecovery {
  order_id: string;
  order_status: string;
  payment_status: "unpaid" | "pending" | "failed" | "paid";
  action:
    | "none"
    | "start_payment"
    | "retry_payment"
    | "continue_payment"
    | "await_reconciliation"
    | "order_cancelled"
    | "manual_reconciliation";
  message: string;
  can_retry: boolean;
  payment_attention_required: boolean;
  latest_attempt_id: string | null;
}

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

function extractErrorMessage(
  detail: unknown,
  fallbackStatus: number,
): string {
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail)) {
    const first = detail.find(
      (item): item is { msg?: unknown } =>
        typeof item === "object" && item !== null && "msg" in item,
    );
    if (first && typeof first.msg === "string" && first.msg.trim()) {
      return first.msg;
    }
    return "Some submitted information is invalid.";
  }
  if (
    typeof detail === "object" &&
    detail !== null &&
    "message" in detail &&
    typeof (detail as { message?: unknown }).message === "string"
  ) {
    return (detail as { message: string }).message;
  }
  return `Request failed (${fallbackStatus}).`;
}

export async function request<T>(
  path: string,
  options: {
    token?: string;
    method?: string;
    body?: unknown;
    idempotencyKey?: string;
  } = {},
): Promise<T> {
  const headers = new Headers();
  if (options.token) {
    headers.set("Authorization", `Bearer ${options.token}`);
  }
  if (options.body !== undefined) {
    headers.set("Content-Type", "application/json");
  }
  if (options.idempotencyKey) {
    headers.set("Idempotency-Key", options.idempotencyKey);
  }

  const response = await fetch(`/backend-api/${path}`, {
    method: options.method ?? "GET",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    cache: "no-store",
  });

  if (!response.ok) {
    let message = `Request failed (${response.status}).`;
    try {
      const payload: { detail?: unknown } = await response.json();
      message = extractErrorMessage(payload.detail, response.status);
    } catch {
      // Keep the HTTP status message when the server does not return JSON.
    }
    throw new ApiError(message, response.status);
  }

  if (response.status === 204) {
    return undefined as T;
  }
  return (await response.json()) as T;
}

export function login(email: string, password: string) {
  return request<CustomerSession>("customer-auth/login", {
    method: "POST",
    body: { email, password },
  });
}

export function registerCustomer(input: {
  name: string;
  email: string;
  password: string;
  phone?: string;
}) {
  return request<CustomerSession>("customer-auth/register", {
    method: "POST",
    body: input,
  });
}

export function logout(token: string) {
  return request<void>("customer-auth/logout", { token, method: "POST" });
}

export function listProducts(
  filters: {
    query?: string;
    category?: string;
    minPrice?: string;
    maxPrice?: string;
    limit?: number;
    offset?: number;
  } = {},
) {
  const search = new URLSearchParams({
    limit: String(filters.limit ?? 50),
  });
  if (filters.offset !== undefined && filters.offset > 0) {
    search.set("offset", String(filters.offset));
  }
  if (filters.query?.trim()) search.set("q", filters.query.trim());
  if (filters.category?.trim()) {
    search.set("category", filters.category.trim());
  }
  if (filters.minPrice?.trim()) {
    search.set("min_price", filters.minPrice.trim());
  }
  if (filters.maxPrice?.trim()) {
    search.set("max_price", filters.maxPrice.trim());
  }
  return request<Product[]>(`products?${search.toString()}`);
}

export function shoppingChat(query: string) {
  return request<ShoppingChatResponse>("shopping/chat", {
    method: "POST",
    body: { query },
  });
}

export function getCart(token: string) {
  return request<Cart>("cart", { token });
}

export function addCartItem(token: string, productId: string) {
  return request<Cart>("cart/items", {
    token,
    method: "POST",
    body: { product_id: productId, quantity: 1 },
  });
}

export function updateCartItem(
  token: string,
  productId: string,
  quantity: number,
) {
  return request<Cart>(`cart/items/${productId}`, {
    token,
    method: "PATCH",
    body: { quantity },
  });
}

export function removeCartItem(token: string, productId: string) {
  return request<void>(`cart/items/${productId}`, {
    token,
    method: "DELETE",
  });
}

export function createOrder(token: string, idempotencyKey: string) {
  return request<CustomerOrder>("orders", {
    token,
    method: "POST",
    idempotencyKey,
  });
}

export function listOrders(token: string) {
  return request<CustomerOrder[]>("orders", { token });
}

export function getOrder(token: string, orderId: string) {
  return request<CustomerOrder>(`orders/${orderId}`, { token });
}

export function cancelOrder(token: string, orderId: string) {
  return request<CustomerOrder>(`orders/${orderId}/cancel`, {
    token,
    method: "POST",
  });
}

export function startPayment(
  token: string,
  orderId: string,
  idempotencyKey: string,
) {
  return request<PaymentAttempt>(`orders/${orderId}/payments`, {
    token,
    method: "POST",
    idempotencyKey,
  });
}

export function verifyPayment(
  token: string,
  input: {
    attempt_id: string;
    razorpay_order_id: string;
    razorpay_payment_id: string;
    razorpay_signature: string;
  },
) {
  return request<PaymentVerification>("payments/verify", {
    token,
    method: "POST",
    body: input,
  });
}

export function reconcilePayment(token: string, orderId: string) {
  return request<PaymentReconciliation>(`orders/${orderId}/payments/reconcile`, {
    token,
    method: "POST",
  });
}

export function getPaymentRecovery(token: string, orderId: string) {
  return request<PaymentRecovery>(`orders/${orderId}/payment-recovery`, {
    token,
  });
}

export function submitDemoPayment(
  token: string,
  orderId: string,
  paymentMethod: DemoPaymentMethod,
  idempotencyKey: string,
) {
  return request<DemoPaymentResult>(`orders/${orderId}/demo-payment`, {
    token,
    method: "POST",
    idempotencyKey,
    body: { payment_method: paymentMethod },
  });
}

export interface ProductComparisonItem {
  id: string;
  sku: string;
  name: string;
  description: string | null;
  price: string;
  category: string;
  stock_quantity: number;
  in_stock: boolean;
  image_url: string | null;
  currency: string;
  specifications: Record<string, string>;
}

export interface ComparisonRow {
  key: string;
  label: string;
  values: Record<string, string>;
}

export interface ProductCompareResponse {
  products: ProductComparisonItem[];
  comparison_rows: ComparisonRow[];
  summary: string;
  trade_offs: string[];
  source: "gemini" | "deterministic";
}

export function compareProducts(productIds: string[], focus?: string) {
  return request<ProductCompareResponse>("shopping/compare", {
    method: "POST",
    body: {
      product_ids: productIds,
      ...(focus?.trim() ? { focus: focus.trim() } : {}),
    },
  });
}
