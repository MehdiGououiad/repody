"use client";

import { createContext, type ReactNode, use } from "react";

type PublicBrand = { name: string; logoUrl: string | null };

const BrandContext = createContext<PublicBrand>({ name: "Repody", logoUrl: null });

export function BrandProvider({ brand, children }: { brand: PublicBrand; children: ReactNode }) {
  return <BrandContext value={brand}>{children}</BrandContext>;
}

/** The product name and logo of this deployment's brand. */
export function useBrand(): PublicBrand {
  return use(BrandContext);
}
