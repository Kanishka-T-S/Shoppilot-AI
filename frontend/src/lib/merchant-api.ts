import { CustomerOrder, Product, request } from "@/lib/shop-api";

export interface MerchantSession {
  access_token: string;
  expires_at: string;
  merchant_id: string;
}

export interface MerchantAnalytics {
  total_products: number;
  total_orders: number;
  pending_orders: number;
  completed_orders: number;
  eligible_paid_revenue: string;
  demo_paid_orders: number;
  demo_revenue: string;
  currency: string;
}

export type MerchantOrderStatus =
  | "processing"
  | "shipped"
  | "delivered"
  | "cancelled";

export function merchantLogin(email: string, password: string) {
  return request<MerchantSession>("auth/login", {
    method: "POST",
    body: { email, password },
  });
}

export function merchantRegister(input: {
  name: string;
  email: string;
  password: string;
}) {
  return request<MerchantSession>("auth/register", {
    method: "POST",
    body: input,
  });
}

export function merchantLogout(token: string) {
  return request<void>("auth/logout", { token, method: "POST" });
}

export function getMerchantAnalytics(token: string) {
  return request<MerchantAnalytics>("merchant/analytics", { token });
}

export function listMerchantProducts(token: string) {
  return request<Product[]>("merchant/products?limit=100", { token });
}

export function createMerchantProduct(
  token: string,
  input: {
    merchant_id: string;
    name: string;
    description?: string | null;
    price: string;
    category: string;
    stock_quantity: number;
    image_url?: string | null;
    sku?: string | null;
    specifications?: Record<string, string> | null;
  },
) {
  return request<Product>("products", {
    token,
    method: "POST",
    body: input,
  });
}

export function updateMerchantProduct(
  token: string,
  productId: string,
  patch: {
    name?: string;
    description?: string | null;
    price?: string;
    category?: string;
    stock_quantity?: number;
    image_url?: string | null;
    specifications?: Record<string, string> | null;
  },
) {
  return request<Product>(`products/${productId}`, {
    token,
    method: "PATCH",
    body: patch,
  });
}

export function deleteMerchantProduct(token: string, productId: string) {
  return request<void>(`products/${productId}`, {
    token,
    method: "DELETE",
  });
}

export function listMerchantOrders(token: string) {
  return request<CustomerOrder[]>("merchant/orders", { token });
}

export function updateMerchantOrderStatus(
  token: string,
  orderId: string,
  status: MerchantOrderStatus,
) {
  return request<CustomerOrder>(`merchant/orders/${orderId}/status`, {
    token,
    method: "PATCH",
    body: { status },
  });
}
