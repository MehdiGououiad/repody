import { useFormatter } from "next-intl";
import { formatFieldValue } from "./helpers";

/** A value as its reader writes it: `1 234,5` in French, where the data holds `1234.5`. */
export function FieldValue({ value }: Readonly<{ value: unknown }>) {
  const format = useFormatter();
  return typeof value === "number"
    ? format.number(value, { maximumFractionDigits: 20 })
    : formatFieldValue(value);
}
