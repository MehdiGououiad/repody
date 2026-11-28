"use client";

import {
  SliderControl as SliderControlPrimitive,
  SliderIndicator as SliderIndicatorPrimitive,
  Slider as SliderPrimitive,
  SliderThumb as SliderThumbPrimitive,
  SliderTrack as SliderTrackPrimitive,
} from "@ui-sdk/react/slider";
import type * as React from "react";
import { partClass } from "@/lib/utils";

function Slider<Value extends number | number[] = number | number[]>({
  className,
  ...props
}: React.ComponentProps<typeof SliderPrimitive<Value>>) {
  return (
    <SliderPrimitive
      className={partClass(
        "flex flex-col gap-1.5 select-none data-[orientation=horizontal]:w-full data-[orientation=vertical]:h-full data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}

function SliderControl({
  className,
  ...props
}: React.ComponentProps<typeof SliderControlPrimitive>) {
  return (
    <SliderControlPrimitive
      className={partClass(
        "relative flex cursor-pointer touch-none items-center data-[orientation=horizontal]:h-5 data-[orientation=horizontal]:w-full data-[orientation=vertical]:h-full data-[orientation=vertical]:w-5 data-[orientation=vertical]:justify-center data-disabled:cursor-not-allowed",
        className,
      )}
      {...props}
    />
  );
}

function SliderTrack({ className, ...props }: React.ComponentProps<typeof SliderTrackPrimitive>) {
  return (
    <SliderTrackPrimitive
      className={partClass(
        "relative grow rounded-full bg-selected shadow-[inset_0_0_0_1px_var(--line)] data-[orientation=horizontal]:h-1.5 data-[orientation=horizontal]:w-full data-[orientation=vertical]:h-full data-[orientation=vertical]:w-1.5",
        className,
      )}
      {...props}
    />
  );
}

function SliderRange({
  className,
  ...props
}: React.ComponentProps<typeof SliderIndicatorPrimitive>) {
  return (
    <SliderIndicatorPrimitive
      className={partClass(
        "rounded-full bg-accent data-[orientation=horizontal]:h-full data-[orientation=vertical]:w-full",
        className,
      )}
      {...props}
    />
  );
}

function SliderThumb({ className, ...props }: React.ComponentProps<typeof SliderThumbPrimitive>) {
  return (
    <SliderThumbPrimitive
      className={partClass(
        "size-3.5 rounded-full bg-overlay shadow-[0_0_0_1.5px_var(--accent),0_1px_2px_var(--shadow-color)] outline-none transition-[scale,box-shadow] duration-100 hover:scale-110 data-dragging:scale-110 data-dragging:shadow-[0_0_0_2px_var(--accent),0_0_0_5px_var(--accent-wash)] has-[:focus-visible]:shadow-[0_0_0_2px_var(--focus)] data-disabled:pointer-events-none",
        className,
      )}
      {...props}
    />
  );
}

export { Slider, SliderControl, SliderRange, SliderThumb, SliderTrack };
