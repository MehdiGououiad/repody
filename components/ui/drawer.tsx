"use client";

import {
  DrawerBackdrop as DrawerBackdropPrimitive,
  DrawerClose,
  DrawerContent as DrawerContentPrimitive,
  DrawerDescription as DrawerDescriptionPrimitive,
  Drawer as DrawerPrimitive,
  DrawerTitle as DrawerTitlePrimitive,
  DrawerTrigger,
} from "@ui-sdk/react/drawer";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";

type DrawerSize = "sm" | "md" | "lg";

// Matches dialog.tsx backdrop color; Drawer drives backdrop opacity on the compositor.
const drawerBackdropClass = "fixed inset-0 z-50 bg-[oklch(0.12_0_0/0.5)] backdrop-blur-[2px]";

const drawerSideWidth: Record<DrawerSize, string> = {
  sm: "data-[side=right]:w-[400px] data-[side=left]:w-[400px]",
  md: "data-[side=right]:w-[520px] data-[side=left]:w-[520px]",
  lg: "data-[side=right]:w-[680px] data-[side=left]:w-[680px]",
};

function Drawer({ side = "right", ...props }: React.ComponentProps<typeof DrawerPrimitive>) {
  return <DrawerPrimitive side={side} {...props} />;
}

function DrawerContent<Payload = unknown>({
  className,
  size = "md",
  ...props
}: React.ComponentProps<typeof DrawerContentPrimitive<Payload>> & { size?: DrawerSize }) {
  return (
    <>
      <DrawerBackdropPrimitive className={drawerBackdropClass} />
      <DrawerContentPrimitive
        className={partClass(
          cn(
            "relative z-50 flex flex-col overflow-hidden bg-overlay text-ink shadow-pop outline-none",
            "data-[side=right]:h-dvh data-[side=right]:max-w-[calc(100vw-2rem)] data-[side=right]:rounded-s-xl data-[side=right]:border-s data-[side=right]:border-line",
            "data-[side=left]:h-dvh data-[side=left]:max-w-[calc(100vw-2rem)] data-[side=left]:rounded-e-xl data-[side=left]:border-e data-[side=left]:border-line",
            "data-[side=bottom]:max-h-[85dvh] data-[side=bottom]:w-full data-[side=bottom]:rounded-t-xl data-[side=bottom]:border-t data-[side=bottom]:border-line",
            "data-[side=top]:max-h-[85dvh] data-[side=top]:w-full data-[side=top]:rounded-b-xl data-[side=top]:border-b data-[side=top]:border-line",
            drawerSideWidth[size],
          ),
          className,
        )}
        {...props}
      />
    </>
  );
}

function DrawerHeader({
  className,
  title,
  description,
  children,
  ...props
}: Omit<React.ComponentProps<"div">, "title"> & {
  title?: React.ReactNode;
  description?: React.ReactNode;
}) {
  return (
    <div className={cn("border-b border-line px-5 pt-4 pb-3", className)} {...props}>
      {title !== undefined && (
        <DrawerTitlePrimitive className="text-[15px] font-semibold text-ink">
          {title}
        </DrawerTitlePrimitive>
      )}
      {description !== undefined && (
        <DrawerDescriptionPrimitive className="mt-1 text-[13px] text-ink-3">
          {description}
        </DrawerDescriptionPrimitive>
      )}
      {children}
    </div>
  );
}

function DrawerBody({ className, ...props }: React.ComponentProps<"div">) {
  return <div className={cn("min-h-0 flex-1 overflow-y-auto px-5 py-4", className)} {...props} />;
}

function DrawerFooter({ className, ...props }: React.ComponentProps<"div">) {
  return (
    <div
      className={cn(
        "flex items-center justify-end gap-2 border-t border-line bg-raised px-5 py-3",
        className,
      )}
      {...props}
    />
  );
}

export {
  Drawer,
  DrawerBody,
  DrawerClose,
  DrawerContent,
  DrawerFooter,
  DrawerHeader,
  DrawerTrigger,
};
