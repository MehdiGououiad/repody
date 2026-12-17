import { describe, expect, it } from "bun:test";
import { followRenames } from "@/lib/rules/references";
import { workflowChanges } from "./changes";
import { workflowFromTemplate } from "./templates";

const published = workflowFromTemplate("invoice", "en");
const edit = (change: (draft: typeof published) => void) => {
  const draft = structuredClone(published);
  change(draft);
  return workflowChanges(published, draft);
};

describe("what publishing would change", () => {
  it("says nothing when the draft is the published version", () => {
    expect(edit(() => {})).toEqual([]);
  });

  it("says when cases stop or start finishing without approval", () => {
    expect(
      edit((draft) => {
        draft.alwaysApprove = true;
      }),
    ).toEqual([{ kind: "approvalAlways", item: "" }]);
  });

  it("names the fields and rules added, removed and changed", () => {
    const [document] = published.documents;
    const [first, second] = document.schema;
    const [rule] = published.rules;
    const changes = edit((draft) => {
      const { schema } = draft.documents[0];
      schema[0].description = "Other wording";
      schema.splice(1, 1);
      schema.push({ ...second, id: "new", name: "Due date" });
      draft.rules[0].severity = draft.rules[0].severity === "flag" ? "reject" : "flag";
    });
    const of = document.documentType;
    expect(changes).toEqual([
      { kind: "fieldChanged", item: first.name, document: of },
      { kind: "fieldAdded", item: "Due date", document: of },
      { kind: "fieldRemoved", item: second.name, document: of },
      { kind: "ruleChanged", item: rule.name },
    ]);
  });

  it("does not call a rule changed when a field it names was renamed", () => {
    for (const [index, field] of published.documents[0].schema.entries()) {
      const documents = structuredClone(published.documents);
      documents[0].schema[index].name = "Renamed";
      const rules = followRenames(published.rules, published.documents, documents);
      expect(workflowChanges(published, { ...published, documents, rules })).toEqual([
        {
          kind: "fieldRenamed",
          item: "Renamed",
          before: field.name,
          document: documents[0].documentType,
        },
      ]);
    }
  });
});
