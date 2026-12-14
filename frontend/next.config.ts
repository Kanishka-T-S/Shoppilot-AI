import type { NextConfig } from "next";

const isDev = process.env.NODE_ENV !== "production";

const contentSecurityPolicy = [
  "default-src 'self'",
  `script-src 'self' 'unsafe-inline'${isDev ? " 'unsafe-eval'" : ""} https://checkout.razorpay.com`,
  "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data: https:",
  "font-src 'self' data:",
  "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com",
  "frame-src https://api.razorpay.com https://checkout.razorpay.com",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  async rewrites() {
    const backendUrl = (
      process.env.BACKEND_API_URL || "http://127.0.0.1:8000"
    ).replace(/\/+$/, "");

    return [
      {
        source: "/backend-api/auth/:path*",
        destination: `${backendUrl}/auth/:path*`,
      },
      {
        source: "/backend-api/merchant/:path*",
        destination: `${backendUrl}/merchant/:path*`,
      },
      {
        source: "/backend-api/customer-auth/:path*",
        destination: `${backendUrl}/customer-auth/:path*`,
      },
      {
        source: "/backend-api/products",
        destination: `${backendUrl}/products`,
      },
      {
        source: "/backend-api/products/:path*",
        destination: `${backendUrl}/products/:path*`,
      },
      {
        source: "/backend-api/shopping/:path*",
        destination: `${backendUrl}/shopping/:path*`,
      },
      {
        source: "/backend-api/cart",
        destination: `${backendUrl}/cart`,
      },
      {
        source: "/backend-api/cart/:path*",
        destination: `${backendUrl}/cart/:path*`,
      },
      {
        source: "/backend-api/orders",
        destination: `${backendUrl}/orders`,
      },
      {
        source: "/backend-api/orders/:path*",
        destination: `${backendUrl}/orders/:path*`,
      },
      {
        source: "/backend-api/payments/:path*",
        destination: `${backendUrl}/payments/:path*`,
      },
    ];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          {
            key: "Content-Security-Policy",
            value: contentSecurityPolicy,
          },
          {
            key: "X-Content-Type-Options",
            value: "nosniff",
          },
          {
            key: "Referrer-Policy",
            value: "strict-origin-when-cross-origin",
          },
          {
            key: "X-Frame-Options",
            value: "DENY",
          },
        ],
      },
    ];
  },
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
};

export default nextConfig;
