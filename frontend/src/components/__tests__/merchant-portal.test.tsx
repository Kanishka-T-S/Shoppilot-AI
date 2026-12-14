import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import MerchantPortal from "@/components/merchant-portal";
import type { MerchantAnalytics } from "@/lib/merchant-api";
import type { CustomerOrder, Product } from "@/lib/shop-api";

const sampleAnalytics: MerchantAnalytics = {
  total_products: 1,
  total_orders: 2,
  pending_orders: 1,
  completed_orders: 1,
  eligible_paid_revenue: "1000.00",
  demo_paid_orders: 1,
  demo_revenue: "2000.00",
  currency: "INR",
};

const sampleProduct: Product = {
  id: "prod-m1",
  name: "Merchant Laptop",
  description: "Workstation",
  price: "45000.00",
  category: "Laptops",
  stock_quantity: 5,
  currency: "INR",
  image_url: null,
  merchant_id: "merch-1",
};

const sampleOrders: CustomerOrder[] = [
  {
    id: "ord-m1",
    order_number: "SP-MERCH-001",
    status: "processing",
    payment_status: "paid",
    paid_at: "2026-12-14T15:00:00Z",
    payment_attention_required: false,
    currency: "INR",
    subtotal: "45000.00",
    total: "45000.00",
    idempotency_key: "key-m1",
    created_at: "2026-12-14T14:55:00Z",
    updated_at: "2026-12-14T15:00:00Z",
    items: [
      {
        product_id: "prod-m1",
        product_name: "Merchant Laptop",
        quantity: 1,
        unit_price: "45000.00",
      },
    ],
  },
];

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("MerchantPortal", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  it("supports merchant login, analytics display, product CRUD, and order status updates", async () => {
    const user = userEvent.setup();
    let products = [sampleProduct];
    let orders = [...sampleOrders];

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = init?.method ?? "GET";

        if (url === "/backend-api/auth/login" && method === "POST") {
          return jsonResponse({
            access_token: "merch-tok-1",
            expires_at: "2026-12-15T00:00:00Z",
            merchant_id: "merch-1",
          });
        }
        if (url === "/backend-api/merchant/analytics") {
          return jsonResponse(sampleAnalytics);
        }
        if (url.startsWith("/backend-api/merchant/products")) {
          return jsonResponse(products);
        }
        if (url === "/backend-api/merchant/orders") {
          return jsonResponse(orders);
        }
        if (url === "/backend-api/products" && method === "POST") {
          const payload = JSON.parse(String(init?.body ?? "{}"));
          const added: Product = {
            id: "prod-m2",
            name: payload.name ?? "Pro Laptop 14",
            description: payload.description ?? null,
            price: payload.price ?? "1200.00",
            category: payload.category ?? "Laptop",
            stock_quantity: payload.stock_quantity ?? 12,
            currency: "INR",
            image_url: null,
            merchant_id: "merch-1",
            specifications: payload.specifications ?? null,
          };
          expect(added.specifications).toEqual({
            Processor: "Core Ultra 7",
            RAM: "16 GB",
          });
          products = [added, ...products];
          return jsonResponse(added, 201);
        }
        if (url === "/backend-api/products/prod-m1" && method === "PATCH") {
          products = products.map((p) =>
            p.id === "prod-m1"
              ? { ...p, price: "43000.00", stock_quantity: 9 }
              : p,
          );
          return jsonResponse(products.find((p) => p.id === "prod-m1"));
        }
        if (url === "/backend-api/products/prod-m2" && method === "DELETE") {
          products = products.filter((p) => p.id !== "prod-m2");
          return new Response(null, { status: 204 });
        }
        if (
          url === "/backend-api/merchant/orders/ord-m1/status" &&
          method === "PATCH"
        ) {
          orders = [{ ...orders[0], status: "shipped" }];
          return jsonResponse(orders[0]);
        }
        return jsonResponse({});
      }),
    );

    render(<MerchantPortal />);

    await user.type(await screen.findByLabelText("Email"), "seller@example.com");
    await user.type(screen.getByLabelText("Password"), "MerchantPass123!");
    await user.click(screen.getByRole("button", { name: "Sign in" }));

    const analyticsSection = await screen.findByRole("region", {
      name: "Merchant analytics",
    });
    expect(analyticsSection).toHaveTextContent("₹1,000");
    expect(analyticsSection).toHaveTextContent(/DEMO · Simulated revenue/i);
    expect(analyticsSection).toHaveTextContent("₹2,000");

    // Add product with category-specific specs
    await user.type(
      screen.getByLabelText("New product name"),
      "Pro Laptop 14",
    );
    await user.type(
      screen.getByLabelText("New product category"),
      "Laptop",
    );
    await user.type(
      screen.getByLabelText("New product spec Processor"),
      "Core Ultra 7",
    );
    await user.type(
      screen.getByLabelText("New product spec RAM"),
      "16 GB",
    );
    await user.type(screen.getByLabelText("New product price"), "1200");
    await user.clear(screen.getByLabelText("New product stock"));
    await user.type(screen.getByLabelText("New product stock"), "12");
    await user.click(screen.getByRole("button", { name: "Add product" }));

    expect(await screen.findByText("Product added.")).toBeInTheDocument();
    expect(screen.getByText("Pro Laptop 14")).toBeInTheDocument();

    // Edit Merchant Laptop price/stock
    const editButtons = screen.getAllByRole("button", { name: "Edit" });
    await user.click(editButtons[1]);
    await user.clear(screen.getByLabelText("Edit product price"));
    await user.type(screen.getByLabelText("Edit product price"), "43000");
    await user.clear(screen.getByLabelText("Edit product stock"));
    await user.type(screen.getByLabelText("Edit product stock"), "9");
    await user.click(screen.getByRole("button", { name: "Save changes" }));
    expect(await screen.findByText("Product updated.")).toBeInTheDocument();

    // Delete Wireless Mouse
    const deleteButtons = screen.getAllByRole("button", { name: "Delete" });
    await user.click(deleteButtons[0]);
    expect(await screen.findByText("Product deleted.")).toBeInTheDocument();

    // Update order status processing -> shipped
    await user.click(screen.getByRole("button", { name: "Mark shipped" }));
    expect(
      await screen.findByText("Order SP-MERCH-001 updated to shipped."),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("main")).getByRole("button", {
        name: "Mark delivered",
      }),
    ).toBeInTheDocument();
  });
});
