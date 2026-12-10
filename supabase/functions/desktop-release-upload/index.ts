import { release } from "./release.ts";

const bytesToHex = (buffer: ArrayBuffer) => Array.from(new Uint8Array(buffer), value => value.toString(16).padStart(2, "0")).join("");
const digest = async (data: BufferSource) => bytesToHex(await crypto.subtle.digest("SHA-256", data));
const empty = (status: number) => new Response(null, { status, headers: { "Cache-Control": "no-store" } });
function equal(a: string, b: string) {
  if (a.length !== b.length) return false;
  let difference = 0;
  for (let i = 0; i < a.length; i += 1) difference |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return difference === 0;
}

Deno.serve(async request => {
  if (request.method !== "PUT" || Date.now() >= release.expires) return empty(404);
  const secret = request.headers.get("X-Release-Upload") || "";
  if (!/^[a-f0-9]{64}$/.test(secret) ||
      !equal(await digest(new TextEncoder().encode(secret)), release.secretSha256)) return empty(403);
  const part = new URL(request.url).searchParams.get("part") || "";
  if (!/^(0|[1-9][0-9]{0,2})$/.test(part)) return empty(400);
  const index = Number(part);
  const expected = release.parts[index];
  if (!expected || !request.body) return empty(400);
  const reader = request.body.getReader();
  const limit = expected.size;
  const data = new Uint8Array(limit);
  let offset = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    if (offset + value.length > limit) {
      await reader.cancel();
      return empty(413);
    }
    data.set(value, offset);
    offset += value.length;
  }
  if (offset !== limit || !equal(await digest(data), expected.sha256)) return empty(400);
  const service = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  const origin = Deno.env.get("SUPABASE_URL");
  if (!service || !origin) return empty(503);
  const object = 'bridge/desktop/' + release.manifest.sha256 + '/' + part.padStart(3, '0');
  const dest = await fetch(origin + "/storage/v1/object/" + object, {
    method: "POST",
    headers: {
      Authorization: "Bearer " + service,
      "Content-Type": "application/octet-stream",
      "x-upsert": "false"
    },
    body: data
  });
  if (dest.ok) {
    await dest.body?.cancel();
    return empty(204);
  }
  // A repeat of this exact release part is safe only when the stored bytes still match.
  const storageError = await dest.json().catch(() => ({}));
  if (dest.status === 409 || storageError.statusCode === "409" || storageError.error === "Duplicate") {
    const current = await fetch(origin + "/storage/v1/object/authenticated/" + object, {
      headers: { Authorization: "Bearer " + service }
    });
    if (current.ok && equal(await digest(await current.arrayBuffer()), expected.sha256)) return empty(204);
  }
  return empty(502);
});
