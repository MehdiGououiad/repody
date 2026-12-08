import { describe, expect, it } from "bun:test";
import { initials } from "@/lib/auth/account";
import { isPublicCorePath, isPublicPage, safeCallbackUrl } from "@/lib/auth/public-paths";
import { withSetCookies } from "@/lib/auth/request-cookies";

describe("initials", () => {
  it("use the name, else the email", () => {
    expect(initials({ name: "Ada Lovelace", email: null })).toBe("AL");
    expect(initials({ name: null, email: "grace@example.com" })).toBe("GR");
  });
});

describe("public paths", () => {
  it("allows only health checks and access requests without a session", () => {
    expect(isPublicCorePath("/v1/healthz")).toBe(true);
    expect(isPublicCorePath("/v1/healthz/live")).toBe(true);
    expect(isPublicCorePath("/v1/access-requests")).toBe(true);
    expect(isPublicCorePath("/v1/workflows")).toBe(false);
    expect(isPublicCorePath("/v1/cases")).toBe(false);
    expect(isPublicCorePath("/v1/admin/tenants")).toBe(false);
  });

  it("identifies public pages", () => {
    expect(isPublicPage("/login")).toBe(true);
    expect(isPublicPage("/logout")).toBe(true);
    expect(isPublicPage("/unauthorized")).toBe(true);
    expect(isPublicPage("/cases")).toBe(false);
    expect(isPublicPage("/workflows")).toBe(false);
  });
});

describe("the callback after signing in", () => {
  const backslash = String.fromCharCode(92);

  it("keeps a path of this site including query strings", () => {
    expect(safeCallbackUrl("/cases/case-1?approvalId=apr-1#review")).toBe(
      "/cases/case-1?approvalId=apr-1#review",
    );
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

describe("withSetCookies", () => {
  it("updates, adds and removes request cookies from Set-Cookie values", () => {
    const headers = new Headers({ cookie: "session=old; account=a1; other=x" });
    const updated = withSetCookies(headers, [
      "session=new; Path=/; HttpOnly; Secure",
      "account=; Path=/; Max-Age=0",
      "account.0=c0; Path=/",
    ]);
    expect(updated.get("cookie")).toBe("session=new; other=x; account.0=c0");
    expect(headers.get("cookie")).toBe("session=old; account=a1; other=x");
  });
});
