"use client";

import {
  ResizableHandle as ResizableHandlePrimitive,
  ResizablePanel as ResizablePanelPrimitive,
  Resizable as ResizablePrimitive,
} from "@ui-sdk/react/resizable";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";

function ResizableGroup({ className, ...props }: React.ComponentProps<typeof ResizablePrimitive>) {
  return (
    <ResizablePrimitive
      className={partClass(
        "flex h-full w-full min-h-0 min-w-0 data-[orientation=vertical]:flex-col",
        className,
      )}
      {...props}
    />
  );
}

function ResizablePanel({
  className,
  ...props
}: React.ComponentProps<typeof ResizablePanelPrimitive>) {
  return (
    <ResizablePanelPrimitive
      className={partClass("min-h-0 min-w-0 overflow-hidden", className)}
      {...props}
    />
  );
}

function ResizableHandle({
  className,
  withHandle = false,
  children,
  ...props
}: Omit<React.ComponentProps<typeof ResizableHandlePrimitive>, "children"> & {
  withHandle?: boolean;
  children?: React.ReactNode;
}) {
  return (
    <ResizableHandlePrimitive
      className={partClass(
        "group/resize-handle relative z-10 flex shrink-0 touch-none items-center justify-center bg-line outline-none transition-colors duration-150 before:absolute before:content-[''] data-[orientation=horizontal]:w-px data-[orientation=horizontal]:cursor-col-resize data-[orientation=horizontal]:before:inset-y-0 data-[orientation=horizontal]:before:-inset-x-1.5 data-[orientation=vertical]:h-px data-[orientation=vertical]:w-full data-[orientation=vertical]:cursor-row-resize data-[orientation=vertical]:before:inset-x-0 data-[orientation=vertical]:before:-inset-y-1.5 data-hovering:bg-accent data-dragging:bg-accent focus-visible:bg-accent focus-visible:shadow-[0_0_0_2px_var(--focus)] data-disabled:pointer-events-none data-disabled:opacity-45",
        className,
      )}
      {...props}
    >
      {children ??
        (withHandle ? (
          <span
            aria-hidden
            className={cn(
              "pointer-events-none rounded-full bg-line-strong transition-colors duration-150 group-data-hovering/resize-handle:bg-accent group-data-dragging/resize-handle:bg-accent",
              "group-data-[orientation=horizontal]/resize-handle:h-6 group-data-[orientation=horizontal]/resize-handle:w-1 group-data-[orientation=vertical]/resize-handle:h-1 group-data-[orientation=vertical]/resize-handle:w-6",
            )}
          />
        ) : null)}
    </ResizableHandlePrimitive>
  );
}

export { ResizableGroup, ResizableHandle, ResizablePanel };
