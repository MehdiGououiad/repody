import { afterEach, describe, expect, it } from "bun:test";
import { NextResponse } from "next/server";
import { initials } from "@/lib/auth/account";
import { expireAuthCookies, isCrossSitePost } from "@/lib/auth/cookies";
import { isOidcEnabled } from "@/lib/auth/oidc-config";
import { appUrl, isPublicCorePath, isPublicPage, safeCallbackUrl } from "@/lib/auth/public-paths";
import { withSetCookies } from "@/lib/auth/request-cookies";
import {
  clearSessionSlots,
  readSessionSlot,
  setSessionScope,
  writeSessionSlot,
} from "@/lib/hooks/use-session-storage";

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

describe("redirects go to the site the browser reaches", () => {
  const saved = process.env.BETTER_AUTH_URL;
  afterEach(() => {
    if (saved === undefined) delete process.env.BETTER_AUTH_URL;
    else process.env.BETTER_AUTH_URL = saved;
  });

  it("uses BETTER_AUTH_URL, not the server's own address", () => {
    process.env.BETTER_AUTH_URL = "https://app.example.com";
    const url = appUrl("/login?callbackUrl=%2Fcases", "https://0.0.0.0:3000/logout");
    expect(url.toString()).toBe("https://app.example.com/login?callbackUrl=%2Fcases");
  });

  it("falls back to the request's origin without it", () => {
    delete process.env.BETTER_AUTH_URL;
    expect(appUrl("/login", "http://localhost:3000/logout").toString()).toBe(
      "http://localhost:3000/login",
    );
  });
});

describe("expireAuthCookies (SEC-02)", () => {
  it("expires plain, __Secure-, and chunked Better Auth cookies without duplicating cleared ones", () => {
    const requestHeaders = new Headers({
      cookie:
        "better-auth.session_token=t1; __Secure-better-auth.session_data.0=c0; __Secure-better-auth.account_data.1=a1; repody_locale=fr",
    });
    const response = NextResponse.redirect("https://app.example.com/login");
    response.headers.append("set-cookie", "better-auth.session_token=; Max-Age=0; Path=/");

    expireAuthCookies(requestHeaders, response, "https://app.example.com");
    const cookies = response.headers.getSetCookie();

    expect(cookies.filter((c) => c.startsWith("better-auth.session_token="))).toHaveLength(1);
    expect(cookies).toContain(
      "__Secure-better-auth.session_data.0=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax; Secure",
    );
    expect(cookies).toContain(
      "__Secure-better-auth.account_data.1=; Max-Age=0; Path=/; HttpOnly; SameSite=Lax; Secure",
    );
    expect(cookies.some((c) => c.startsWith("repody_locale="))).toBe(false);
  });
});

describe("isCrossSitePost (SEC-02)", () => {
  it("rejects cross-site, mismatched origin, and headerless POST requests", () => {
    expect(
      isCrossSitePost(
        new Headers({ "sec-fetch-site": "cross-site" }),
        "https://app.example.com/logout",
      ),
    ).toBe(true);
    expect(
      isCrossSitePost(
        new Headers({ origin: "https://evil.example" }),
        "https://app.example.com/logout",
        "https://app.example.com",
      ),
    ).toBe(true);
    expect(isCrossSitePost(new Headers(), "https://app.example.com/logout")).toBe(true);
  });

  it("allows same-origin browser POST requests", () => {
    expect(
      isCrossSitePost(
        new Headers({ "sec-fetch-site": "same-origin", origin: "https://app.example.com" }),
        "https://app.example.com/logout",
        "https://app.example.com",
      ),
    ).toBe(false);
  });
});

describe("isOidcEnabled fail-closed config (SEC-11)", () => {
  const keys = [
    "NODE_ENV",
    "NEXT_PHASE",
    "REPODY_OIDC_ENABLED",
    "AUTH_KEYCLOAK_ISSUER",
    "AUTH_KEYCLOAK_INTERNAL_ISSUER",
    "AUTH_KEYCLOAK_ID",
    "BETTER_AUTH_SECRET",
  ] as const;
  const snapshot = Object.fromEntries(keys.map((k) => [k, process.env[k]]));

  afterEach(() => {
    const env = process.env as Record<string, string | undefined>;
    for (const key of keys) {
      const value = snapshot[key];
      if (value === undefined) delete env[key];
      else env[key] = value;
    }
  });

  it("throws in production runtime when OIDC config is incomplete", () => {
    Object.assign(process.env, { NODE_ENV: "production" });
    delete process.env.NEXT_PHASE;
    delete process.env.REPODY_OIDC_ENABLED;
    delete process.env.BETTER_AUTH_SECRET;
    expect(() => isOidcEnabled()).toThrow("OIDC configuration is incomplete");
  });

  it("allows Next.js production build phase and explicit REPODY_OIDC_ENABLED=false", () => {
    Object.assign(process.env, { NODE_ENV: "production", NEXT_PHASE: "phase-production-build" });
    delete process.env.REPODY_OIDC_ENABLED;
    delete process.env.BETTER_AUTH_SECRET;
    expect(isOidcEnabled()).toBe(false);

    delete process.env.NEXT_PHASE;
    process.env.REPODY_OIDC_ENABLED = "false";
    expect(isOidcEnabled()).toBe(false);
  });
});

describe("actor-scoped sessionStorage (WEB-05)", () => {
  const originalWindow = globalThis.window;
  const originalStorage = globalThis.sessionStorage;

  afterEach(() => {
    setSessionScope(null);
    Object.defineProperty(globalThis, "window", { value: originalWindow, configurable: true });
    Object.defineProperty(globalThis, "sessionStorage", {
      value: originalStorage,
      configurable: true,
    });
  });

  it("keeps pending retries isolated until logout when tab storage is blocked", () => {
    Object.defineProperty(globalThis, "window", { value: {}, configurable: true });
    Object.defineProperty(globalThis, "sessionStorage", {
      configurable: true,
      get() {
        throw new Error("Blocked");
      },
    });
    setSessionScope("a");
    writeSessionSlot("pending", "request-a");
    expect(readSessionSlot("pending")).toBe("request-a");
    setSessionScope("b");
    expect(readSessionSlot("pending")).toBeNull();
    clearSessionSlots();
    setSessionScope("a");
    expect(readSessionSlot("pending")).toBeNull();
  });

  it("isolates slots between signed-in subjects and wipes on clearSessionSlots", () => {
    const store = new Map<string, string>();
    const fakeStorage = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        store.set(key, value);
      },
      removeItem: (key: string) => {
        store.delete(key);
      },
      clear: () => {
        store.clear();
      },
    };
    Object.defineProperty(globalThis, "window", { value: {}, configurable: true });
    Object.defineProperty(globalThis, "sessionStorage", {
      value: fakeStorage,
      configurable: true,
    });

    setSessionScope("user-a");
    writeSessionSlot("repody.acceptedPipelineLaunch", "/cases/case-a");
    expect(readSessionSlot("repody.acceptedPipelineLaunch")).toBe("/cases/case-a");

    setSessionScope("user-b");
    expect(readSessionSlot("repody.acceptedPipelineLaunch")).toBeNull();

    setSessionScope("user-a");
    clearSessionSlots();
    expect(readSessionSlot("repody.acceptedPipelineLaunch")).toBeNull();
    expect(store.size).toBe(0);
  });
});
