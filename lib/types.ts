/** Domain types: aliases of the Core API model generated from `lib/api/core-openapi.json`. */
import type { components } from "@/lib/api/generated/core-schema";
import type {
  AccessRequestView,
  ActorResponse,
  Aggregate as CoreAggregate,
  Arithmetic as CoreArithmetic,
  AuditEventResponse,
  Catalog as CoreCatalog,
  ConditionOutput,
  DocumentDefOutput,
  FieldRef as CoreFieldRef,
  LiteralValue as CoreLiteralValue,
  RuleOutput,
  SchemaFieldOutput,
  TemplateTypeInfo,
  TenantMember,
  TenantMemberCredential,
  WorkflowDefinitionInput,
  WorkflowResponse,
  WorkflowRuleCheck,
  WorkflowSummary,
} from "@/lib/api/generated/core/model";

/** The openapi-typescript schema: still used by the admin and platform reads until they move. */
export type CoreSchema = components["schemas"];

// Workflows, documents and rules
export type CoreWorkflow = WorkflowResponse;
export type CoreWorkflowSummary = WorkflowSummary;
export type CoreWorkflowDefinition = WorkflowDefinitionInput;
export type DocumentDef = DocumentDefOutput;
export type SchemaField = SchemaFieldOutput;
export type RuleScope = NonNullable<RuleOutput["scope"]>;
export type RuleSeverity = NonNullable<RuleOutput["severity"]>;
export type ComparisonOp = NonNullable<ConditionOutput["operator"]>;
export type FieldRef = Required<CoreFieldRef>;
export type LiteralValue = Required<CoreLiteralValue>;
export type Arithmetic = {
  kind: "arithmetic";
  op: NonNullable<CoreArithmetic["op"]>;
  left: FieldRef;
  right: FieldRef;
};
export type Aggregate = Required<CoreAggregate>;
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
export type RuleCheck = WorkflowRuleCheck;
export type Catalog = CoreCatalog;
export type TemplateTypeGroup = TemplateTypeInfo["group"];

// Platform access and credits (derived from Core `/v1/platform/me` and `/v1/credits/usage`)
export type Actor = ActorResponse;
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
export type ClientUser = TenantMember;
export type ClientRole = NonNullable<ClientUser["role"]>;
export type TemporaryPassword = TenantMemberCredential;
export type AccessRequest = AccessRequestView;
export type AdminEvent = AuditEventResponse;
