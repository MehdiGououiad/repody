"use client";

import {
  TimelineConnector,
  TimelineDescription,
  TimelineItem as TimelineItemPrimitive,
  TimelineMarker,
  Timeline as TimelinePrimitive,
  TimelineTime,
  TimelineTitle,
} from "@ui-sdk/react/timeline";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";

type TimelineTone = "neutral" | "pass" | "warn" | "fail";

const toneMarker: Record<TimelineTone, string> = {
  neutral: "border-line-strong bg-panel text-ink-3",
  pass: "border-pass bg-pass-wash text-pass-ink",
  warn: "border-warn bg-warn-wash text-warn-ink",
  fail: "border-fail bg-fail-wash text-fail-ink",
};

function Timeline({ className, ...props }: React.ComponentProps<typeof TimelinePrimitive>) {
  return (
    <TimelinePrimitive
      className={partClass(
        "flex flex-col data-[orientation=horizontal]:flex-row data-[orientation=horizontal]:items-start",
        className,
      )}
      {...props}
    />
  );
}

function TimelineItem({ className, ...props }: React.ComponentProps<typeof TimelineItemPrimitive>) {
  return (
    <TimelineItemPrimitive
      className={partClass(
        "group/timeline-item relative grid grid-cols-[1.25rem_minmax(0,1fr)] gap-x-3 pb-4 last:pb-0 data-last:pb-0 outline-none focus-visible:rounded-md focus-visible:shadow-[0_0_0_2px_var(--focus)] data-[orientation=horizontal]:grid-cols-1 data-[orientation=horizontal]:grid-rows-[1.25rem_auto] data-[orientation=horizontal]:gap-y-2 data-[orientation=horizontal]:pb-0 data-[orientation=horizontal]:pe-4",
        className,
      )}
      {...props}
    />
  );
}

function TimelineIndicator({
  className,
  tone,
  children,
  ...props
}: Omit<React.ComponentProps<typeof TimelineMarker>, "children"> & {
  tone?: TimelineTone;
  children?: React.ReactNode;
}) {
  return (
    <>
      <TimelineMarker
        className={partClass(
          cn(
            "relative z-10 col-start-1 row-start-1 mt-0.5 flex size-5 shrink-0 items-center justify-center rounded-full border transition-colors [&_svg]:size-3",
            tone
              ? toneMarker[tone]
              : "border-line-strong bg-panel text-ink-3 data-complete:border-pass data-complete:bg-pass-wash data-complete:text-pass-ink data-current:border-accent data-current:bg-accent-wash data-current:text-accent-ink data-upcoming:border-line data-upcoming:bg-raised data-upcoming:text-ink-4",
          ),
          className,
        )}
        {...props}
      >
        {children ?? <span className="size-1.5 rounded-full bg-current" aria-hidden />}
      </TimelineMarker>
      <TimelineConnector className="pointer-events-none absolute start-[9.5px] top-6 bottom-0 w-px bg-line data-complete:bg-pass/45 data-[orientation=horizontal]:start-6 data-[orientation=horizontal]:end-0 data-[orientation=horizontal]:top-[9.5px] data-[orientation=horizontal]:bottom-auto data-[orientation=horizontal]:h-px data-[orientation=horizontal]:w-auto group-last/timeline-item:hidden group-data-last/timeline-item:hidden" />
    </>
  );
}

function TimelineContent({
  className,
  title,
  time,
  dateTime,
  description,
  children,
  ...props
}: Omit<React.ComponentProps<"div">, "title"> & {
  title?: React.ReactNode;
  time?: React.ReactNode;
  dateTime?: string;
  description?: React.ReactNode;
}) {
  return (
    <div
      className={cn(
        "col-start-2 min-w-0 flex flex-col gap-0.5 pt-0.5 group-data-[orientation=horizontal]/timeline-item:col-start-1 group-data-[orientation=horizontal]/timeline-item:row-start-2",
        className,
      )}
      {...props}
    >
      {(title !== undefined || time !== undefined) && (
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          {title !== undefined && (
            <TimelineTitle className="text-[13px] font-medium text-ink">{title}</TimelineTitle>
          )}
          {time !== undefined && (
            <TimelineTime dateTime={dateTime} className="font-mono text-xs tabular-nums text-ink-3">
              {time}
            </TimelineTime>
          )}
        </div>
      )}
      {description !== undefined && (
        <TimelineDescription className="text-xs text-ink-2">{description}</TimelineDescription>
      )}
      {children}
    </div>
  );
}

export { Timeline, TimelineContent, TimelineIndicator, TimelineItem };
