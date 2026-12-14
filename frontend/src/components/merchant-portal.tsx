"use client";

import Link from "next/link";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ProductThumbnail } from "@/components/product-thumbnail";
import {
  MerchantAnalytics,
  MerchantOrderStatus,
  createMerchantProduct,
  deleteMerchantProduct,
  getMerchantAnalytics,
  listMerchantOrders,
  listMerchantProducts,
  merchantLogin,
  merchantLogout,
  merchantRegister,
  updateMerchantOrderStatus,
  updateMerchantProduct,
} from "@/lib/merchant-api";
import { ApiError, CustomerOrder, Product } from "@/lib/shop-api";

const MERCHANT_TOKEN_KEY = "shoppilot.merchant.access-token";
const MERCHANT_EMAIL_KEY = "shoppilot.merchant.email";
const MERCHANT_ID_KEY = "shoppilot.merchant.id";

const CATEGORY_SPEC_SUGGESTIONS: Record<string, readonly string[]> = {
  laptop: ["Processor", "RAM", "Storage", "Display", "Graphics", "Battery"],
  laptops: ["Processor", "RAM", "Storage", "Display", "Graphics", "Battery"],
  mobile: ["Processor", "RAM", "Storage", "Display", "Battery", "Camera"],
  mobiles: ["Processor", "RAM", "Storage", "Display", "Battery", "Camera"],
  smartphone: ["Processor", "RAM", "Storage", "Display", "Battery", "Camera"],
  smartphones: ["Processor", "RAM", "Storage", "Display", "Battery", "Camera"],
  furniture: ["Material", "Dimensions", "Weight", "Colour"],
};

function suggestedSpecKeys(category: string): readonly string[] {
  return CATEGORY_SPEC_SUGGESTIONS[category.trim().toLowerCase()] ?? [];
}

function cleanSpecifications(
  specs: Record<string, string>,
): Record<string, string> | null {
  const cleaned: Record<string, string> = {};
  for (const [key, value] of Object.entries(specs)) {
    const trimmedKey = key.trim();
    const trimmedVal = value.trim();
    if (trimmedKey && trimmedVal) {
      cleaned[trimmedKey] = trimmedVal;
    }
  }
  return Object.keys(cleaned).length > 0 ? cleaned : null;
}

function SpecificationsEditor({
  idPrefix,
  category,
  specs,
  onChange,
}: {
  idPrefix: string;
  category: string;
  specs: Record<string, string>;
  onChange: (next: Record<string, string>) => void;
}) {
  const [customKey, setCustomKey] = useState("");
  const [customValue, setCustomValue] = useState("");

  const suggested = suggestedSpecKeys(category);
  const suggestedFold = new Set(suggested.map((item) => item.toLowerCase()));
  const customKeys = Object.keys(specs).filter(
    (key) => !suggestedFold.has(key.toLowerCase()),
  );

  function setSpecValue(key: string, value: string) {
    const existingKey =
      Object.keys(specs).find((k) => k.toLowerCase() === key.toLowerCase()) ??
      key;
    const next = { ...specs };
    if (value === "") {
      delete next[existingKey];
    } else {
      next[existingKey] = value;
    }
    onChange(next);
  }

  function readSpecValue(key: string): string {
    const existingKey = Object.keys(specs).find(
      (k) => k.toLowerCase() === key.toLowerCase(),
    );
    return existingKey ? (specs[existingKey] ?? "") : "";
  }

  function handleAddCustom() {
    const k = customKey.trim();
    const v = customValue.trim();
    if (!k || !v) return;
    onChange({ ...specs, [k]: v });
    setCustomKey("");
    setCustomValue("");
  }

  return (
    <div className="space-y-2 rounded-xl border border-slate-200 bg-white p-3 sm:col-span-2">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-bold uppercase tracking-wider text-slate-600">
          Specifications (optional)
        </p>
        {suggested.length > 0 && (
          <span className="text-xs text-indigo-700">
            Suggested for {category.trim()}
          </span>
        )}
      </div>

      {suggested.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-2">
          {suggested.map((key) => (
            <input
              key={key}
              aria-label={`${idPrefix} spec ${key}`}
              value={readSpecValue(key)}
              onChange={(event) => setSpecValue(key, event.target.value)}
              placeholder={key}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-indigo-500"
            />
          ))}
        </div>
      )}

      {customKeys.length > 0 && (
        <div className="space-y-1.5">
          {customKeys.map((key) => (
            <div key={key} className="flex items-center gap-2">
              <span className="w-28 shrink-0 truncate text-xs font-semibold text-slate-700">
                {key}
              </span>
              <input
                aria-label={`${idPrefix} custom spec ${key}`}
                value={specs[key] ?? ""}
                onChange={(event) => setSpecValue(key, event.target.value)}
                className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-sm outline-none focus:border-indigo-500"
              />
              <button
                type="button"
                onClick={() => setSpecValue(key, "")}
                className="rounded-lg border border-rose-200 px-2 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50"
              >
                Remove
              </button>
            </div>
          ))}
        </div>
      )}

      <div className="flex flex-wrap gap-2 pt-1">
        <input
          aria-label={`${idPrefix} custom spec name`}
          value={customKey}
          onChange={(event) => setCustomKey(event.target.value)}
          placeholder="Custom spec name (e.g. Warranty)"
          className="min-w-[140px] flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-indigo-500"
        />
        <input
          aria-label={`${idPrefix} custom spec value`}
          value={customValue}
          onChange={(event) => setCustomValue(event.target.value)}
          placeholder="Value (e.g. 2 years)"
          className="min-w-[140px] flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs outline-none focus:border-indigo-500"
        />
        <button
          type="button"
          onClick={handleAddCustom}
          disabled={!customKey.trim() || !customValue.trim()}
          className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1 text-xs font-semibold text-indigo-700 hover:bg-indigo-100 disabled:opacity-50"
        >
          Add spec
        </button>
      </div>
    </div>
  );
}

type AuthMode = "login" | "register";
type Feedback = { tone: "success" | "error" | "info"; message: string };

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

export default function MerchantPortal() {
  const [hydrated, setHydrated] = useState(false);
  const [authToken, setAuthToken] = useState<string | null>(null);
  const [merchantId, setMerchantId] = useState<string | null>(null);
  const [email, setEmail] = useState("");
  const [authMode, setAuthMode] = useState<AuthMode>("login");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");

  const [analytics, setAnalytics] = useState<MerchantAnalytics | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [orders, setOrders] = useState<CustomerOrder[]>([]);
  const [expandedOrderId, setExpandedOrderId] = useState<string | null>(null);

  const [newName, setNewName] = useState("");
  const [newCategory, setNewCategory] = useState("");
  const [newPrice, setNewPrice] = useState("");
  const [newStock, setNewStock] = useState("1");
  const [newSku, setNewSku] = useState("");
  const [newImageUrl, setNewImageUrl] = useState("");
  const [newDescription, setNewDescription] = useState("");
  const [newSpecs, setNewSpecs] = useState<Record<string, string>>({});

  const [editingProductId, setEditingProductId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editCategory, setEditCategory] = useState("");
  const [editPrice, setEditPrice] = useState("");
  const [editStock, setEditStock] = useState("0");
  const [editImageUrl, setEditImageUrl] = useState("");
  const [editDescription, setEditDescription] = useState("");
  const [editSpecs, setEditSpecs] = useState<Record<string, string>>({});

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<Feedback | null>(null);

  const authTokenRef = useRef<string | null>(null);

  useEffect(() => {
    authTokenRef.current = authToken;
  }, [authToken]);

  const clearAuthentication = useCallback(() => {
    sessionStorage.removeItem(MERCHANT_TOKEN_KEY);
    sessionStorage.removeItem(MERCHANT_EMAIL_KEY);
    sessionStorage.removeItem(MERCHANT_ID_KEY);
    authTokenRef.current = null;
    setAuthToken(null);
    setMerchantId(null);
    setEmail("");
    setName("");
    setPassword("");
    setAnalytics(null);
    setProducts([]);
    setOrders([]);
    setExpandedOrderId(null);
    setEditingProductId(null);
  }, []);

  const handleAuthFailure = useCallback(
    (error: unknown): boolean => {
      if (error instanceof ApiError && error.status === 401) {
        clearAuthentication();
        setBusyAction(null);
        setFeedback({
          tone: "error",
          message:
            "Your merchant session has expired or was signed out. Please sign in again.",
        });
        return true;
      }
      return false;
    },
    [clearAuthentication],
  );

  const loadDashboardData = useCallback(async (token: string) => {
    const [nextAnalytics, nextProducts, nextOrders] = await Promise.all([
      getMerchantAnalytics(token),
      listMerchantProducts(token),
      listMerchantOrders(token),
    ]);
    if (authTokenRef.current && authTokenRef.current !== token) return;
    setAnalytics(nextAnalytics);
    setProducts(nextProducts);
    setOrders(nextOrders);
  }, []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      const savedToken = sessionStorage.getItem(MERCHANT_TOKEN_KEY);
      const savedEmail = sessionStorage.getItem(MERCHANT_EMAIL_KEY) ?? "";
      const savedMerchantId = sessionStorage.getItem(MERCHANT_ID_KEY);

      if (savedToken && savedMerchantId) {
        try {
          authTokenRef.current = savedToken;
          await loadDashboardData(savedToken);
          if (cancelled) return;
          setAuthToken(savedToken);
          setMerchantId(savedMerchantId);
          setEmail(savedEmail);
        } catch (error) {
          if (cancelled) return;
          authTokenRef.current = null;
          if (error instanceof ApiError && error.status === 401) {
            sessionStorage.removeItem(MERCHANT_TOKEN_KEY);
            sessionStorage.removeItem(MERCHANT_EMAIL_KEY);
            sessionStorage.removeItem(MERCHANT_ID_KEY);
            setFeedback({
              tone: "error",
              message:
                "Your merchant session has expired or was signed out. Please sign in again.",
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
  }, [loadDashboardData]);

  async function handleAuthentication(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusyAction("auth");
    setFeedback(null);
    try {
      const normalizedEmail = email.trim();
      const session =
        authMode === "login"
          ? await merchantLogin(normalizedEmail, password)
          : await merchantRegister({
              name: name.trim(),
              email: normalizedEmail,
              password,
            });
      sessionStorage.setItem(MERCHANT_TOKEN_KEY, session.access_token);
      sessionStorage.setItem(MERCHANT_EMAIL_KEY, normalizedEmail);
      sessionStorage.setItem(MERCHANT_ID_KEY, session.merchant_id);
      authTokenRef.current = session.access_token;
      setAuthToken(session.access_token);
      setMerchantId(session.merchant_id);
      setEmail(normalizedEmail);
      setPassword("");
      setName("");
      await loadDashboardData(session.access_token);
      setFeedback({ tone: "success", message: "Signed in to Merchant Portal." });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleLogout() {
    if (authToken) {
      try {
        await merchantLogout(authToken);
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
    setFeedback({ tone: "info", message: "Signed out of Merchant Portal." });
  }

  async function handleRefreshDashboard() {
    if (!authToken) return;
    setBusyAction("refresh");
    setFeedback(null);
    try {
      await loadDashboardData(authToken);
      setFeedback({ tone: "info", message: "Dashboard refreshed." });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleCreateProduct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!authToken || !merchantId) return;
    setBusyAction("create-product");
    setFeedback(null);
    try {
      await createMerchantProduct(authToken, {
        merchant_id: merchantId,
        name: newName.trim(),
        category: newCategory.trim(),
        price: newPrice.trim(),
        stock_quantity: Number(newStock),
        sku: newSku.trim() || undefined,
        image_url: newImageUrl.trim() || undefined,
        description: newDescription.trim() || undefined,
        specifications: cleanSpecifications(newSpecs),
      });
      setNewName("");
      setNewCategory("");
      setNewPrice("");
      setNewStock("1");
      setNewSku("");
      setNewImageUrl("");
      setNewDescription("");
      setNewSpecs({});
      await loadDashboardData(authToken);
      setFeedback({ tone: "success", message: "Product added." });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  function startEditingProduct(product: Product) {
    setEditingProductId(product.id);
    setEditName(product.name);
    setEditCategory(product.category);
    setEditPrice(product.price);
    setEditStock(String(product.stock_quantity));
    setEditImageUrl(product.image_url ?? "");
    setEditDescription(product.description ?? "");
    setEditSpecs(product.specifications ? { ...product.specifications } : {});
  }

  async function handleSaveProduct(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!authToken || !editingProductId) return;
    setBusyAction(`edit-${editingProductId}`);
    setFeedback(null);
    try {
      await updateMerchantProduct(authToken, editingProductId, {
        name: editName.trim(),
        category: editCategory.trim(),
        price: editPrice.trim(),
        stock_quantity: Number(editStock),
        image_url: editImageUrl.trim() || null,
        description: editDescription.trim() || null,
        specifications: cleanSpecifications(editSpecs),
      });
      setEditingProductId(null);
      await loadDashboardData(authToken);
      setFeedback({ tone: "success", message: "Product updated." });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleDeleteProduct(productId: string) {
    if (!authToken) return;
    setBusyAction(`delete-${productId}`);
    setFeedback(null);
    try {
      await deleteMerchantProduct(authToken, productId);
      if (editingProductId === productId) {
        setEditingProductId(null);
      }
      await loadDashboardData(authToken);
      setFeedback({ tone: "info", message: "Product deleted." });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  async function handleOrderStatusUpdate(
    orderId: string,
    status: MerchantOrderStatus,
  ) {
    if (!authToken) return;
    setBusyAction(`order-${orderId}`);
    setFeedback(null);
    try {
      const updated = await updateMerchantOrderStatus(
        authToken,
        orderId,
        status,
      );
      await loadDashboardData(authToken);
      setFeedback({
        tone: "success",
        message: `Order ${updated.order_number} updated to ${updated.status}.`,
      });
    } catch (error) {
      if (!handleAuthFailure(error)) {
        setFeedback({ tone: "error", message: messageFrom(error) });
      }
    } finally {
      setBusyAction(null);
    }
  }

  if (!hydrated) {
    return (
      <main className="grid min-h-screen place-items-center bg-[#f7f8fa] text-slate-700">
        <p>Loading Merchant Portal…</p>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-[#f7f8fa] text-slate-900">
      <header className="border-b border-slate-200 bg-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-5 py-4 sm:px-8 sm:py-5">
          <div className="flex items-center gap-4">
            <Link
              href="/merchant"
              className="text-xl font-black tracking-tight text-indigo-700"
            >
              ShopPilot<span className="text-slate-900"> Merchant</span>
            </Link>
            <Link
              href="/"
              className="rounded-full border border-slate-200 px-3 py-1 text-xs font-semibold text-slate-600 hover:bg-slate-50"
            >
              Customer storefront
            </Link>
          </div>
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
            <span className="text-sm font-medium text-slate-500">
              Merchant operations
            </span>
          )}
        </div>
      </header>

      <div className="mx-auto max-w-7xl px-5 py-8 sm:px-8 sm:py-10">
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

        {!authToken ? (
          <section className="mx-auto grid max-w-4xl overflow-hidden rounded-3xl bg-white shadow-sm md:grid-cols-2">
            <div className="bg-slate-900 p-8 text-white sm:p-10">
              <p className="text-sm font-bold uppercase tracking-widest text-indigo-300">
                Merchant Portal
              </p>
              <h1 className="mt-4 text-3xl font-bold">
                Manage your catalogue, stock, and orders.
              </h1>
              <p className="mt-4 leading-7 text-slate-300">
                All products, orders, and analytics are scoped strictly to your
                authenticated merchant account.
              </p>
            </div>
            <form
              onSubmit={handleAuthentication}
              className="space-y-4 p-8 sm:p-10"
            >
              <div>
                <h2 className="text-2xl font-bold">
                  {authMode === "login"
                    ? "Merchant sign in"
                    : "Register merchant"}
                </h2>
                <p className="mt-1 text-sm text-slate-500">
                  {authMode === "login"
                    ? "Use your ShopPilot merchant account."
                    : "Create a merchant account to list products."}
                </p>
              </div>
              {authMode === "register" && (
                <label className="block text-sm font-semibold">
                  Business name
                  <input
                    required
                    maxLength={200}
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    className="mt-1.5 w-full rounded-xl border border-slate-300 px-3 py-2.5 font-normal outline-none focus:border-indigo-500 focus:ring-2 focus:ring-indigo-100"
                  />
                </label>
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
              </label>
              <button
                type="submit"
                disabled={busyAction === "auth"}
                className="w-full rounded-xl bg-indigo-700 px-4 py-3 font-bold text-white hover:bg-indigo-800 disabled:opacity-60"
              >
                {busyAction === "auth"
                  ? "Please wait…"
                  : authMode === "login"
                    ? "Sign in"
                    : "Create merchant account"}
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
                  ? "New merchant? Register an account"
                  : "Already registered? Sign in"}
              </button>
            </form>
          </section>
        ) : (
          <div className="space-y-8">
            <section className="flex flex-wrap items-center justify-between gap-4">
              <div>
                <p className="text-xs font-bold uppercase tracking-widest text-indigo-700">
                  Overview
                </p>
                <h1 className="mt-1 text-3xl font-black tracking-tight">
                  Merchant Dashboard
                </h1>
              </div>
              <button
                type="button"
                onClick={() => void handleRefreshDashboard()}
                disabled={busyAction !== null}
                className="rounded-xl border border-slate-300 bg-white px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {busyAction === "refresh" ? "Refreshing…" : "Refresh dashboard"}
              </button>
            </section>

            {analytics && (
              <section
                aria-label="Merchant analytics"
                className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6"
              >
                <div className="rounded-2xl bg-white p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Total products
                  </p>
                  <p className="mt-2 text-2xl font-extrabold">
                    {analytics.total_products}
                  </p>
                </div>
                <div className="rounded-2xl bg-white p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Total orders
                  </p>
                  <p className="mt-2 text-2xl font-extrabold">
                    {analytics.total_orders}
                  </p>
                </div>
                <div className="rounded-2xl bg-white p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Pending orders
                  </p>
                  <p className="mt-2 text-2xl font-extrabold text-amber-700">
                    {analytics.pending_orders}
                  </p>
                </div>
                <div className="rounded-2xl bg-white p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Completed orders
                  </p>
                  <p className="mt-2 text-2xl font-extrabold text-emerald-700">
                    {analytics.completed_orders}
                  </p>
                </div>
                <div className="rounded-2xl bg-white p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-slate-500">
                    Eligible paid revenue
                  </p>
                  <p className="mt-2 text-2xl font-extrabold text-indigo-700">
                    {money(analytics.eligible_paid_revenue, analytics.currency)}
                  </p>
                  <p className="mt-1 text-xs text-slate-500">
                    Excludes unpaid, cancelled &amp; demo
                  </p>
                </div>
                <div className="rounded-2xl border border-amber-200 bg-amber-50 p-5 shadow-sm">
                  <p className="text-xs font-semibold uppercase text-amber-900">
                    DEMO · Simulated revenue
                  </p>
                  <p className="mt-2 text-2xl font-extrabold text-amber-900">
                    {money(analytics.demo_revenue, analytics.currency)}
                  </p>
                  <p className="mt-1 text-xs text-amber-800">
                    {analytics.demo_paid_orders} simulated demo order(s)
                  </p>
                </div>
              </section>
            )}

            <div className="grid gap-8 lg:grid-cols-[1.15fr_0.85fr]">
              <section className="space-y-6 rounded-2xl bg-white p-6 shadow-sm">
                <div>
                  <h2 className="text-xl font-bold">Product management</h2>
                  <p className="mt-1 text-sm text-slate-500">
                    Add, update stock and price, or remove products in your
                    catalogue.
                  </p>
                </div>

                <form
                  onSubmit={handleCreateProduct}
                  className="grid gap-3 rounded-xl border border-slate-200 bg-slate-50 p-4 sm:grid-cols-2"
                >
                  <input
                    aria-label="New product name"
                    required
                    maxLength={200}
                    value={newName}
                    onChange={(event) => setNewName(event.target.value)}
                    placeholder="Product name"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product category"
                    required
                    maxLength={100}
                    value={newCategory}
                    onChange={(event) => setNewCategory(event.target.value)}
                    placeholder="Category"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product price"
                    type="number"
                    min="0"
                    step="0.01"
                    required
                    value={newPrice}
                    onChange={(event) => setNewPrice(event.target.value)}
                    placeholder="Price (INR)"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product stock"
                    type="number"
                    min="0"
                    step="1"
                    required
                    value={newStock}
                    onChange={(event) => setNewStock(event.target.value)}
                    placeholder="Stock quantity"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product SKU"
                    maxLength={100}
                    value={newSku}
                    onChange={(event) => setNewSku(event.target.value)}
                    placeholder="SKU (optional)"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product image URL"
                    type="url"
                    maxLength={2048}
                    value={newImageUrl}
                    onChange={(event) => setNewImageUrl(event.target.value)}
                    placeholder="Image URL (optional)"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500"
                  />
                  <input
                    aria-label="New product description"
                    value={newDescription}
                    onChange={(event) => setNewDescription(event.target.value)}
                    placeholder="Description (optional)"
                    className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-indigo-500 sm:col-span-2"
                  />
                  <SpecificationsEditor
                    idPrefix="New product"
                    category={newCategory}
                    specs={newSpecs}
                    onChange={setNewSpecs}
                  />
                  <button
                    type="submit"
                    disabled={busyAction !== null}
                    className="rounded-xl bg-indigo-700 px-4 py-2.5 text-sm font-bold text-white hover:bg-indigo-800 disabled:opacity-50 sm:col-span-2"
                  >
                    {busyAction === "create-product"
                      ? "Adding product…"
                      : "Add product"}
                  </button>
                </form>

                {products.length === 0 ? (
                  <p className="py-6 text-center text-sm text-slate-500">
                    No products yet. Add your first product above.
                  </p>
                ) : (
                  <ul className="divide-y divide-slate-100">
                    {products.map((product) => {
                      const isEditing = editingProductId === product.id;
                      return (
                        <li key={product.id} className="py-4">
                          {isEditing ? (
                            <form
                              onSubmit={handleSaveProduct}
                              className="grid gap-2.5 rounded-xl border border-indigo-200 bg-indigo-50 p-3 sm:grid-cols-2"
                            >
                              <input
                                aria-label="Edit product name"
                                required
                                value={editName}
                                onChange={(e) => setEditName(e.target.value)}
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                              />
                              <input
                                aria-label="Edit product category"
                                required
                                value={editCategory}
                                onChange={(e) =>
                                  setEditCategory(e.target.value)
                                }
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                              />
                              <input
                                aria-label="Edit product price"
                                type="number"
                                min="0"
                                step="0.01"
                                required
                                value={editPrice}
                                onChange={(e) => setEditPrice(e.target.value)}
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                              />
                              <input
                                aria-label="Edit product stock"
                                type="number"
                                min="0"
                                step="1"
                                required
                                value={editStock}
                                onChange={(e) => setEditStock(e.target.value)}
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm"
                              />
                              <input
                                aria-label="Edit product image URL"
                                type="url"
                                value={editImageUrl}
                                onChange={(e) =>
                                  setEditImageUrl(e.target.value)
                                }
                                placeholder="Image URL"
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm sm:col-span-2"
                              />
                              <input
                                aria-label="Edit product description"
                                value={editDescription}
                                onChange={(e) =>
                                  setEditDescription(e.target.value)
                                }
                                placeholder="Description"
                                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm sm:col-span-2"
                              />
                              <SpecificationsEditor
                                idPrefix="Edit product"
                                category={editCategory}
                                specs={editSpecs}
                                onChange={setEditSpecs}
                              />
                              <div className="flex gap-2 sm:col-span-2">
                                <button
                                  type="submit"
                                  disabled={busyAction !== null}
                                  className="rounded-lg bg-indigo-700 px-3 py-1.5 text-xs font-bold text-white hover:bg-indigo-800 disabled:opacity-50"
                                >
                                  Save changes
                                </button>
                                <button
                                  type="button"
                                  onClick={() => setEditingProductId(null)}
                                  className="rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-700"
                                >
                                  Cancel
                                </button>
                              </div>
                            </form>
                          ) : (
                            <div className="flex items-start justify-between gap-4">
                              <div className="flex min-w-0 items-start gap-3">
                                <div className="w-16 shrink-0">
                                  <ProductThumbnail
                                    name={product.name}
                                    category={product.category}
                                    imageUrl={product.image_url}
                                    compact
                                  />
                                </div>
                                <div className="min-w-0">
                                  <p className="text-xs font-bold uppercase tracking-wider text-indigo-700">
                                    {product.category}
                                  </p>
                                  <h3 className="font-bold">{product.name}</h3>
                                  <p className="text-sm text-slate-600">
                                    {money(product.price, product.currency)} ·{" "}
                                    {product.stock_quantity} in stock
                                  </p>
                                  {product.specifications &&
                                    Object.keys(product.specifications).length >
                                      0 && (
                                      <p className="mt-1 truncate text-xs text-slate-500">
                                        {Object.entries(product.specifications)
                                          .slice(0, 3)
                                          .map(([k, v]) => `${k}: ${v}`)
                                          .join(" · ")}
                                      </p>
                                    )}
                                </div>
                              </div>
                              <div className="flex shrink-0 gap-2">
                                <button
                                  type="button"
                                  onClick={() => startEditingProduct(product)}
                                  disabled={busyAction !== null}
                                  className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                                >
                                  Edit
                                </button>
                                <button
                                  type="button"
                                  onClick={() =>
                                    void handleDeleteProduct(product.id)
                                  }
                                  disabled={busyAction !== null}
                                  className="rounded-lg border border-rose-200 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                                >
                                  Delete
                                </button>
                              </div>
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                )}
              </section>

              <section className="space-y-4 rounded-2xl bg-white p-6 shadow-sm">
                <div>
                  <h2 className="text-xl font-bold">Order management</h2>
                  <p className="mt-1 text-sm text-slate-500">
                    Fulfill paid orders and track payment states.
                  </p>
                </div>
                {orders.length === 0 ? (
                  <p className="py-6 text-center text-sm text-slate-500">
                    No customer orders yet.
                  </p>
                ) : (
                  <ul className="divide-y divide-slate-100">
                    {orders.map((order) => {
                      const isExpanded = expandedOrderId === order.id;
                      return (
                        <li key={order.id} className="py-4 text-sm">
                          <div className="flex items-start justify-between gap-2">
                            <div>
                              <p className="font-bold">{order.order_number}</p>
                              <p className="mt-0.5 text-xs text-slate-500">
                                {new Date(
                                  order.created_at,
                                ).toLocaleDateString()}{" "}
                                · {money(order.total, order.currency)} ·{" "}
                                {order.status} · payment {order.payment_status}
                              </p>
                              {order.payment_attention_required && (
                                <p className="mt-0.5 text-xs font-semibold text-amber-800">
                                  Attention required
                                </p>
                              )}
                            </div>
                            <div className="flex flex-wrap gap-1.5">
                              {order.status === "pending" && (
                                <>
                                  <button
                                    type="button"
                                    disabled={
                                      busyAction !== null ||
                                      order.payment_status !== "paid"
                                    }
                                    onClick={() =>
                                      void handleOrderStatusUpdate(
                                        order.id,
                                        "processing",
                                      )
                                    }
                                    className="rounded-lg bg-indigo-700 px-2.5 py-1 text-xs font-semibold text-white hover:bg-indigo-800 disabled:cursor-not-allowed disabled:opacity-50"
                                  >
                                    Mark processing
                                  </button>
                                  <button
                                    type="button"
                                    disabled={busyAction !== null}
                                    onClick={() =>
                                      void handleOrderStatusUpdate(
                                        order.id,
                                        "cancelled",
                                      )
                                    }
                                    className="rounded-lg border border-rose-200 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                                  >
                                    Cancel
                                  </button>
                                </>
                              )}
                              {order.status === "processing" && (
                                <button
                                  type="button"
                                  disabled={busyAction !== null}
                                  onClick={() =>
                                    void handleOrderStatusUpdate(
                                      order.id,
                                      "shipped",
                                    )
                                  }
                                  className="rounded-lg bg-indigo-700 px-2.5 py-1 text-xs font-semibold text-white hover:bg-indigo-800 disabled:opacity-50"
                                >
                                  Mark shipped
                                </button>
                              )}
                              {order.status === "shipped" && (
                                <button
                                  type="button"
                                  disabled={busyAction !== null}
                                  onClick={() =>
                                    void handleOrderStatusUpdate(
                                      order.id,
                                      "delivered",
                                    )
                                  }
                                  className="rounded-lg bg-emerald-700 px-2.5 py-1 text-xs font-semibold text-white hover:bg-emerald-800 disabled:opacity-50"
                                >
                                  Mark delivered
                                </button>
                              )}
                            </div>
                          </div>
                          {order.items.length > 0 && (
                            <div className="mt-2">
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
                                        {money(item.unit_price, order.currency)}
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
                )}
              </section>
            </div>
          </div>
        )}
      </div>
    </main>
  );
}
