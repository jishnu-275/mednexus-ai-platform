// Vercel Function: forwards every /api/... request from the Vercel-hosted frontend to the MEDNEXUS
// backend (running on the project PC behind a Cloudflare tunnel). The browser only ever talks to the
// Vercel domain, so the session cookie stays first-party and SameSite/CSRF protections keep working.
//
// Configure in Vercel → Project → Settings → Environment Variables:
//   BACKEND_URL = https://<current-tunnel>.trycloudflare.com   (no trailing slash)
// then redeploy. vercel.json rewrites /api/:path* to /api/proxy?__path=:path*.

const HOP_BY_HOP = new Set([
  "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
  "transfer-encoding", "upgrade", "host", "content-length",
]);
// fetch() decodes compressed bodies, so these response headers would no longer be true.
const STRIP_RESPONSE = new Set([...HOP_BY_HOP, "content-encoding"]);

function json(status, detail) {
  return new Response(JSON.stringify({ detail }), {
    status, headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

async function handler(request) {
  const backend = (process.env.BACKEND_URL || "").replace(/\/+$/, "");
  if (!/^https:\/\/|^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(backend)) {
    return json(503, "The MEDNEXUS server address is not configured. Set BACKEND_URL in Vercel and redeploy.");
  }
  const incoming = new URL(request.url);
  const path = (incoming.searchParams.get("__path") || "").replace(/^\/+/, "");
  if (path.includes("..")) return json(400, "Invalid path.");
  incoming.searchParams.delete("__path");
  const query = incoming.searchParams.toString();
  const target = `${backend}/api/${path}${query ? `?${query}` : ""}`;

  const headers = new Headers();
  for (const [k, v] of request.headers) {
    const key = k.toLowerCase();
    if (!HOP_BY_HOP.has(key) && !key.startsWith("x-vercel-") && key !== "x-forwarded-host") headers.set(k, v);
  }
  const hasBody = !["GET", "HEAD"].includes(request.method);

  let upstream;
  try {
    upstream = await fetch(target, {
      method: request.method,
      headers,
      body: hasBody ? await request.arrayBuffer() : undefined,
      redirect: "manual",
    });
  } catch {
    return json(502, "The MEDNEXUS server is offline right now. Please try again later.");
  }

  const out = new Headers();
  for (const [k, v] of upstream.headers) {
    if (!STRIP_RESPONSE.has(k.toLowerCase()) && k.toLowerCase() !== "set-cookie") out.append(k, v);
  }
  for (const cookie of upstream.headers.getSetCookie?.() ?? []) out.append("set-cookie", cookie);
  // A tunnel that has stopped answers with Cloudflare's HTML error page; give the app JSON instead.
  if (upstream.status >= 520 && upstream.status <= 530) {
    return json(502, "The MEDNEXUS server is offline right now. Please try again later.");
  }
  return new Response(request.method === "HEAD" ? null : upstream.body, {
    status: upstream.status, headers: out,
  });
}

export const GET = handler;
export const POST = handler;
export const PUT = handler;
export const PATCH = handler;
export const DELETE = handler;
export const HEAD = handler;
