"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type { ComponentProps } from "react";
import { canLeave, isLeaveGuarded } from "@/lib/navigation-guard";

/** `next/link` that asks the page before leaving it when the page holds unsaved work. */
export function AppLink({
  href,
  ...props
}: Omit<ComponentProps<typeof Link>, "href"> & { href: string }) {
  const router = useRouter();
  return (
    <Link
      {...props}
      href={href}
      onNavigate={(event) => {
        if (!isLeaveGuarded()) return;
        event.preventDefault();
        void canLeave().then((leave) => {
          if (leave) router.push(href);
        });
      }}
    />
  );
}
