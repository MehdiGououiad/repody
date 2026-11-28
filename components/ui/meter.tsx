"use client";

import {
  MeterIndicator,
  MeterLabel,
  Meter as MeterPrimitive,
  MeterTrack,
  MeterValue,
} from "@ui-sdk/react/meter";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";

type MeterTone = "neutral" | "pass" | "warn" | "fail";
type MeterSize = "sm" | "md";

const toneFill: Record<MeterTone, string> = {
  neutral: "bg-accent",
  pass: "bg-pass",
  warn: "bg-warn",
  fail: "bg-fail",
};

const toneText: Record<MeterTone, string> = {
  neutral: "text-ink-2",
  pass: "text-pass-ink",
  warn: "text-warn-ink",
  fail: "text-fail-ink",
};

function Meter({
  className,
  label,
  valueLabel,
  showValue = false,
  tone = "neutral",
  size = "md",
  ...props
}: Omit<React.ComponentProps<typeof MeterPrimitive>, "children"> & {
  label?: React.ReactNode;
  valueLabel?: React.ReactNode;
  showValue?: boolean;
  tone?: MeterTone;
  size?: MeterSize;
}) {
  const hasHeader = label !== undefined || showValue || valueLabel !== undefined;

  return (
    <MeterPrimitive
      className={partClass("flex w-full min-w-0 flex-col gap-1.5", className)}
      {...props}
    >
      {hasHeader && (
        <div className="flex items-baseline justify-between gap-2">
          {label !== undefined ? (
            <MeterLabel className="truncate text-xs font-medium text-ink-2">{label}</MeterLabel>
          ) : (
            <span />
          )}
          {(showValue || valueLabel !== undefined) && (
            <MeterValue className={cn("shrink-0 font-mono text-xs tabular-nums", toneText[tone])}>
              {valueLabel}
            </MeterValue>
          )}
        </div>
      )}
      <MeterTrack
        className={cn(
          "relative w-full overflow-hidden rounded-full bg-selected shadow-[inset_0_0_0_1px_var(--line)]",
          size === "sm" ? "h-1.5" : "h-2",
        )}
      >
        <MeterIndicator
          className={cn(
            "absolute inset-y-0 rounded-full transition-[width,background-color] duration-200 ease-out motion-reduce:transition-none",
            toneFill[tone],
          )}
        />
      </MeterTrack>
    </MeterPrimitive>
  );
}

export { Meter };
