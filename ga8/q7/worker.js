// RFC 6962 sections 2.1 and 2.1.1.
const encoder = new TextEncoder();
const headers = {
  "content-type": "application/json; charset=utf-8",
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "GET, POST, OPTIONS",
  "access-control-allow-headers": "Content-Type",
  "cache-control": "no-store"
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), { status, headers });
}
const validRun = v => typeof v === "string" && v.length > 0;
const hex = bytes => Array.from(bytes, x => x.toString(16).padStart(2, "0")).join("");
const unhex = s => Uint8Array.from(s.match(/../g), x => parseInt(x, 16));

async function sha256(...parts) {
  const input = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let offset = 0;
  for (const part of parts) {
    input.set(part, offset);
    offset += part.length;
  }
  return new Uint8Array(await crypto.subtle.digest("SHA-256", input));
}

const leafHash = data => sha256(Uint8Array.of(0), encoder.encode(data));
const nodeHash = (left, right) => sha256(Uint8Array.of(1), left, right);

// Largest power of 2 STRICTLY smaller than n (n > 1).
function split(n) {
  let k = 1;
  while (k * 2 < n) k *= 2;
  return k;
}

// Never duplicate an odd leaf. RFC 6962 permits unbalanced trees.
async function buildTree(leaves, start = 0, length = leaves.length) {
  if (length === 0) return { hash: await sha256(), size: 0 };
  if (length === 1) return { hash: leaves[start], size: 1 };
  const k = split(length);
  const [left, right] = await Promise.all([
    buildTree(leaves, start, k),
    buildTree(leaves, start + k, length - k)
  ]);
  return { hash: await nodeHash(left.hash, right.hash), size: length, left, right };
}

// Siblings in bottom-up order, excluding the leaf itself.
function auditPath(tree, index) {
  if (tree.size === 1) return [];
  const k = tree.left.size;
  if (index < k)
    return [...auditPath(tree.left, index), hex(tree.right.hash)];
  return [...auditPath(tree.right, index - k), hex(tree.left.hash)];
}

async function attest(key, nonce) {
  const cryptoKey = await crypto.subtle.importKey(
    "raw", encoder.encode(key), { name: "HMAC", hash: "SHA-256" },
    false, ["sign"]
  );
  return hex(new Uint8Array(await crypto.subtle.sign(
    "HMAC", cryptoKey, encoder.encode(nonce)
  )));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    if (request.method === "OPTIONS")
      return new Response(null, { status: 204, headers });
    try {
      if (request.method === "GET" && path === "/")
        return json({ status: "ok" });

      if (request.method === "GET" && path === "/attest") {
        const nonce = url.searchParams.get("nonce");
        if (nonce === null) return json({ error: "nonce is required" }, 400);
        if (!validRun(env.ATTEST_KEY)) return json({ error: "ATTEST_KEY not configured" }, 500);
        return json({ proof: await attest(env.ATTEST_KEY, nonce) });
      }

      if (request.method === "POST" && (path === "/reset" || path === "/append")) {
        let body;
        try { body = await request.json(); }
        catch { return json({ error: "Invalid JSON" }, 400); }
        const { run_id, data } = body ?? {};
        if (!validRun(run_id)) return json({ error: "run_id is required" }, 400);

        if (path === "/reset") {
          await env.DB.prepare("DELETE FROM leaves WHERE run_id = ?").bind(run_id).run();
          return json({ ok: true });
        }

        if (typeof data !== "string") return json({ error: "data must be a string" }, 400);
        const leaf = await leafHash(data);
        const leaf_hash = hex(leaf);
        // Allocate the index and read the corresponding snapshot atomically.
        // Distinct appends, including identical strings, each get a new index.
        const [, snapshot] = await env.DB.batch([
          env.DB.prepare(`
            INSERT INTO leaves (run_id, idx, data, leaf_hash)
            SELECT ?, COALESCE(MAX(idx), -1) + 1, ?, ?
            FROM leaves WHERE run_id = ?
          `).bind(run_id, data, leaf_hash, run_id),
          env.DB.prepare(`
            SELECT idx, leaf_hash FROM leaves WHERE run_id = ? ORDER BY idx
          `).bind(run_id)
        ]);
        const rows = snapshot.results;
        const tree = await buildTree(rows.map(row => unhex(row.leaf_hash)));
        return json({ index: rows[rows.length - 1].idx, leaf_hash, root: hex(tree.hash) });
      }

      if (request.method === "GET" && path === "/proof") {
        const runId = url.searchParams.get("run_id");
        const rawIndex = url.searchParams.get("index");
        if (!validRun(runId) || rawIndex === null || !/^\d+$/.test(rawIndex))
          return json({ error: "Valid run_id and index are required" }, 400);
        const index = Number(rawIndex);
        if (!Number.isSafeInteger(index))
          return json({ error: "Invalid index" }, 400);
        const { results } = await env.DB.prepare(`
          SELECT idx, leaf_hash FROM leaves WHERE run_id = ? ORDER BY idx
        `).bind(runId).all();
        if (index >= results.length)
          return json({ error: "Index out of range" }, 404);
        const tree = await buildTree(results.map(row => unhex(row.leaf_hash)));
        return json({
          leaf_hash: results[index].leaf_hash,
          root: hex(tree.hash),
          audit_path: auditPath(tree, index)
        });
      }

      return json({ error: "Not found" }, 404);
    } catch(error) {
      console.error(error);
      return json({ error: "Internal server error" }, 500);
    }
  }
};

export { buildTree, leafHash, nodeHash, auditPath, hex };
