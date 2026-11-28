"use client";

import {
  FieldDescription as FieldDescriptionPrimitive,
  FieldError as FieldErrorPrimitive,
  FieldLabel as FieldLabelPrimitive,
  Field as FieldPrimitive,
} from "@ui-sdk/react/field";
import type * as React from "react";
import { partClass } from "@/lib/utils";

function Field({ className, ...props }: React.ComponentProps<typeof FieldPrimitive>) {
  return (
    <FieldPrimitive
      className={partClass("flex min-w-0 flex-col gap-1.5 data-disabled:opacity-55", className)}
      {...props}
    />
  );
}

function FieldLabel({ className, ...props }: React.ComponentProps<typeof FieldLabelPrimitive>) {
  return (
    <FieldLabelPrimitive
      className={partClass(
        "inline-flex items-center gap-1 text-xs font-medium text-ink-2 data-invalid:text-fail-ink data-disabled:cursor-not-allowed data-required:after:text-fail-ink data-required:after:content-['*']",
        className,
      )}
      {...props}
    />
  );
}

function FieldDescription({
  className,
  ...props
}: React.ComponentProps<typeof FieldDescriptionPrimitive>) {
  return (
    <FieldDescriptionPrimitive className={partClass("text-xs text-ink-3", className)} {...props} />
  );
}

function FieldError({ className, ...props }: React.ComponentProps<typeof FieldErrorPrimitive>) {
  return (
    <FieldErrorPrimitive
      className={partClass("text-xs font-medium text-fail-ink", className)}
      {...props}
    />
  );
}

export { Field, FieldDescription, FieldError, FieldLabel };
