import { describe, expect, it } from "bun:test";
import type { WorkflowRule } from "@/lib/types";
import { rulesForEditor } from "./core-editor";

const rule: WorkflowRule = {
  id: "r1",
  name: "Approved account",
  scope: "intra",
  appliesTo: ["d1"],
  severity: "flag",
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
    expect(rulesForEditor({ documents: [], locale: null, timezone: null, rules: [rule] })).toEqual([
      rule,
    ]);
  });

  it("leaves another text comparison to the API", () => {
    const other = { ...rule.conditions[0], kind: "text_equals", normaliser: "name" } as const;
    expect(
      rulesForEditor({
        documents: [],
        locale: null,
        timezone: null,
        rules: [{ ...rule, conditions: [other] }],
      }),
    ).toBeNull();
  });
});
