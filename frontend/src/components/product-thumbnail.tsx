"use client";

import { useState } from "react";

export function safeImageUrl(value: string | null | undefined): string | null {
  if (!value) return null;
  try {
    const parsed = new URL(value.trim());
    if (parsed.protocol === "https:" || parsed.protocol === "http:") {
      return parsed.toString();
    }
    return null;
  } catch {
    return null;
  }
}

export function ProductThumbnail({
  name,
  category,
  imageUrl,
  compact = false,
}: {
  name: string;
  category: string;
  imageUrl: string | null;
  compact?: boolean;
}) {
  const [failed, setFailed] = useState(false);
  const validUrl = safeImageUrl(imageUrl);
  const heightClass = compact ? "h-20" : "h-28";

  if (validUrl && !failed) {
    return (
      <div
        className={`mb-3 flex ${heightClass} items-center justify-center overflow-hidden rounded-xl bg-slate-100`}
      >
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img
          src={validUrl}
          alt={name}
          onError={() => setFailed(true)}
          className="h-full w-full object-cover"
        />
      </div>
    );
  }

  return (
    <div
      className={`mb-3 flex ${heightClass} items-center justify-center rounded-xl bg-indigo-50 text-4xl font-black text-indigo-200`}
    >
      {(category || name || "S").slice(0, 1).toUpperCase()}
    </div>
  );
}
