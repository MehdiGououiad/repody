"use client";

import {
  Popover,
  PopoverClose,
  PopoverContent as PopoverContentPrimitive,
  PopoverDescription as PopoverDescriptionPrimitive,
  PopoverTitle as PopoverTitlePrimitive,
  PopoverTrigger,
} from "@ui-sdk/react/popover";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";
import { popupSurface } from "./popup";

function PopoverContent<Payload = unknown>({
  className,
  sideOffset = 6,
  ...props
}: React.ComponentProps<typeof PopoverContentPrimitive<Payload>>) {
  return (
    <PopoverContentPrimitive
      sideOffset={sideOffset}
      className={partClass(cn(popupSurface, "p-3"), className)}
      {...props}
    />
  );
}

function PopoverTitle({ className, ...props }: React.ComponentProps<typeof PopoverTitlePrimitive>) {
  return (
    <PopoverTitlePrimitive
      className={partClass("text-[13px] font-semibold text-ink", className)}
      {...props}
    />
  );
}

function PopoverDescription({
  className,
  ...props
}: React.ComponentProps<typeof PopoverDescriptionPrimitive>) {
  return (
    <PopoverDescriptionPrimitive
      className={partClass("mt-0.5 text-xs text-ink-3", className)}
      {...props}
    />
  );
}

export { Popover, PopoverClose, PopoverContent, PopoverDescription, PopoverTitle, PopoverTrigger };
