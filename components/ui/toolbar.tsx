"use client";

import { Toggle as TogglePrimitive } from "@ui-sdk/react/toggle";
import {
  Toolbar as ToolbarPrimitive,
  ToolbarSeparator as ToolbarSeparatorPrimitive,
} from "@ui-sdk/react/toolbar";
import { cva, type VariantProps } from "class-variance-authority";
import type * as React from "react";
import { partClass } from "@/lib/utils";

function Toolbar({ className, ...props }: React.ComponentProps<typeof ToolbarPrimitive>) {
  return (
    <ToolbarPrimitive
      className={partClass(
        "inline-flex max-w-full flex-wrap items-center gap-0.5 rounded-lg bg-panel p-1 shadow-[0_0_0_1px_var(--line)] data-[orientation=vertical]:flex-col data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}

function ToolbarSeparator({
  className,
  ...props
}: React.ComponentProps<typeof ToolbarSeparatorPrimitive>) {
  return (
    <ToolbarSeparatorPrimitive
      className={partClass(
        "shrink-0 bg-line data-[orientation=vertical]:mx-1 data-[orientation=vertical]:h-4 data-[orientation=vertical]:w-px data-[orientation=horizontal]:my-1 data-[orientation=horizontal]:h-px data-[orientation=horizontal]:w-4",
        className,
      )}
      {...props}
    />
  );
}

const toggleButtonVariants = cva(
  "inline-flex shrink-0 cursor-pointer select-none items-center justify-center gap-1.5 whitespace-nowrap rounded-md font-medium text-ink-2 outline-none transition-[background-color,color,box-shadow] duration-150 hover:bg-hover hover:text-ink focus-visible:shadow-[0_0_0_2px_var(--focus)] data-pressed:bg-selected data-pressed:text-ink data-pressed:shadow-[inset_0_0_0_1px_var(--line-strong)] data-disabled:cursor-not-allowed data-disabled:opacity-45 [&_svg]:pointer-events-none [&_svg]:shrink-0",
  {
    variants: {
      size: {
        xs: "h-6 px-2 text-xs [&_svg]:size-3",
        sm: "h-7 px-2.5 text-[13px] [&_svg]:size-3.5",
        md: "h-8 px-3 text-[13px] [&_svg]:size-3.5",
        "icon-xs": "size-6 [&_svg]:size-3.5",
        "icon-sm": "size-7 [&_svg]:size-3.5",
        icon: "size-8 [&_svg]:size-4",
      },
    },
    defaultVariants: { size: "sm" },
  },
);

function ToggleButton({
  className,
  size,
  ...props
}: React.ComponentProps<typeof TogglePrimitive> & VariantProps<typeof toggleButtonVariants>) {
  return (
    <TogglePrimitive className={partClass(toggleButtonVariants({ size }), className)} {...props} />
  );
}

export { ToggleButton, Toolbar, ToolbarSeparator };
