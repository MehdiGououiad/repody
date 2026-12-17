import { type FieldOption, typeOf } from "@/lib/rules/document-fields";
import type { Catalog, ComparisonOp, RuleCondition, SameAccount } from "@/lib/types";

/** Comparison operators, in the order the builder offers them, with their message keys. */
export const COMPARISON_OPS = [
  { value: "==", key: "opEquals" },
  { value: "!=", key: "opNotEquals" },
  { value: ">", key: "opGt" },
  { value: ">=", key: "opGte" },
  { value: "<", key: "opLt" },
  { value: "<=", key: "opLte" },
  { value: "IN", key: "opIn" },
  { value: "NOT_IN", key: "opNotIn" },
  { value: "EXISTS", key: "opExists" },
  { value: "IS_EMPTY", key: "opIsEmpty" },
] as const satisfies readonly { value: ComparisonOp; key: string }[];

/** Operators that fit a left side of `type`, as the API's catalog lists them (`lib/catalog.ts`,
 * the same rule it applies on save); a type it does not list (`region:FR`) takes the default's. */
export function operatorsFor(type: string | undefined, catalog: Catalog) {
  if (!type) return [...COMPARISON_OPS];
  const allowed =
    catalog.operatorsByType[type] ?? catalog.operatorsByType[catalog.defaultType] ?? [];
  return COMPARISON_OPS.filter(({ value }) => allowed.includes(value));
}

const DATE_KEYS = {
  ">": "opAfter",
  ">=": "opOnOrAfter",
  "<": "opBefore",
  "<=": "opOnOrBefore",
} as const;

/** The operator's message key: a date is before or after another, not less or more. */
export function operatorKey(
  operator: (typeof COMPARISON_OPS)[number],
  type: string | undefined,
): (typeof COMPARISON_OPS)[number]["key"] | (typeof DATE_KEYS)[keyof typeof DATE_KEYS] {
  const { value, key } = operator;
  const isDate = type === "date" || type === "date-time";
  return isDate && Object.hasOwn(DATE_KEYS, value)
    ? DATE_KEYS[value as keyof typeof DATE_KEYS]
    : key;
}

/** Whether the operator tests the left side alone (no right-hand operand). */
export function isPresenceOp(operator: ComparisonOp, catalog: Catalog): boolean {
  return catalog.presenceOperators.includes(operator);
}

export type LiteralInputKind = "text" | "date" | "datetime-local" | "time" | "number" | "boolean";

/** The input that fits a literal compared with a value of `type`. */
export function literalInputKind(type: string | undefined, catalog: Catalog): LiteralInputKind {
  if (type && catalog.numberTypes.includes(type)) return "number";
  switch (type) {
    case "date":
      return "date";
    case "date-time":
      return "datetime-local";
    case "time":
      return "time";
    case "boolean":
      return "boolean";
    default:
      return "text";
  }
}

const TEXT_TYPES = new Set(["verbatim-string", "string"]);

export function isSameAccount(condition: RuleCondition): condition is SameAccount {
  return "kind" in condition;
}

/** Whether a left side of `type` can hold an account number. */
export function canBeAccount(type: string | undefined): boolean {
  return type === undefined || type === "iban" || TEXT_TYPES.has(type);
}

const NUMERIC_LITERAL = /^-?\d+(?:[.,]\d+)?$/;

export function textComparedWithNumber(
  condition: RuleCondition,
  fields: FieldOption[],
  catalog: Catalog,
): string | null {
  if (!condition.right || isSameAccount(condition) || isPresenceOp(condition.operator, catalog))
    return null;
  const leftField = condition.left.kind === "field" ? condition.left.field : null;
  const leftType = leftField ? typeOf(leftField, fields) : "number";
  const right = condition.right;
  const rightType = right.kind === "field" ? typeOf(right.field, fields) : undefined;

  if (leftField && leftType && TEXT_TYPES.has(leftType)) {
    const rightIsNumber =
      (right.kind === "literal" && NUMERIC_LITERAL.test(right.value.trim())) ||
      (right.kind === "field" && Boolean(rightType && catalog.numberTypes.includes(rightType)));
    if (rightIsNumber) return leftField;
  }
  if (
    right.kind === "field" &&
    rightType &&
    TEXT_TYPES.has(rightType) &&
    leftType &&
    catalog.numberTypes.includes(leftType)
  ) {
    return right.field;
  }
  return null;
}
