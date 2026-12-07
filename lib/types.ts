/** Domain types: aliases of the Core API schema generated from `lib/api/core-openapi.json`. */
import type { components } from "@/lib/api/generated/core-schema";

export type CoreSchema = components["schemas"];

// Workflows, documents and rules
export type CoreWorkflow = CoreSchema["WorkflowResponse"];
export type CoreWorkflowSummary = CoreSchema["WorkflowSummary"];
export type CoreWorkflowDefinition = CoreSchema["WorkflowDefinition-Input"];
export type DocumentDef = CoreSchema["DocumentDef-Output"];
export type SchemaField = CoreSchema["SchemaField-Output"];
export type RuleScope = NonNullable<CoreSchema["Rule-Output"]["scope"]>;
export type RuleSeverity = NonNullable<CoreSchema["Rule-Output"]["severity"]>;
export type ComparisonOp = NonNullable<CoreSchema["Condition-Output"]["operator"]>;
export type FieldRef = Required<CoreSchema["FieldRef"]>;
export type LiteralValue = Required<CoreSchema["LiteralValue"]>;
export type Arithmetic = {
  kind: "arithmetic";
  op: NonNullable<CoreSchema["Arithmetic"]["op"]>;
  left: FieldRef;
  right: FieldRef;
};
export type Aggregate = Required<CoreSchema["Aggregate"]>;
/** The left side of a builder condition: a field, arithmetic on two fields, or a table aggregate. */
export type ConditionExpression = FieldRef | Arithmetic | Aggregate;
export type ConditionOperand = FieldRef | LiteralValue;
export type ArithmeticOp = Arithmetic["op"];
export type AggregateFn = Aggregate["fn"];
export type RuleCondition = {
  id: string;
  left: ConditionExpression;
  operator: ComparisonOp;
  right: ConditionOperand | null;
};
export type WorkflowRule = {
  id: string;
  name: string;
  scope: RuleScope;
  appliesTo: string[];
  severity: RuleSeverity;
  conditions: RuleCondition[];
};
export type Workflow = {
  id: string;
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  revision: number | null;
  publishedVersion: number | null;
  locale?: string | null;
  timezone?: string | null;
};
export type RuleCheck = CoreSchema["WorkflowRuleCheck"];
export type Catalog = CoreSchema["Catalog"];
export type TemplateTypeGroup = CoreSchema["TemplateTypeInfo"]["group"];

// Platform access and credits (derived from Core `/v1/platform/me` and `/v1/credits/usage`)
export type Actor = CoreSchema["ActorResponse"];
export type Permission = "workflow:read" | "workflow:write" | "clients:manage";
export type AccessCredits = {
  accountId: string | null;
  balance: number;
  held: number;
  available: number;
  pagesCharged: number;
  low: boolean;
};
export type Access = {
  subject: string | null;
  permissions: Permission[];
  credits: AccessCredits | null;
};

// Admin area (platform admins)
export type ClientUser = CoreSchema["TenantMember"];
export type ClientRole = NonNullable<ClientUser["role"]>;
export type TemporaryPassword = CoreSchema["TenantMemberCredential"];
export type AccessRequest = CoreSchema["AccessRequestView"];
export type AdminEvent = CoreSchema["AuditEventResponse"];
