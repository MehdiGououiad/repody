import { describe, expect, it } from "bun:test";
import { initials } from "@/lib/auth/account";
import { acceptsIntegrationCredential, safeCallbackUrl } from "@/lib/auth/public-paths";

describe("initials", () => {
  it("use the name, else the email", () => {
    expect(initials({ name: "Ada Lovelace", email: null })).toBe("AL");
    expect(initials({ name: null, email: "grace@example.com" })).toBe("GR");
  });
});

describe("workflow API keys", () => {
  it("start a run and read it, and nothing else", () => {
    expect(acceptsIntegrationCredential("POST", "/api/v1/workflows/wf-1/runs")).toBe(true);
    expect(acceptsIntegrationCredential("GET", "/api/v1/runs/run-1")).toBe(true);
    expect(acceptsIntegrationCredential("GET", "/api/v1/workflows/wf-1/runs")).toBe(false);
    expect(acceptsIntegrationCredential("DELETE", "/api/v1/runs/run-1")).toBe(false);
    expect(acceptsIntegrationCredential("GET", "/api/v1/runs/run-1/extra")).toBe(false);
    expect(acceptsIntegrationCredential("GET", "/api/v1/audits/run-1")).toBe(false);
    expect(acceptsIntegrationCredential("GET", "/api/v1/workflows")).toBe(false);
  });
});

describe("Core integration access tokens", () => {
  it("are forwarded on the run, artifact, and credit routes", () => {
    expect(acceptsIntegrationCredential("GET", "/api/core/v1/credits/usage")).toBe(true);
    expect(acceptsIntegrationCredential("POST", "/api/core/v1/credits/grants")).toBe(true);
    expect(acceptsIntegrationCredential("POST", "/api/core/v1/credits/usage")).toBe(false);
    expect(acceptsIntegrationCredential("GET", "/api/core/v1/credits/grants")).toBe(false);
    expect(acceptsIntegrationCredential("POST", "/api/core/v1/workflows/wf-1/runs")).toBe(true);
    expect(acceptsIntegrationCredential("GET", "/api/core/v1/pipelines/pipe-1")).toBe(true);
    expect(acceptsIntegrationCredential("GET", "/api/core/v1/cases/case-1/artifacts/art-1")).toBe(
      true,
    );
    expect(acceptsIntegrationCredential("POST", "/api/core/v1/workflows/wf-1/publish")).toBe(false);
    expect(acceptsIntegrationCredential("POST", "/api/core/v1/pipelines/pipe-1/cancel")).toBe(
      false,
    );
    expect(acceptsIntegrationCredential("GET", "/api/core/v1/cases/case-1")).toBe(false);
    expect(
      acceptsIntegrationCredential("GET", "/api/core/v1/cases/case-1/artifacts/art-1/extra"),
    ).toBe(false);
  });
});

describe("the callback after signing in", () => {
  const backslash = String.fromCharCode(92);

  it("keeps a path of this site", () => {
    expect(safeCallbackUrl("/audits/run-1?tab=rules#r2")).toBe("/audits/run-1?tab=rules#r2");
    expect(safeCallbackUrl("/workflows")).toBe("/workflows");
  });

  it("never leaves the site, however the path is written", () => {
    for (const raw of [
      "//evil.example",
      `/${backslash}evil.example`,
      `/${backslash}/evil.example`,
      "/\t/evil.example",
      "/\n/evil.example",
      "https://evil.example/",
      "javascript:alert(1)",
      "",
      null,
      undefined,
    ]) {
      expect(safeCallbackUrl(raw)).toBe("/");
    }
  });
});
