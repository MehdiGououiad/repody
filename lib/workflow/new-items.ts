/** New, empty workflow items for the Core workflow builder. */

import { catalog } from "@/lib/catalog";
import { fieldRef, literal } from "@/lib/rules/conditions";
import type { DocumentDef, RuleCondition, SchemaField, Workflow, WorkflowRule } from "@/lib/types";
import { shortId } from "@/lib/utils";

/** The type a new field starts with (the API's default). */
export const DEFAULT_TEMPLATE_TYPE = catalog.defaultType;

export function newSchemaField(partial: Partial<SchemaField> = {}): SchemaField {
  return {
    id: `f${shortId()}`,
    name: "",
    description: "",
    templateType: DEFAULT_TEMPLATE_TYPE,
    enumValues: [],
    children: [],
    required: false,
    ...partial,
  };
}

export function newDocument(): DocumentDef {
  return {
    id: `doc${shortId()}`,
    documentType: "",
    expectedKind: null,
    schema: [],
    extractionInstructions: "",
    markdownExtraction: false,
    extractionIclExamples: [],
  };
}

export function newCondition(): RuleCondition {
  return { id: shortId(), left: fieldRef(), operator: "==", right: literal() };
}

export function newRule(documents: DocumentDef[]): WorkflowRule {
  return {
    id: `r${shortId()}`,
    name: "",
    scope: "intra",
    appliesTo: documents[0] ? [documents[0].id] : [],
    severity: "flag",
    match: "all",
    conditions: [newCondition()],
  };
}

export function newWorkflow(): Workflow {
  return {
    id: `wf-${shortId()}`,
    name: "",
    documents: [newDocument()],
    rules: [],
    alwaysApprove: false,
    revision: null,
    publishedVersion: null,
    unpublishedChanges: false,
  };
}
