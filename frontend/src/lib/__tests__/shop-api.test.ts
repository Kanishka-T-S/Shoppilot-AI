import { afterEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  cancelOrder,
  listProducts,
  reconcilePayment,
  shoppingChat,
} from "@/lib/shop-api";

describe("shop-api client", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("extracts object detail.message on 503 responses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            detail: {
              status: "unavailable",
              message: "The product catalogue is temporarily unavailable.",
            },
          }),
          { status: 503, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    await expect(shoppingChat("Find a laptop")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      message: "The product catalogue is temporarily unavailable.",
    } satisfies Partial<ApiError>);
  });

  it("passes limit, offset, and filter params when listing products", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    await listProducts({
      query: "laptop",
      category: "Laptops",
      minPrice: "10000",
      maxPrice: "60000",
      limit: 13,
      offset: 12,
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const calledUrl = fetchMock.mock.calls[0]?.[0] as string;
    expect(calledUrl).toContain("/backend-api/products?");
    const params = new URLSearchParams(calledUrl.split("?")[1]);
    expect(params.get("limit")).toBe("13");
    expect(params.get("offset")).toBe("12");
    expect(params.get("q")).toBe("laptop");
    expect(params.get("category")).toBe("Laptops");
    expect(params.get("min_price")).toBe("10000");
    expect(params.get("max_price")).toBe("60000");
  });

  it("calls customer order cancel and reconcile endpoints with bearer token", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: "ord-1", status: "cancelled" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            outcome: "already_linked",
            attempt_id: "att-1",
            order_id: "ord-1",
            attempt_status: "pending",
            razorpay_order_id: null,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    await cancelOrder("token-abc", "ord-1");
    await reconcilePayment("token-abc", "ord-1");

    expect(fetchMock.mock.calls[0]?.[0]).toBe("/backend-api/orders/ord-1/cancel");
    expect(fetchMock.mock.calls[0]?.[1]?.method).toBe("POST");
    expect(fetchMock.mock.calls[1]?.[0]).toBe(
      "/backend-api/orders/ord-1/payments/reconcile",
    );
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe("POST");
  });
});
