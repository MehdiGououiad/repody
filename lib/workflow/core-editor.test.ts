import { describe, expect, it } from "bun:test";
import { aggregate, fieldRef, isCompleteRule, literal, today } from "@/lib/rules/conditions";
import type { RuleOutput } from "@/lib/api/generated/core/model";
import type { WorkflowRule } from "@/lib/types";
import { coreRules, rulesForEditor } from "./core-editor";

const rule: WorkflowRule = {
  id: "r1",
  name: "Approved account",
  scope: "intra",
  appliesTo: ["d1"],
  severity: "flag",
  match: "all",
  conditions: [
    {
      id: "c1",
      kind: "text_equals",
      normaliser: "iban",
      left: { kind: "field", field: "RIB" },
      right: { kind: "literal", value: "011 519 0000012050005349 21" },
    },
  ],
};

describe("rulesForEditor", () => {
  it("opens a rule that compares two accounts as it was saved", () => {
    expect(
      rulesForEditor({
        documents: [],
        locale: null,
        timezone: null,
        always_approve: false,
        rules: [rule],
      }),
    ).toEqual([rule]);
  });

  it("opens a rule whose right side adds up a table", () => {
    const right = { ...aggregate("Tax by rate"), column: "Tax" };
    const condition = { id: "c1", operator: "==" as const, left: fieldRef("Total"), right };
    const total: WorkflowRule = { ...rule, conditions: [condition] };
    expect(
      rulesForEditor({
        documents: [],
        locale: null,
        timezone: null,
        always_approve: false,
        rules: [total],
      }),
    ).toEqual([total]);
  });

  it("keeps a day counted from the reception, and one condition out of several", () => {
    const recent = (right: ReturnType<typeof today>) => ({
      id: "c1",
      operator: ">=" as const,
      left: fieldRef("Issued"),
      right,
    });
    const cash = { id: "c2", operator: "!=" as const, left: fieldRef("Paid"), right: literal("x") };
    const rules: WorkflowRule[] = [
      { ...rule, id: "r1", conditions: [recent(today()), cash] },
      { ...rule, id: "r2", match: "any", conditions: [recent(today(-180)), cash] },
      { ...rule, id: "r3", conditions: [recent(today(3, "months"))] },
    ];
    const stored = coreRules(rules);
    expect(stored[1]?.conditions).toEqual([
      {
        kind: "any",
        id: "r2-any",
        predicates: [
          {
            ...recent(today()),
            right: { kind: "date_shift", value: { kind: "today" }, days: -180 },
          },
          cash,
        ],
      },
    ]);
    const full = JSON.parse(JSON.stringify(stored)) as RuleOutput[];
    expect(
      rulesForEditor({
        documents: [],
        locale: null,
        timezone: null,
        always_approve: false,
        rules: full,
      }),
    ).toEqual(rules);
  });

  it("shows a rule it cannot edit, and saves it as it was", () => {
    const other = { ...rule.conditions[0], kind: "text_equals", normaliser: "name" } as const;
    const { match: _, ...core } = { ...rule, conditions: [other] };
    const [shown] = rulesForEditor({
      documents: [],
      locale: null,
      timezone: null,
      always_approve: false,
      rules: [core],
    });
    expect(shown).toMatchObject({ id: "r1", name: "Approved account", advanced: core });
    expect(shown && isCompleteRule(shown)).toBe(true);
    expect(shown && coreRules([shown])).toEqual([core]);
  });
});
