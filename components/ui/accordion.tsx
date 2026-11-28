"use client";

import {
  AccordionHeader,
  AccordionItem as AccordionItemPrimitive,
  AccordionPanel as AccordionPanelPrimitive,
  Accordion as AccordionPrimitive,
  AccordionTrigger as AccordionTriggerPrimitive,
} from "@ui-sdk/react/accordion";
import { ChevronDown } from "lucide-react";
import type * as React from "react";
import { partClass } from "@/lib/utils";

function Accordion<Value extends string = string>({
  className,
  ...props
}: React.ComponentProps<typeof AccordionPrimitive<Value>>) {
  return (
    <AccordionPrimitive
      className={partClass("flex w-full min-w-0 flex-col divide-y divide-line", className)}
      {...props}
    />
  );
}

function AccordionItem({
  className,
  ...props
}: React.ComponentProps<typeof AccordionItemPrimitive>) {
  return <AccordionItemPrimitive className={partClass("min-w-0", className)} {...props} />;
}

function AccordionTrigger({
  className,
  children,
  ...props
}: Omit<React.ComponentProps<typeof AccordionTriggerPrimitive>, "children"> & {
  children: React.ReactNode;
}) {
  return (
    <AccordionHeader className="m-0 flex">
      <AccordionTriggerPrimitive
        className={partClass(
          "group/accordion-trigger flex w-full cursor-pointer items-center justify-between gap-2 py-2.5 text-start text-[13px] font-medium text-ink outline-none transition-colors duration-150 hover:text-ink focus-visible:shadow-[0_0_0_2px_var(--focus)] data-disabled:cursor-not-allowed data-disabled:opacity-45",
          className,
        )}
        {...props}
      >
        <span className="min-w-0 flex-1">{children}</span>
        <ChevronDown
          className="size-3.5 shrink-0 text-ink-3 transition-transform duration-150 ease-out group-data-open/accordion-trigger:rotate-180 motion-reduce:transition-none"
          aria-hidden
        />
      </AccordionTriggerPrimitive>
    </AccordionHeader>
  );
}

function AccordionContent({
  className,
  children,
  ...props
}: Omit<React.ComponentProps<typeof AccordionPanelPrimitive>, "children"> & {
  children: React.ReactNode;
}) {
  return (
    <AccordionPanelPrimitive
      className={partClass(
        "h-(--accordion-panel-height) overflow-hidden text-[13px] text-ink-2 transition-[height,opacity] duration-200 ease-out data-starting-style:h-0 data-starting-style:opacity-0 data-ending-style:h-0 data-ending-style:opacity-0 motion-reduce:transition-none",
        className,
      )}
      {...props}
    >
      <div className="pb-3">{children}</div>
    </AccordionPanelPrimitive>
  );
}

export { Accordion, AccordionContent, AccordionItem, AccordionTrigger };
