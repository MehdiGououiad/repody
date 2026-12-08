/**
 * The request's headers with its `Cookie` header updated by `Set-Cookie` values: what the browser
 * will send next time, so the rest of this request already sees refreshed cookies.
 */
export function withSetCookies(headers: Headers, setCookies: string[]): Headers {
  const cookies = new Map<string, string>();
  for (const pair of (headers.get("cookie") ?? "").split(";")) {
    const index = pair.indexOf("=");
    if (index > 0) cookies.set(pair.slice(0, index).trim(), pair.slice(index + 1).trim());
  }
  for (const setCookie of setCookies) {
    const [pair = "", ...attributes] = setCookie.split(";");
    const index = pair.indexOf("=");
    if (index <= 0) continue;
    const name = pair.slice(0, index).trim();
    const expired = attributes.some((attribute) =>
      /^\s*max-age\s*=\s*(0|-\d+)\s*$/i.test(attribute),
    );
    if (expired) cookies.delete(name);
    else cookies.set(name, pair.slice(index + 1).trim());
  }
  const updated = new Headers(headers);
  updated.set("cookie", [...cookies].map(([name, value]) => `${name}=${value}`).join("; "));
  return updated;
}
