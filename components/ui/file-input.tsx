"use client";

import {
  FileInputDropzone as FileInputDropzonePrimitive,
  FileInputItem as FileInputItemPrimitive,
  FileInputItemRemove as FileInputItemRemovePrimitive,
  FileInputList as FileInputListPrimitive,
  FileInput as FileInputPrimitive,
  FileInputTrigger as FileInputTriggerPrimitive,
} from "@ui-sdk/react/file-input";
import type { VariantProps } from "class-variance-authority";
import { X } from "lucide-react";
import type * as React from "react";
import { cn, partClass } from "@/lib/utils";
import { buttonVariants } from "./button";

function FileInput({ className, ...props }: React.ComponentProps<typeof FileInputPrimitive>) {
  return (
    <FileInputPrimitive
      className={partClass("flex flex-col gap-2.5 data-disabled:opacity-45", className)}
      {...props}
    />
  );
}

function FileInputDropzone({
  className,
  ...props
}: React.ComponentProps<typeof FileInputDropzonePrimitive>) {
  return (
    <FileInputDropzonePrimitive
      className={partClass(
        "flex flex-col items-center justify-center gap-2 rounded-lg border border-dashed border-line-strong bg-field px-4 py-6 text-center text-[13px] text-ink-2 outline-none transition-[border-color,background-color,box-shadow] duration-150 hover:border-ink-4 hover:bg-hover focus-within:border-accent focus-within:shadow-[0_0_0_3px_var(--accent-wash)] data-dragging:border-accent data-dragging:bg-accent-wash data-drag-accept:border-pass data-drag-accept:bg-pass-wash data-drag-reject:border-fail data-drag-reject:bg-fail-wash data-disabled:cursor-not-allowed data-disabled:opacity-45",
        className,
      )}
      {...props}
    />
  );
}

function FileInputTrigger({
  className,
  variant = "secondary",
  size = "sm",
  ...props
}: React.ComponentProps<typeof FileInputTriggerPrimitive> & VariantProps<typeof buttonVariants>) {
  return (
    <FileInputTriggerPrimitive
      className={partClass(
        cn(buttonVariants({ variant, size }), "data-invalid:shadow-[0_0_0_1px_var(--fail)]"),
        className,
      )}
      {...props}
    />
  );
}

function FileInputList({
  className,
  ...props
}: React.ComponentProps<typeof FileInputListPrimitive>) {
  return (
    <FileInputListPrimitive
      className={partClass("flex flex-col gap-1.5 empty:hidden", className)}
      {...props}
    />
  );
}

function FileInputItem({
  className,
  ...props
}: React.ComponentProps<typeof FileInputItemPrimitive>) {
  return (
    <FileInputItemPrimitive
      className={partClass(
        "flex items-center gap-2 rounded-md bg-raised px-2.5 py-1.5 text-[13px] text-ink shadow-[0_0_0_1px_var(--line)] outline-none transition-[background-color,box-shadow] duration-100 hover:bg-hover focus-visible:shadow-[0_0_0_2px_var(--focus)] data-disabled:opacity-45 [&_svg]:size-3.5 [&_svg]:shrink-0 [&_svg]:text-ink-3",
        className,
      )}
      {...props}
    />
  );
}

function FileInputItemRemove({
  className,
  children = <X className="size-3.5" aria-hidden />,
  ...props
}: React.ComponentProps<typeof FileInputItemRemovePrimitive>) {
  return (
    <FileInputItemRemovePrimitive
      className={partClass(
        "ms-auto inline-flex size-5 shrink-0 cursor-pointer items-center justify-center rounded-sm text-ink-3 outline-none transition-colors duration-100 hover:bg-selected hover:text-ink focus-visible:shadow-[0_0_0_2px_var(--focus)] data-disabled:pointer-events-none data-disabled:opacity-45",
        className,
      )}
      {...props}
    >
      {children}
    </FileInputItemRemovePrimitive>
  );
}

export {
  FileInput,
  FileInputDropzone,
  FileInputItem,
  FileInputItemRemove,
  FileInputList,
  FileInputTrigger,
};
