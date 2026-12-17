import type {
  Aggregate as CoreAggregate,
  Arithmetic as CoreArithmetic,
  ConditionOutput,
  FieldRef as CoreFieldRef,
  LiteralValue as CoreLiteralValue,
  RuleOutput,
} from "@/lib/api/generated/core/model";
import { today } from "@/lib/rules/conditions";
import type {
  Aggregate,
  Arithmetic,
  ConditionExpression,
  ConditionOperand,
  CoreRule,
  CoreWorkflow,
  FieldRef,
  LiteralValue,
  RuleCondition,
  Today,
  Workflow,
  WorkflowRule,
} from "@/lib/types";

type CorePredicate = NonNullable<RuleOutput["conditions"]>[number];
type CoreOperand = NonNullable<ConditionOutput["right"]>;

const DATE_UNITS = ["days", "months", "years"] as const;

function toFieldRef(raw: CoreFieldRef): FieldRef {
  return { kind: "field", field: raw.field ?? "" };
}

function toLiteral(raw: CoreLiteralValue): LiteralValue {
  return { kind: "literal", value: raw.value ?? "" };
}

function toAggregate(raw: CoreAggregate): Aggregate {
  return {
    kind: "aggregate",
    fn: raw.fn ?? "sum_rows",
    table: raw.table ?? "",
    column: raw.column ?? "",
    filterColumn: raw.filterColumn ?? "",
    filterContains: raw.filterContains ?? "",
  };
}

function toArithmetic(raw: CoreArithmetic): Arithmetic | null {
  if (!raw.left || !raw.right) return null;
  return {
    kind: "arithmetic",
    op: raw.op ?? "+",
    left: toFieldRef(raw.left),
    right: toFieldRef(raw.right),
  };
}

/** The day the case is received, moved by one unit at most: what the builder can show. */
function toToday(raw: CoreOperand): Today | null {
  if (raw.kind === "today") return today();
  if (raw.kind !== "date_shift" || raw.value.kind !== "today") return null;
  const moves = DATE_UNITS.filter((unit) => raw[unit]);
  const [unit = "days"] = moves;
  return moves.length > 1 ? null : today(raw[unit] ?? 0, unit);
}

function toOperand(raw: CoreOperand): ConditionOperand | null {
  if (raw.kind === "field") return toFieldRef(raw);
  if (raw.kind === "literal") return toLiteral(raw);
  if (raw.kind === "aggregate") return toAggregate(raw);
  return toToday(raw);
}

function toExpression(raw: CoreOperand): ConditionExpression | null {
  if (raw.kind === "field") return toFieldRef(raw);
  if (raw.kind === "aggregate") return toAggregate(raw);
  return raw.kind === "arithmetic" ? toArithmetic(raw) : null;
}

function toCondition(raw: CorePredicate): RuleCondition | null {
  const sameAccount = "normaliser" in raw && raw.normaliser === "iban";
  const operator = "operator" in raw && !raw.tolerance ? raw.operator : null;
  if ((!sameAccount && !operator) || !("left" in raw) || !raw.left) return null;
  const { id = "" } = raw;
  const left = toExpression(raw.left);
  const right = raw.right ? toOperand(raw.right) : null;
  if (!left || (raw.right && !right)) return null;
  return sameAccount
    ? { id, kind: "text_equals", normaliser: "iban", left, right }
    : { id, operator: operator ?? "==", left, right };
}

function editableRule(rule: RuleOutput): WorkflowRule {
  const shown = {
    id: rule.id,
    name: rule.name ?? "",
    severity: rule.severity ?? "reject",
    scope: rule.scope ?? "intra",
    appliesTo: rule.appliesTo ?? [],
  };
  const stored = rule.conditions ?? [];
  const [only] = stored;
  const anyOf = stored.length === 1 && only && "kind" in only && only.kind === "any" ? only : null;
  const conditions = (anyOf?.predicates ?? stored).map(toCondition);
  const editable = conditions.filter((condition) => condition !== null);
  if (
    rule.each != null ||
    rule.tolerance?.rel != null ||
    rule.version != null ||
    editable.length < conditions.length
  ) {
    return { ...shown, match: "all", conditions: [], advanced: rule };
  }
  return {
    ...shown,
    match: anyOf ? "any" : "all",
    conditions: editable,
    ...(rule.tolerance?.abs != null && { tolerance: { abs: String(rule.tolerance.abs) } }),
  };
}

/** The rules as the builder edits them. One it cannot edit is shown, and saved as it was. */
export function rulesForEditor(definition: CoreWorkflow["definition"]): WorkflowRule[] {
  return (definition.rules ?? []).map(editableRule);
}

function coreCondition(condition: RuleCondition) {
  const { right } = condition;
  if (right?.kind !== "today") return { ...condition, right };
  const day = { kind: "today" } as const;
  return {
    ...condition,
    right: right.amount
      ? { kind: "date_shift" as const, value: day, [right.unit]: right.amount }
      : day,
  };
}

/** The builder's rules as Core stores them. */
export function coreRules(rules: readonly WorkflowRule[]): CoreRule[] {
  return rules.map(({ match, advanced, ...rule }) => {
    if (advanced) return advanced;
    const conditions = rule.conditions.map(coreCondition);
    return {
      ...rule,
      conditions:
        match === "any" && conditions.length > 1
          ? [{ kind: "any" as const, id: `${rule.id}-any`, predicates: conditions }]
          : conditions,
    };
  });
}

export function workflowForEditor(workflow: CoreWorkflow, defaults: Workflow): Workflow {
  return {
    id: workflow.id,
    name: workflow.name,
    documents: workflow.definition.documents?.length
      ? workflow.definition.documents
      : defaults.documents,
    rules: rulesForEditor(workflow.definition),
    revision: workflow.revision,
    publishedVersion: workflow.published_version,
    unpublishedChanges: workflow.unpublished_changes ?? false,
    locale: workflow.definition.locale,
    timezone: workflow.definition.timezone,
    alwaysApprove: workflow.definition.always_approve,
  };
}
