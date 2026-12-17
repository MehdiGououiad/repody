/** Domain types: aliases of the Core API model generated from `lib/api/core-openapi.json`. */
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
  Permission as CorePermission,
  RuleOutput,
  SchemaFieldOutput,
  TemplateTypeInfo,
  TenantMember,
  TenantMemberCredential,
  RuleInput,
  WorkflowDefinitionInput,
  WorkflowResponse,
  WorkflowRuleCheck,
  WorkflowSummary,
} from "@/lib/api/generated/core/model";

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
export type DateUnit = "days" | "months" | "years";
/** The day the case is received, or `amount` units after it (before it when negative). */
export type Today = { kind: "today"; amount: number; unit: DateUnit };
export type Arithmetic = {
  kind: "arithmetic";
  op: NonNullable<CoreArithmetic["op"]>;
  left: FieldRef;
  right: FieldRef;
};
export type Aggregate = Required<CoreAggregate>;
/** The left side of a builder condition: a field, arithmetic on two fields, or a table aggregate. */
export type ConditionExpression = FieldRef | Arithmetic | Aggregate;
export type ConditionOperand = FieldRef | LiteralValue | Today | Aggregate;
export type ArithmeticOp = Arithmetic["op"];
export type AggregateFn = Aggregate["fn"];
export type Comparison = {
  id: string;
  left: ConditionExpression;
  operator: ComparisonOp;
  right: ConditionOperand | null;
};
/** Two IBANs or Moroccan RIBs that name one account, however each is printed. */
export type SameAccount = {
  id: string;
  kind: "text_equals";
  normaliser: "iban";
  left: ConditionExpression;
  right: ConditionOperand | null;
};
export type RuleCondition = Comparison | SameAccount;
export type CoreRule = RuleInput;
export type WorkflowRule = {
  id: string;
  name: string;
  scope: RuleScope;
  appliesTo: string[];
  severity: RuleSeverity;
  conditions: RuleCondition[];
  /** Whether every condition must hold, or one is enough. */
  match: "all" | "any";
  /** A rule the builder shows and keeps as it is, without its conditions. */
  advanced?: CoreRule;
  /** How far apart two amounts may be and still be equal. */
  tolerance?: { abs: string };
};
export type Workflow = {
  id: string;
  name: string;
  documents: DocumentDef[];
  rules: WorkflowRule[];
  revision: number | null;
  publishedVersion: number | null;
  unpublishedChanges: boolean;
  locale?: string | null;
  timezone?: string | null;
  /** Two people approve every case, even a clean one. */
  alwaysApprove: boolean;
};
export type RuleCheck = WorkflowRuleCheck;
export type Catalog = CoreCatalog;
export type TemplateTypeGroup = TemplateTypeInfo["group"];

// Platform access and credits (derived from Core `/v1/platform/me` and `/v1/credits/usage`)
export type Actor = ActorResponse;
export type Permission = CorePermission;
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
