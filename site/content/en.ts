import type { Dict } from "./fr";

/** English: same structure as the French content. */
export const en: Dict = {
  lang: "en",
  languageName: "English",
  common: {
    skip: "Skip to content",
    nav: {
      platform: "Platform",
      security: "Security",
      architecture: "Architecture",
      deployment: "Deployment",
      engineering: "Engineering",
      solutions: "Industries",
      banks: "Banking",
      insurance: "Insurance",
      telecom: "Telecom",
    },
    demo: "Request access",
    toLight: "Switch to light mode",
    toDark: "Switch to dark mode",
    seePlatform: "See the platform",
    learnMore: "Learn more",
    menu: "Menu",
    close: "Close",
    language: "Language",
    footer: {
      tagline:
        "The document audit platform that reads your documents, checks them against your rules and runs on your servers.",
      product: "Product",
      company: "Company",
      contact: "Contact",
      legal: "Legal notice",
      privacy: "Privacy",
      rights: "All rights reserved.",
      madeIn: "Built for banks, insurers and telecom operators in Morocco.",
    },
    breadcrumbHome: "Home",
    onThisPage: "On this page",
  },

  home: {
    meta: {
      title: "Repody: on-premise, white-label document audit",
      description:
        "Repody extracts the data from your invoices, statements, contracts and files, checks it against your rules and returns a verdict. Installed on your servers, under your brand.",
    },
    hero: {
      title: "Your documents read, checked and decided, on your servers",
      lead: "Repody extracts every field from your invoices, statements and contracts in a single pass, applies your business rules and tells you what to review. You run it yourself, under your own brand.",
      note: "Perpetual licence · On-premise or private cloud · French and English",
    },
    replay: {
      label: "Live run",
      queue: "Queued",
      gpu: "GPU waking up",
      gpuDone: "GPU started",
      gpuHint: "The model resumes from a memory snapshot.",
      extract: "Extract · Invoice",
      rules: "Check 2 rules",
      save: "Save the report",
      verdict: "Rejected",
      verdictFacts: "1 of 2 rules passed · 4 fields · 1.9 s",
      fields: [
        { key: "invoice_number", value: "FAC-2026-0412", ok: true },
        { key: "supplier", value: "Atlas Logistique SARL", ok: true },
        { key: "net_amount", value: "MAD 48,500.00", ok: false },
        { key: "total", value: "MAD 58,800.00", ok: false },
      ],
      note: "Total ≠ net + 20% VAT",
      gpuTime: "15 s",
      extractTime: "1.5 s",
    },
    proof: [
      { value: "1", label: "pass from the document image to typed fields" },
      { value: "24", label: "field types, from dates to IBANs and tables" },
      { value: "30", label: "pages per run by default (configurable up to 99)" },
      { value: "0", label: "bytes of your documents leaving your network" },
    ],
    video: {
      title: "Repody in two minutes",
      caption:
        "One workflow end to end: describe the documents, write the rules, send a file, read the verdict.",
      soon: "Video coming soon",
    },
    how: {
      title: "From a pile of documents to a verdict",
      lead: "A workflow describes what you receive and what must be true. Repody does the rest, document after document.",
      steps: [
        {
          title: "Describe the documents",
          body: "Name each document you receive and the fields to read from it: exact text, amounts, dates, IBANs, lists, tables.",
        },
        {
          title: "Write the rules",
          body: "Compare fields, do arithmetic, cross-check two documents. Each rule rejects or flags.",
        },
        {
          title: "Send the files",
          body: "From the interface to test, or from your systems through the Core Spine REST API with an OIDC Bearer token.",
        },
        {
          title: "Read the verdict",
          body: "Passed, needs review or rejected, with every extracted value and the failing rule beside it.",
        },
      ],
    },
    compare: {
      title: "One pass instead of three",
      lead: "Classic pipelines turn the document into text, then Markdown, then ask a large model to guess. Every step loses information and adds time.",
      oldTitle: "Classic pipeline",
      oldSteps: ["OCR", "Markdown", "Large language model"],
      oldPoints: [
        "Three calls to pay for one document",
        "Layout and checkboxes get lost",
        "The model patches OCR errors without seeing the page",
        "Latencies add up",
      ],
      newTitle: "Repody",
      newSteps: ["Page image", "Repody VLM", "Typed fields"],
      newPoints: [
        "A specialised model reads the page image directly",
        "Output constrained by your schema: valid, typed JSON",
        "Tables, nested objects and lists understood as they are",
        "One call per document, several documents in parallel",
      ],
    },
    tour: {
      title: "What your teams use every day",
      lead: "A dense, calm interface built for operators who review hundreds of documents.",
      items: [
        {
          title: "A report for every run",
          body: "Every field on its own line with its status mark, the failing rule written beside it, the model's raw output one click away.",
          shot: "report",
          page: "platform",
          hash: "reports",
        },
        {
          title: "A no-code workflow builder",
          body: "Documents, fields and rules read like sentences. Rules are checked while you write them.",
          shot: "builder-claim",
          page: "platform",
          hash: "builder",
        },
        {
          title: "Cases & Four-Eyes governance",
          body: "Review pending cases, propose overrides as a Maker, approve or reject as an independent Checker, and inspect the hash-chained audit trail.",
          shot: "overview",
          page: "platform",
          hash: "cases",
        },
      ],
    },
    brand: {
      title: "Your brand, not ours",
      lead: "Name, logo, base colour, accent colour, contrast and corner radius: six settings, and the whole interface re-themes, light and dark. Text contrast is guaranteed by the engine whatever colour you pick.",
      pick: "Pick a brand",
      darkMode: "Dark mode",
      presets: ["Repody", "Bank", "Insurer", "Telecom"],
      mock: {
        title: "Files to review",
        rows: ["Bank statement · KYC", "Auto claim file", "Business contract"],
        status: ["Rejected", "Needs review", "Passed"],
        action: "Review",
      },
    },
    security: {
      title: "Secure and sovereign by design",
      lead: "Repody is built for regulated environments: your documents never leave your infrastructure, and every access goes through your identity provider.",
      items: [
        {
          title: "Your data stays with you",
          body: "Database, storage and model run inside your network. Nothing is sent to a third party.",
        },
        {
          title: "Your SSO, your roles",
          body: "OpenID Connect with Keycloak, PKCE S256, two-factor authentication for administrators, every sign-in kept 90 days, and five roles with 11 granular permissions.",
        },
        {
          title: "Row-level isolation & hash-chained audit",
          body: "PostgreSQL 18 FORCE ROW LEVEL SECURITY (NOBYPASSRLS) isolates every client account, and an append-only SHA-256 audit chain records every decision.",
        },
        {
          title: "Hardened containers",
          body: "Non-root users, read-only file systems, no privilege escalation, capped memory.",
        },
        {
          title: "Signed, verified images",
          body: "SBOM, provenance and a Sigstore signature on every release; the signature is verified before every deploy.",
        },
        {
          title: "No open ports",
          body: "Public traffic arrives through an outbound tunnel, administration through an identity-checked private network.",
        },
      ],
    },
    deploy: {
      title: "Installed where your data must stay",
      lead: "The same product, three ways to run it.",
      options: [
        {
          title: "One server",
          body: "Docker Compose on a Linux machine: the whole stack with its logs, error tracking and encrypted nightly backups, deployed automatically after a staging copy.",
        },
        {
          title: "Kubernetes or OpenShift",
          body: "A Helm chart with autoscaling, disruption budgets and network policies.",
        },
        {
          title: "Your GPU or a managed GPU",
          body: "The model runs on your graphics card or on a serverless GPU that switches off when idle.",
        },
      ],
    },
    engineering: {
      title: "Built like critical infrastructure",
      lead: "Every change goes through a chain of checks before it reaches a server. A release ships only when every one of them is green.",
      gates: [
        "Lint and format",
        "Type checks",
        "Architecture contracts",
        "Tests on PostgreSQL",
        "API contract",
        "Dead code",
        "Build",
        "Full stack boots",
        "Vulnerability scan",
        "SBOM and provenance",
        "Signing",
        "Staging and a real run",
        "The same images promoted",
      ],
    },
    industries: {
      title: "Built for industries that run on documents",
      items: [
        {
          title: "Banking",
          body: "Account opening, lending, compliance.",
          docs: ["Bank statements", "Proof of income", "Bank details (RIB)", "Pro forma invoices"],
          page: "banks",
        },
        {
          title: "Insurance",
          body: "Underwriting and claims handling.",
          docs: [
            "Accident reports",
            "Garage quotes and invoices",
            "Expert reports",
            "Certificates",
          ],
          page: "insurance",
        },
        {
          title: "Telecom",
          body: "Business subscriptions, purchasing, compliance.",
          docs: [
            "Subscription contracts",
            "Purchase orders",
            "Supplier invoices",
            "Company documents",
          ],
          page: "telecom",
        },
      ],
    },
    faq: {
      title: "Frequently asked questions",
      items: [
        {
          q: "Where are our documents stored?",
          a: "On your servers. Repody installs in your infrastructure (one server or a Kubernetes cluster) with its PostgreSQL database, S3-compatible object storage and model server. No document is sent to a third-party service.",
        },
        {
          q: "Do we need a GPU?",
          a: "The extraction model runs best on a 24 GB GPU (NVIDIA L4 or A10). Use your own, or a serverless GPU that only costs while runs are processing and starts in a few seconds.",
        },
        {
          q: "Which documents and languages?",
          a: "PDF, PNG, JPEG and WebP, up to 20 files and 25 MiB total per case/run. Default page caps are 30 pages per run on the hosted stack (configurable up to 99 pages per document); anything above the limit is refused before extraction runs. The model reads French, English and major European languages; the interface is in French and English.",
        },
        {
          q: "What accuracy should we expect?",
          a: "It depends on your documents. We measure it with you during a pilot, on your own files and rules, before any decision.",
        },
        {
          q: "Can we resell Repody under our brand?",
          a: "Yes. Name, logo and colours are set per deployment, without changing code. The licence covers white-label use.",
        },
        {
          q: "How do we integrate it?",
          a: "Through the Core Spine REST API authenticated by OIDC Bearer tokens: one POST sends the files (with Idempotency-Key support) and returns a pipeline id, a second GET reads the verdict and stage results.",
        },
        {
          q: "Who can see what?",
          a: "Access goes through your identity provider. Five roles (viewer, operator, checker, admin, platform admin) grant 11 precise permissions, with Four-Eyes Maker-Checker separation and PostgreSQL 18 FORCE ROW LEVEL SECURITY between client accounts.",
        },
        {
          q: "What happens if a server fails during a run?",
          a: "The run recovers by itself: Hatchet hands the task to another worker, a database restart is retried, and credits are settled once. Every database and every document is backed up, encrypted, each night to object storage, and restoring is tested.",
        },
        {
          q: "Can we offer Repody to our own clients?",
          a: "Yes. One installation serves several client companies, each strictly isolated by PostgreSQL 18 FORCE RLS. You invite their users, grant them credits (one per page extracted) and follow their usage from the admin area.",
        },
        {
          q: "How do updates work?",
          a: "Every release is built once, scanned, signed and run on a staging copy with a real document before it reaches production. You choose the version to deploy; its signature is verified before installation, and rolling back is the same command.",
        },
      ],
    },
    cta: {
      title: "See Repody on your own documents",
      lead: "A 30-minute demo, then a pilot on your files and your rules.",
    },
  },

  platform: {
    meta: {
      title: "Platform: IDP extraction, Fraud Shield, Four-Eyes cases and API",
      description:
        "Modular Core Spine platform: no-code workflow builder, 24 field types, cross-document rules, Fraud Shield document forensics, Four-Eyes Maker-Checker approvals, SHA-256 audit chains, and an OIDC Bearer REST API.",
    },
    hero: {
      title: "The whole platform, screen by screen",
      lead: "Repody covers the entire chain: describe the documents, write the rules, run, review, integrate. Every capability below exists in the product today.",
    },
    sections: [
      {
        id: "builder",
        title: "Workflow builder",
        lead: "A workflow describes the documents you receive, the fields to read and the rules to check. It is built without code, in three steps.",
        shot: "builder-documents",
        points: [
          {
            title: "Documents and fields",
            body: "Each document has a name and its list of fields. Cells are edited in place, like text.",
          },
          {
            title: "24 field types",
            body: "Exact or normalised text, numbers, integers, amounts, dates, times, durations, booleans, IBAN, BIC, email addresses, phone numbers, countries, languages, URLs, unit codes. Every simple type also comes as a list.",
          },
          {
            title: "Structures",
            body: "Lists of values, choices from a list (enum and multi-enum), nested objects and tables of rows with their columns.",
          },
          {
            title: "Model instructions",
            body: "Guidance specific to each document, on top of each field's description.",
          },
          {
            title: "Examples that teach",
            body: "Up to five worked examples per document, an input and the expected answer, show the model your layouts and conventions.",
          },
          {
            title: "Full transcription",
            body: "A document with no fields is transcribed whole into Markdown, tables included, and kept with the report.",
          },
          {
            title: "JSON template import",
            body: "Paste an existing JSON template: fields, types and structures are created at once.",
          },
          {
            title: "Draft and publish",
            body: "A workflow saves as a draft; publishing creates an immutable versioned snapshot. Every pipeline keeps the exact version it used.",
          },
        ],
      },
      {
        id: "rules",
        title: "Business rules",
        lead: "A rule says what must be true. It reads as a sentence: on these documents, passes when, if it fails.",
        shot: "builder-claim",
        points: [
          {
            title: "Ten operators",
            body: "Equals, not equals, greater, greater or equal, less, less or equal, in a list, not in a list, exists, is empty.",
          },
          {
            title: "Arithmetic",
            body: "Add, subtract, multiply or divide two number fields before comparing: “net + VAT = total”.",
          },
          {
            title: "Table aggregates",
            body: "Sum of rows, sum of filtered rows, count of filtered rows: to reconcile a total with its lines.",
          },
          {
            title: "One or two documents",
            body: "A rule checks one document, or compares two documents of the same file: accident report and invoice, contract and purchase order.",
          },
          {
            title: "Reject or flag",
            body: "A failure rejects the run, or flags it for human review. A reject rule that cannot be checked, because a value was not read, sends the run to review.",
          },
          {
            title: "Checked as you write",
            body: "Each condition shows the exact check the API will run, and errors appear before publishing.",
          },
        ],
      },
      {
        id: "runs",
        title: "Runs and live tracking",
        lead: "A run processes the files sent: extraction, rule checks, report. You watch it progress step by step.",
        shot: "builder-publish",
        points: [
          {
            title: "Tests from the builder",
            body: "Drop one file per document and run the workflow as it is on screen, without publishing it.",
          },
          {
            title: "Live timeline",
            body: "Queue and position, model start, each document's extraction, rules, saving: every step with its duration.",
          },
          {
            title: "GPU start made visible",
            body: "When the model was asleep, the step says so and shows the usual duration, instead of a silent wait.",
          },
          {
            title: "Documents in parallel",
            body: "A run's documents are extracted at the same time, within the limit set for the model server.",
          },
          {
            title: "Clear limits",
            body: "Up to 20 files and 25 MiB total per case/run, file type verified from magic bytes (PDF, PNG, JPEG, WebP), and documents above the page limit refused before extraction is billed.",
          },
          {
            title: "Runs that recover",
            body: "A worker that stops or a database that restarts mid-run: the run starts over by itself and is charged once. A run the queue lost is failed and its credits released.",
          },
        ],
      },
      {
        id: "reports",
        title: "Reports",
        lead: "The report says what happened in one line, then shows every value and every rule.",
        shot: "report",
        points: [
          {
            title: "A readable verdict",
            body: "Passed, needs review or rejected, with the rules passed, fields extracted, duration and source.",
          },
          {
            title: "Fields as a ledger",
            body: "Every field on its line with its mark: found, not found, failed. The rule at fault is written beside the value.",
          },
          {
            title: "Detailed rules",
            body: "Failures first, with their severity, the evaluated expression and the explanation.",
          },
          {
            title: "Raw model output",
            body: "The JSON returned by the model, as preview or source, ready to copy.",
          },
          {
            title: "Four-Eyes sign-off",
            body: "Approve, return to Maker, or reject with field overrides re-evaluated live by repody-rules.",
          },
          {
            title: "Truncated pages flagged",
            body: "If a document exceeds the page limit, the report says how many were read.",
          },
          {
            title: "The pages beside the values",
            body: "Each document's pages are shown next to its fields, rendered for the screen: a value is checked against its page at a glance.",
          },
          {
            title: "Where to look",
            body: "A field that a rule could not check is flagged, and the list names the rule: the reviewer knows where to look.",
          },
        ],
      },
      {
        id: "api",
        title: "Integration API",
        lead: "Your systems send documents and read verdicts through the Core Spine REST API authenticated by OIDC Bearer tokens.",
        shot: null,
        points: [
          {
            title: "Two calls",
            body: "POST sends the files and answers 202 with the pipeline id; GET reads its state and stage verdicts.",
          },
          {
            title: "OIDC Bearer authentication",
            body: "Every API call verifies your identity provider's JWT (issuer, audience, signature, roles, and client account).",
          },
          {
            title: "OpenAPI contract",
            body: "OpenAPI specification generated from the Core Spine code and checked in CI; the web interface derives its types from it.",
          },
          {
            title: "Controlled throughput",
            body: "Per-account concurrent pipeline caps, hourly Fraud Shield scan limits, and 1 MiB JSON / 25 MiB total upload caps protect the stack.",
          },
          {
            title: "Safe retries",
            body: "With an Idempotency-Key header, a retried request returns the pipeline it already started: a network error never processes or bills a document twice.",
          },
          {
            title: "RFC 9457 refusals",
            body: "Structured Problem Details errors: 402 when credits are exhausted, 413 for oversized payloads, 422 with sanitized field errors.",
          },
        ],
      },
      {
        id: "cases",
        title: "Cases & Four-Eyes governance",
        lead: "Every document upload creates an auditable case with Maker-Checker approvals and an immutable hash chain.",
        shot: "overview",
        points: [
          {
            title: "Maker-Checker separation",
            body: "Operators (Makers) propose field overrides and submit for review; independent Checkers (checker ≠ maker) approve, return, or reject.",
          },
          {
            title: "Live rule re-evaluation",
            body: "Every proposed override is re-evaluated through repody-rules before a Checker signs off.",
          },
          {
            title: "Modular workspace hub",
            body: "One workspace opens enabled modules (IDP Cases, Fraud Shield, Workflows, Admin) and highlights pending reviews.",
          },
          {
            title: "Hash-chained audit trail",
            body: "Every case action, override, and decision appends to a per-account SHA-256 chain with daily verification checkpoints.",
          },
        ],
      },
      {
        id: "fraud",
        title: "Fraud Shield forensics",
        lead: "Inspect PDFs and images for tampering before or alongside extraction, inside an isolated sandbox.",
        shot: null,
        points: [
          {
            title: "PDF revision forensics",
            body: "Detects incremental saves, post-signature edits, and hidden text changes across every revision of a PDF.",
          },
          {
            title: "Cryptographic signatures",
            body: "Verifies embedded PDF and PAdES-LTA signatures and flags broken seals, untrusted alterations, or suspicious fonts.",
          },
          {
            title: "Visual tampering & hidden text",
            body: "Finds whiteout overlays covering existing text, invisible text layers, and visual pixel diffs between revisions.",
          },
          {
            title: "Image & metadata inspection",
            body: "Checks PDF XMP and image EXIF metadata for editing software traces and timestamp paradoxes.",
          },
          {
            title: "Isolated RSS sandbox",
            body: "Each untrusted file runs in a Linux forkserver child process bounded by CPU, virtual memory, and an active RSS watchdog.",
          },
          {
            title: "Standalone or chained",
            body: "Run Fraud Shield on its own (fraud-only licence) or chain it ahead of IDP extraction inside one Core pipeline.",
          },
        ],
      },
      {
        id: "admin",
        title: "Clients, users and credits",
        lead: "One installation serves several client companies, strictly isolated by PostgreSQL 18 FORCE RLS.",
        shot: null,
        points: [
          {
            title: "Client companies",
            body: "A client is a group in your identity provider. PostgreSQL 18 FORCE ROW LEVEL SECURITY ensures each account only ever reads its own rows.",
          },
          {
            title: "Users and five roles",
            body: "Invite users by email, assign roles (viewer, operator, checker, admin, platform admin), reset passwords, or disable accounts from the admin area.",
          },
          {
            title: "Credits by the page",
            body: "One credit is one page extracted by the model. A pipeline holds its estimate when it starts and settles exact pages read.",
          },
          {
            title: "No surprise bills",
            body: "A run the account cannot cover is refused with 402 before extraction starts.",
          },
          {
            title: "Usage tracking",
            body: "Follow credits granted, held, and consumed per client account from the admin workspace.",
          },
          {
            title: "Access requests",
            body: "Prospects ask for an account from your public site, protected by Cloudflare Turnstile; you approve them into a client in one step.",
          },
          {
            title: "Tamper-evident audit log",
            body: "Every admin and case action enters an append-only SHA-256 hash chain verifiable on demand.",
          },
          {
            title: "Shared examples",
            body: "Example workflows every client can read and duplicate, without changing the shared template.",
          },
        ],
      },
      {
        id: "experience",
        title: "An interface for daily work",
        lead: "Every detail serves operators who spend their day in the tool.",
        shot: "workflows",
        points: [
          {
            title: "Command palette",
            body: "⌘K or / to jump to any workflow, recent run or page, and to create a workflow.",
          },
          {
            title: "Two languages",
            body: "French and English, local date and number formats, the reader's time zone.",
          },
          {
            title: "Light, dark or system",
            body: "The theme follows your choice or your computer's.",
          },
          {
            title: "Keyboard first",
            body: "Keyboard navigation, visible focus, checked contrast, reduced motion when your system asks for it.",
          },
          { title: "Mobile", body: "Every page stays usable on a phone." },
          {
            title: "Bulk delete",
            body: "Select several workflows and archive them together, with confirmation.",
          },
        ],
      },
    ],
    typesTitle: "The 24 field types",
    operatorsTitle: "Operators and arithmetic",
    operatorsLead: "What a condition can check, and what it can calculate before comparing.",
    operators: [
      { symbol: "==", label: "equals" },
      { symbol: "!=", label: "does not equal" },
      { symbol: ">", label: "greater than" },
      { symbol: ">=", label: "greater than or equal to" },
      { symbol: "<", label: "less than" },
      { symbol: "<=", label: "less than or equal to" },
      { symbol: "IN", label: "in the list" },
      { symbol: "NOT_IN", label: "not in the list" },
      { symbol: "EXISTS", label: "present" },
      { symbol: "IS_EMPTY", label: "empty" },
    ],
    computeTitle: "Calculations",
    compute: [
      { symbol: "+ − × ÷", label: "between two numeric fields" },
      { symbol: "sum_rows", label: "sum of a table column" },
      { symbol: "sum_rows_where", label: "sum of the rows that meet a condition" },
      { symbol: "count_rows_where", label: "number of rows that meet a condition" },
    ],
    listNote: "Every simple type also comes as a list: several dates, several amounts.",
    apiExample: {
      title: "Two calls",
      send: "Send the files",
      read: "Read the verdict",
    },
  },

  security: {
    meta: {
      title: "Security: identity, RLS isolation, audit chains, supply chain",
      description:
        "Keycloak 26 OIDC with two-factor for administrators, five roles and 11 permissions, PostgreSQL 18 FORCE RLS, SHA-256 audit hash chains, sandboxed forensics, hardened containers, and five signed images.",
    },
    hero: {
      title: "Security is not a product option",
      lead: "Repody handles sensitive documents: statements, contracts, identity papers. Every layer is designed so this data stays with you and is seen only by the right people.",
    },
    posture:
      "Repody gives you the technical means to meet your obligations (Law 09-08 and the CNDP, Bank Al-Maghrib, ACAPS or ANRT requirements): data hosted with you, access controlled by your identity provider, traceability. Compliance of your processing remains your responsibility; Repody is not certified by these authorities.",
    groups: [
      {
        id: "identity",
        title: "Identity and access",
        points: [
          {
            title: "OpenID Connect",
            body: "Sign-in with Keycloak (or your OIDC provider), authorization code flow with PKCE S256.",
          },
          {
            title: "Two-factor authentication",
            body: "TOTP required for the admin account from the first sign-in, password changed immediately.",
          },
          {
            title: "Five roles, eleven permissions",
            body: "Viewer, operator (Maker), checker, admin and platform admin; granular permissions across cases, workflows, Four-Eyes approvals, audit verification, credits and clients.",
          },
          {
            title: "Checked on every call",
            body: "Every API request verifies the token (issuer, audience, signature) and the permission it needs.",
          },
          {
            title: "Safe session refresh",
            body: "Tokens are refreshed on the server; simultaneous requests share a single refresh.",
          },
          {
            title: "Isolated admin console",
            body: "The Keycloak console has its own hostname behind Cloudflare Access; the public domain only exposes the application realm.",
          },
          {
            title: "Sign-ins on record",
            body: "Sign-ins, failures and admin changes are kept 90 days; an account locks after 10 failed attempts.",
          },
          {
            title: "PostgreSQL 18 FORCE RLS",
            body: "The runtime database role has NOBYPASSRLS and every tenant table enforces row-level security policies per client account.",
          },
        ],
      },
      {
        id: "application",
        title: "Application",
        points: [
          {
            title: "Tamper-evident audit chain",
            body: "Every decision appends to a per-account SHA-256 hash chain guarded by an append-only database trigger and daily checkpoints.",
          },
          {
            title: "Checked uploads",
            body: "File count (20), total size (25 MiB) and magic bytes verified on entry; private S3 object storage.",
          },
          {
            title: "Sandboxed forensics",
            body: "Fraud Shield parses untrusted PDFs and images in a Linux forkserver child bounded by CPU, memory and an active RSS watchdog.",
          },
          {
            title: "Quotas and rate limits",
            body: "Per-account concurrent pipeline caps, hourly Fraud Shield limits, and a 1 MiB global JSON body limit.",
          },
          {
            title: "Logs without secrets",
            body: "Structured JSON logs, without tokens, passwords or document contents.",
          },
          {
            title: "RFC 9457 errors",
            body: "Errors returned to clients describe the problem without leaking stack traces or validated input payloads.",
          },
          {
            title: "Offline Ed25519 licensing",
            body: "Module entitlements (IDP, Fraud Shield, or both) verify locally with zero phone-home calls.",
          },
          {
            title: "A protected public form",
            body: "Access requests pass Cloudflare Turnstile and a per-network limit; only a one-way SHA-256 fingerprint of the address is kept.",
          },
        ],
      },
      {
        id: "infrastructure",
        title: "Infrastructure",
        points: [
          {
            title: "Hardened containers",
            body: "Non-root users, read-only root file systems, no privilege escalation, capped memory for every service.",
          },
          {
            title: "No public ports",
            body: "Web traffic arrives through an outbound Cloudflare tunnel; the firewall only accepts the private admin network.",
          },
          {
            title: "Identity-checked admin access",
            body: "SSH over Tailscale: access granted by policy, tested automatically, no shared keys.",
          },
          {
            title: "Deploys without standing secrets",
            body: "The deploy pipeline authenticates through identity federation (OIDC), not a stored key.",
          },
          {
            title: "Kubernetes",
            body: "Network policies, disruption budgets, external secrets (External Secrets with Vault).",
          },
          {
            title: "System updates",
            body: "Automatic security updates on the server, base images tracked and updated.",
          },
          {
            title: "Backups off the server",
            body: "Every database and every document, encrypted each night to object storage; the restore is tested on the real backups.",
          },
          {
            title: "Staging before production",
            body: "Every change runs on a separate staging stack, with a real document, before a release reaches production.",
          },
        ],
      },
      {
        id: "supply-chain",
        title: "Software supply chain",
        points: [
          {
            title: "Vulnerability scanning",
            body: "Trivy scans the code and every image; a high or critical finding blocks the release.",
          },
          {
            title: "SBOM and provenance",
            body: "Every published image carries its software bill of materials and provenance attestation.",
          },
          {
            title: "Sigstore signing",
            body: "Images are signed keylessly (cosign, OIDC identity) and the signature is verified before every deploy and promotion.",
          },
          {
            title: "Pinned dependencies",
            body: "Images by digest, CI actions by commit; Dependabot proposes every update after a few days' delay.",
          },
          {
            title: "Weekly scans",
            body: "The released code is scanned again every week; an accepted finding carries its reason and an end date.",
          },
          {
            title: "Immutable releases",
            body: "A release promotes, by digest, the exact images staging tested; nothing is rebuilt.",
          },
        ],
      },
    ],
  },

  architecture: {
    meta: {
      title: "Architecture: components, model, scaling",
      description:
        "Next.js, FastAPI, Hatchet workers, PostgreSQL, S3 storage, Keycloak and an external vLLM model server: Repody's architecture and how it scales.",
    },
    hero: {
      title: "A simple architecture, built to last",
      lead: "Standard components, each in its place: an interface, an API, workers, a database, storage, an identity provider and a model server you control.",
    },
    diagram: {
      user: "Operators",
      client: "Your systems",
      web: "Web interface",
      webTech: "Next.js 16 · Stateless BFF",
      api: "Core Spine API",
      apiTech: "FastAPI · RFC 9457",
      workers: "Durable workers",
      workersTech: "Hatchet · Core · IDP · Fraud",
      db: "Database",
      dbTech: "PostgreSQL 18 · RLS",
      storage: "Object storage",
      storageTech: "S3-compatible",
      idp: "Identity",
      idpTech: "Keycloak 26 · OIDC",
      model: "Model server",
      modelTech: "vLLM · Repody VLM",
      userTech: "Browser",
      clientTech: "REST · OIDC Bearer",
    },
    groups: [
      {
        id: "components",
        title: "Components",
        points: [
          {
            title: "Web interface",
            body: "Server-rendered Next.js; every request goes through a proxy that attaches the user's token.",
          },
          {
            title: "Core Spine API",
            body: "Single FastAPI control plane (services/core) with enforced Clean Architecture layers: API, application, schemas, domain and infrastructure.",
          },
          {
            title: "Stateless product workers",
            body: "Hatchet orchestrates durable pipelines across Core, IDP extraction (services/idp) and Fraud Shield forensics (services/fraud) — stateless workers with zero database credentials.",
          },
          {
            title: "PostgreSQL 18",
            body: "Cases, workflows, pipelines, Four-Eyes approvals and SHA-256 audit chains with FORCE RLS; Alembic runs under a dedicated migrator role.",
          },
          {
            title: "Object storage",
            body: "Uploaded files, in S3-compatible storage (SeaweedFS included, or your own).",
          },
          {
            title: "Keycloak",
            body: "Optimised image, production realm built in, settings injected at start-up.",
          },
        ],
      },
      {
        id: "model",
        title: "The extraction model",
        points: [
          {
            title: "Repody VLM",
            body: "A vision model specialised in structured extraction: it receives the page images and a JSON template, and returns the fields.",
          },
          {
            title: "Served by vLLM",
            body: "OpenAI-compatible API, speculative decoding, full weights; the model server stays outside the product, on your GPU or a managed one.",
          },
          {
            title: "Sharp pages, image second-read",
            body: "PDF pages render at 170 DPI and small photos are upscaled to 3 megapixels. Images are read twice by default (configurable to all documents) so disagreements trigger review. Page caps default to 30 per run on the hosted stack (configurable up to 99 per document).",
          },
          {
            title: "GPU on demand",
            body: "In managed mode, the GPU switches off after ten minutes without requests and resumes from a memory snapshot in seconds; one container at most.",
          },
          {
            title: "Start-up announced",
            body: "Before extracting, the worker checks whether the model is awake; if not, the run shows “GPU waking up”.",
          },
          {
            title: "Measured",
            body: "On a 24 GB GPU: about 1.5 s for a one-page invoice, 6 to 10 s for five pages, 30 to 45 s for twenty; a start from the memory snapshot takes about 15 s.",
          },
        ],
      },
      {
        id: "scale",
        title: "Scale and resilience",
        points: [
          {
            title: "Independent workers",
            body: "Add workers without touching the API; on Kubernetes, the API and workers autoscale (HPA).",
          },
          {
            title: "Atomic claiming",
            body: "A run is processed once, even when several workers receive it.",
          },
          {
            title: "Recovery without a person",
            body: "A worker that stops hands its run to another, which starts it over; a database restart is retried; a run past its time limit, or lost by the queue, is failed with the reason and its credits settled.",
          },
          {
            title: "Admission control",
            body: "Per-account concurrent pipeline limits and hourly Fraud Shield quotas prevent noisy neighbours from starving shared workers.",
          },
          {
            title: "Bounded concurrency",
            body: "Requests to the model and rendered pages in memory are capped, so neither the GPU nor a worker is overloaded, and clients take turns so one bulk upload cannot hold every worker.",
          },
          {
            title: "Highly available PostgreSQL",
            body: "On Kubernetes: CloudNativePG with a connection pooler and scheduled backups.",
          },
        ],
      },
      {
        id: "observability",
        title: "Observability",
        points: [
          {
            title: "Structured logs",
            body: "JSON, each line carrying the id of the run concerned.",
          },
          {
            title: "Traces",
            body: "OpenTelemetry from the API to the workers, collected by an OpenTelemetry Collector.",
          },
          {
            title: "Logs, errors and alerts",
            body: "Logs searchable in Grafana (Loki, Alloy), errors with their stack trace in Bugsink, alerts on errors and on a missed backup, all on your servers.",
          },
          {
            title: "Query statistics",
            body: "Every database query is measured (pg_stat_statements), and slow ones are logged without their values, which can be client data.",
          },
          {
            title: "Health probes",
            body: "Separate liveness and readiness, so the orchestrator knows when to restart and when to wait.",
          },
          {
            title: "Operations view",
            body: "Live queue status in the interface; runs, workers and schedules in the queue's own dashboard.",
          },
        ],
      },
    ],
    flow: {
      title: "The life of a pipeline",
      lead: "From the file received to the audited decision, what happens at each step.",
      steps: [
        {
          title: "Intake",
          body: "Core Spine verifies the OIDC Bearer token, checks file count, 25 MiB total size and magic bytes, stores artifacts in S3 and answers 202.",
        },
        {
          title: "Durable dispatch",
          body: "Core persists the case and pipeline in PostgreSQL 18 (FORCE RLS) and triggers the Hatchet durable workflow.",
        },
        {
          title: "Forensics (optional)",
          body: "Stateless Fraud Shield workers inspect PDF revisions, signatures, whiteouts and EXIF inside an RSS-bounded sandbox.",
        },
        {
          title: "Extraction",
          body: "Stateless IDP workers render PDF pages at 170 DPI (or 3 MP for small photos), call the vLLM server in parallel and double-read images by default.",
        },
        {
          title: "Rules",
          body: "Core evaluates repody-rules deterministically across extracted values, within one document or across several.",
        },
        {
          title: "Four-Eyes & audit",
          body: "Flagged cases enter Maker-Checker review; every decision appends to the per-account SHA-256 audit chain.",
        },
      ],
    },
    decisions: {
      title: "Written decisions",
      lead: "Every architecture choice has its record in the repository, with the context and the alternatives set aside.",
      items: [
        {
          adr: "016",
          title: "Core-only v2.0 hardening",
          body: "Single Core Spine HTTP API, stateless IDP & Fraud Hatchet workers, PostgreSQL 18 FORCE RLS, Four-Eyes approvals and SHA-256 audit chains.",
        },
        {
          adr: "015",
          title: "Core-only data ownership",
          body: "One PostgreSQL database owned by Core Spine; product workers hold zero database credentials.",
        },
        {
          adr: "014",
          title: "Modular Core & product workers",
          body: "IDP extraction and Fraud Shield run as independent, toggleable Hatchet worker pools.",
        },
        {
          adr: "013",
          title: "Offline Ed25519 licensing",
          body: "Signed module entitlements verified locally with a soft grace period and zero external calls.",
        },
        {
          adr: "005",
          title: "External inference",
          body: "The model server stays outside the chart: your GPU or a managed one.",
        },
        {
          adr: "012",
          title: "The hosted service on one server",
          body: "Docker Compose on a VPS with a staging copy beside it and the model on a managed GPU; Kubernetes stays for client installations.",
        },
      ],
    },
  },

  deployment: {
    meta: {
      title: "On-premise deployment and white label",
      description:
        "Repody installs on one server with Docker Compose or on Kubernetes and OpenShift with Helm, with your GPU or a managed one, under your brand.",
    },
    hero: {
      title: "On your servers, under your name",
      lead: "Repody is licensed and installed in your infrastructure. You keep the data, the access, the versions and the brand.",
    },
    options: [
      {
        id: "server",
        title: "One server",
        body: "To start fast or for moderate volumes.",
        points: [
          "Docker Compose: interface, API, workers, PostgreSQL, Hatchet, storage, Keycloak, tunnel",
          "Every service with its health check and memory limit",
          "Migrations applied automatically before start-up",
          "Deployed by the pipeline after a staging copy, signature verified, rollback in one command",
          "Logs, error tracking and alerts on the same server, behind your access control",
          "Encrypted nightly backups to object storage, with a tested restore",
        ],
      },
      {
        id: "kubernetes",
        title: "Kubernetes or OpenShift",
        body: "For high availability and large volumes.",
        points: [
          "Helm chart: API, interface, workers, migration job, ingress",
          "Autoscaling, disruption budgets, network policies",
          "CloudNativePG with pooler and scheduled backups",
          "External secrets with Vault, Argo CD application included",
        ],
      },
      {
        id: "gpu",
        title: "The model, wherever you want",
        body: "The model server is separate from the product.",
        points: [
          "Your GPU: vLLM or any OpenAI-compatible server",
          "Managed serverless GPU: billed by the second, off when idle",
          "One address and key setting on the Repody side",
          "The product works the same either way",
        ],
      },
    ],
    brand: {
      title: "White label",
      lead: "Six variables per deployment are enough. The theme engine derives every shade of the interface from your colours, light and dark, and checks contrast.",
      vars: [
        { name: "REPODY_BRAND_NAME", body: "The product name shown everywhere" },
        {
          name: "REPODY_BRAND_LOGO_URL",
          body: "Your logo, in the sidebar and on the sign-in page",
        },
        { name: "REPODY_BRAND_BASE", body: "The neutral colour that tints surfaces and text" },
        { name: "REPODY_BRAND_ACCENT", body: "The colour of actions, focus and selection" },
        { name: "REPODY_BRAND_CONTRAST", body: "From 30 (soft) to 100 (crisp)" },
        { name: "REPODY_BRAND_RADIUS", body: "Corner radius, 0 to 12 px" },
      ],
      guarantee:
        "Text stays readable whatever the colour: the engine targets WCAG AA and darkens an accent that is too light rather than make a button unreadable; this is tested automatically on very different brands.",
    },
    box: {
      title: "What you get",
      items: [
        "Five signed container images: Core Spine, IDP worker, Fraud Shield worker, Web shell and Keycloak",
        "The production Docker Compose file and its configuration template",
        "The Helm chart and production value examples",
        "CloudNativePG, External Secrets and Argo CD manifests",
        "Logging, error tracking and alert rules, ready to run (Loki, Alloy, Grafana, Bugsink)",
        "The encrypted backup and restore tool (restic)",
        "The model server, ready to deploy",
        "Installation, operations and troubleshooting documentation",
        "Architecture decision records and lifecycle diagrams",
      ],
    },
    steps: {
      title: "The installation path",
      items: [
        {
          title: "Prepare the server",
          body: "Docker from its official repository, automatic updates, a deploy user.",
        },
        {
          title: "Connect the network",
          body: "Private admin network, a tunnel for public traffic, firewall closed.",
        },
        {
          title: "Fill in the secrets",
          body: "One .env file: passwords, addresses, brand. Nothing is written in code.",
        },
        {
          title: "Deploy a release",
          body: "The pipeline verifies the signature, sends the configuration, starts and waits until everything is healthy.",
        },
        {
          title: "First sign-in",
          body: "The admin changes the password and turns on two-factor authentication.",
        },
      ],
    },
  },

  engineering: {
    meta: {
      title: "Engineering and DevSecOps",
      description:
        "Complete continuous integration, security scans, SBOM, provenance, Sigstore signing and verified deployment: how Repody is built, tested and shipped.",
    },
    hero: {
      title: "How Repody is built and shipped",
      lead: "A product is only as good as the way it changes. Every change goes through a chain of automatic checks; every release is built, scanned, signed, verified and then deployed.",
    },
    stages: [
      {
        id: "ci",
        title: "Continuous integration",
        lead: "On every change, only the touched parts are checked, but completely.",
        gates: [
          { name: "Change detection", detail: "Jobs only run for the code that changed." },
          { name: "Ruff", detail: "Formatting and linting of the Python backend." },
          { name: "Pyright", detail: "Strict static typing of the backend." },
          {
            name: "Architecture contracts",
            detail: "import-linter checks that each layer only imports what it is allowed to.",
          },
          {
            name: "Pytest",
            detail: "Unit and integration tests on a real PostgreSQL, Alembic migrations included.",
          },
          {
            name: "API contract",
            detail:
              "The OpenAPI specification is regenerated and compared; so are the interface's types.",
          },
          { name: "Oxlint and Oxfmt", detail: "Formatting and linting of the interface." },
          { name: "TypeScript", detail: "Strict typing of the interface." },
          { name: "Bun test", detail: "Interface tests, including the theme engine's contrast." },
          { name: "knip", detail: "No unused file, export or dependency." },
          {
            name: "Deployment checks",
            detail: "Helm chart, kustomize, bake and Compose validated; docs and links checked.",
          },
          {
            name: "Build and boot",
            detail: "The images are built and the whole stack starts in containers.",
          },
        ],
      },
      {
        id: "security",
        title: "Security",
        lead: "A dedicated pipeline scans the code and the images.",
        gates: [
          { name: "Trivy, repository", detail: "Dependencies, secrets and configuration scanned." },
          { name: "Trivy, images", detail: "Every built image is scanned." },
          { name: "Blocking", detail: "A high or critical vulnerability fails the pipeline." },
          {
            name: "Every week",
            detail:
              "The scans run again each week on the released code, so a new vulnerability is found without waiting for a change.",
          },
          {
            name: "Dated exceptions",
            detail:
              "An accepted finding carries its reason and an end date; past it, the pipeline fails again.",
          },
        ],
      },
      {
        id: "release",
        title: "Release",
        lead: "Every master commit is built once, signed and run on staging; a version tag promotes those exact images to production.",
        gates: [
          {
            name: "Built once",
            detail: "Images are built and signed only for a master commit whose tests passed.",
          },
          { name: "Docker Bake", detail: "All five platform images built together, with cache." },
          { name: "SBOM and provenance", detail: "BuildKit attestations attached to every image." },
          {
            name: "cosign signing",
            detail: "Keyless signature, bound to the pipeline's OIDC identity.",
          },
          { name: "Helm values", detail: "Digests published for Kubernetes deployments." },
          {
            name: "Promotion",
            detail:
              "A version tag checks the master signature and adds the version to the same digests: nothing is rebuilt.",
          },
        ],
      },
      {
        id: "deploy",
        title: "Deployment",
        lead: "Every release goes to staging first, then to production, checked at every step.",
        gates: [
          {
            name: "Protected environment",
            detail: "Production deploys go through a dedicated GitHub environment.",
          },
          {
            name: "Signature verification",
            detail: "All five images are verified by digest before anything happens.",
          },
          {
            name: "Private network",
            detail:
              "The pipeline joins the admin network through identity federation, no stored key.",
          },
          {
            name: "Waited start",
            detail: "Docker Compose waits until every service is healthy, ten minutes at most.",
          },
          {
            name: "Public check",
            detail: "The pipeline checks the application answers from the internet.",
          },
          { name: "Backup first", detail: "Every database is dumped before anything changes." },
          {
            name: "A real run",
            detail:
              "The pipeline sends a real document through extraction on the GPU and checks the report, the credits and the isolation.",
          },
          {
            name: "Rollback",
            detail: "Redeploying the previous release is the same command, rehearsed on staging.",
          },
        ],
      },
    ],
    practices: {
      title: "Day to day",
      items: [
        {
          title: "Typed everywhere",
          body: "Strict Python and TypeScript; the interface derives its types from the API.",
        },
        {
          title: "Tracked dependencies",
          body: "Dependabot on npm, Python, Docker, Compose and actions, with a few days' delay before a release is proposed; everything pinned.",
        },
        {
          title: "Checked documentation",
          body: "Guides, commands and links checked on every change.",
        },
        {
          title: "Written decisions",
          body: "Architecture choices have their record, with context and alternatives.",
        },
        {
          title: "Full local environment",
          body: "The whole modular platform (Core, IDP, Fraud, Web, Postgres 18, Hatchet, SeaweedFS, Keycloak) starts in one command.",
        },
        {
          title: "Design system",
          body: "Tokens, components and interface rules documented and applied everywhere.",
        },
        {
          title: "Failure drills",
          body: "Workers killed, the database and the queue restarted mid-run, rollbacks rehearsed: on staging, with real runs.",
        },
        {
          title: "Measured, not assumed",
          body: "Queries timed on half a million runs; memory and the model's real token counts measured under load.",
        },
      ],
    },
  },

  solutions: {
    banks: {
      meta: {
        title: "Banking: KYC, lending and document compliance",
        description:
          "Repody reads bank statements, proof of income and file documents, checks their consistency and flags what needs review, on the bank's own infrastructure.",
      },
      hero: {
        title: "Banking files checked in minutes",
        lead: "Account opening, lending, compliance: the same documents come back every day. Repody extracts their data, checks their consistency and lets your teams focus on the cases that deserve it.",
      },
      docs: [
        "Bank statements",
        "Payslips and income certificates",
        "Bank details (RIB)",
        "Tax notices",
        "Invoices and pro forma",
        "Articles and company registrations",
      ],
      cases: [
        {
          title: "Account opening",
          body: "Holder, IBAN, period and balances of a statement, compared with the opening form.",
        },
        {
          title: "Loan underwriting",
          body: "Declared income, payslips and statements reconciled; a gap is flagged before committee.",
        },
        {
          title: "Compliance checks",
          body: "Missing documents, expired dates, inconsistent amounts: every file goes through the same rules.",
        },
      ],
      rules: [
        "The statement is less than three months old",
        "The statement holder matches the customer",
        "The payslip salary matches the statement transfers",
        "The IBAN is present and valid",
      ],
      posture:
        "Banking data stays in the bank's information system: Repody installs on your servers, behind your identity provider.",
    },
    insurance: {
      meta: {
        title: "Insurance: claims and underwriting",
        description:
          "Repody reads accident reports, quotes, invoices and expert reports, cross-checks the documents of a claim file and flags inconsistencies, on the insurer's own infrastructure.",
      },
      hero: {
        title: "Consistent claim files before they are paid",
        lead: "A claim file brings together several documents that must tell the same story. Repody reads them all and checks that they agree.",
      },
      docs: [
        "Accident reports",
        "Garage quotes and invoices",
        "Expert reports",
        "Insurance certificates",
        "Vehicle registrations",
        "Medical invoices",
      ],
      cases: [
        {
          title: "Claims handling",
          body: "The vehicle on the report is the one on the invoice, dates follow each other, amounts are consistent.",
        },
        {
          title: "Underwriting",
          body: "Data from attached documents feeds the file without retyping.",
        },
        {
          title: "Fraud prevention",
          body: "Gaps between documents are flagged systematically, not by the luck of a re-read.",
        },
      ],
      rules: [
        "Same registration on the report and the invoice",
        "The invoice is dated after the accident",
        "The invoice amount does not exceed the quote",
        "The certificate covers the accident date",
      ],
      posture:
        "Policyholders' files stay with the insurer: Repody installs on your servers, with your roles and identity provider.",
    },
    telecom: {
      meta: {
        title: "Telecom: contracts, purchasing and supporting documents",
        description:
          "Repody reads subscription contracts, purchase orders and supplier invoices, checks signatures, amounts and company identifiers, on the operator's own infrastructure.",
      },
      hero: {
        title: "Contracts and purchases checked at scale",
        lead: "Business subscriptions, purchasing, regulatory files: high volumes and very varied documents. Repody processes them at the pace of your flows.",
      },
      docs: [
        "Subscription contracts",
        "Purchase orders",
        "Supplier invoices",
        "Company documents",
        "Delivery notes",
        "Certificates",
      ],
      cases: [
        {
          title: "Business subscriptions",
          body: "Company name, ICE, plan and monthly fee extracted from the contract; an unsigned contract is rejected.",
        },
        {
          title: "Accounts payable",
          body: "Invoice, purchase order and delivery reconciled before payment.",
        },
        {
          title: "Regulatory files",
          body: "Complete, up-to-date documents, checked against the same rules every time.",
        },
      ],
      rules: [
        "The contract is signed",
        "The ICE is present",
        "The invoice total equals the purchase order's",
        "The sum of lines equals the net total",
      ],
      posture:
        "Subscriber and supplier data stays with the operator: Repody installs on your servers.",
    },
    labels: {
      docs: "Documents handled",
      cases: "Use cases",
      rules: "Example rules",
      posture: "Your data",
    },
  },

  contact: {
    meta: {
      title: "Request access",
      description:
        "An account on Repody with credits to try it on your own documents, then a pilot.",
    },
    title: "Let's see Repody on your documents",
    lead: "Tell us which documents you handle and what you want to check. We get back to you within two business days.",
    form: {
      name: "Name",
      email: "Work email",
      company: "Company",
      sector: "Industry",
      sectors: ["Banking", "Insurance", "Telecom", "Other"],
      message: "Your documents and needs",
      placeholder:
        "For example: 3,000 bank statements a month for account opening, checking the holder and the period.",
      submit: "Send the request",
      note: "We reply within two business days with your account.",
      subject: "Repody access request",
      consent:
        "I agree that Repody contacts me about this request. My details are kept only for it (see the privacy page).",
      sending: "Sending…",
      sent: "Thank you: your request is received. We reply within two business days.",
      failed: "The request could not be sent. Try again, or write to us:",
      tooMany: "Too many requests from this network. Try again in an hour, or write to us:",
      robot: "Confirm you are not a robot, then send again.",
    },
    next: {
      title: "What happens next",
      items: [
        "A 30-minute call to understand your documents and rules",
        "A demo on documents close to yours",
        "A pilot on your files, in your environment or an isolated one",
        "A licence and support proposal",
      ],
    },
    direct: "Or write to us directly:",
  },

  legal: {
    meta: { title: "Legal notice", description: "Legal notice for repody.com." },
    title: "Legal notice",
    body: [
      "The repody.com website presents the Repody platform.",
      "For any question about the site, write to the address on the contact page.",
      "Names and trademarks mentioned belong to their respective owners.",
    ],
  },
  privacy: {
    meta: { title: "Privacy", description: "How repody.com handles your data." },
    title: "Privacy",
    body: [
      "This site sets no tracking cookies and uses no third-party analytics.",
      "The access request form sends your name, work email, company, industry and message to Repody's servers, only once you tick the consent box and send it. We use them only to answer the request and open your account, and never share them.",
      "To stop automated spam, the form uses Cloudflare Turnstile (a check that runs in your browser) and keeps a one-way fingerprint (SHA-256) of your network address, never the address itself, to limit how many requests one network sends.",
      "A declined request is deleted after 90 days. An approved one stays with your account for as long as you use Repody.",
      "Under Law 09-08, you can ask to access, correct or delete your data at the contact address.",
    ],
  },
};
