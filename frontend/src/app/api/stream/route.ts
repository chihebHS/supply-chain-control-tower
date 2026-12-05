// Proxies the API's Server-Sent Events without buffering (rewrites may buffer streams).
export const dynamic = "force-dynamic";

const API = process.env.API_URL ?? "http://127.0.0.1:8040";

export async function GET(request: Request) {
  const upstream = await fetch(`${API}/api/stream`, {
    headers: { accept: "text/event-stream" },
    signal: request.signal,
    cache: "no-store",
  }).catch(() => null);
  if (!upstream || !upstream.ok || !upstream.body) {
    return new Response("live stream unavailable", { status: 502 });
  }
  return new Response(upstream.body, {
    headers: {
      "content-type": "text/event-stream",
      "cache-control": "no-cache, no-transform",
      connection: "keep-alive",
      "x-accel-buffering": "no",
    },
  });
}
