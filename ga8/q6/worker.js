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

const validString = value => typeof value === "string" && value.length > 0;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    if (request.method === "OPTIONS")
      return new Response(null, { status: 204, headers });

    try {
      if (request.method === "GET" && path === "/")
        return json({ status: "ok" });

      if (request.method === "POST" && path === "/apply") {
        let body;
        try { body = await request.json(); }
        catch { return json({ error: "Invalid JSON" }, 400); }

        const { run_id, key, op } = body ?? {};
        if (!validString(run_id) || !validString(key))
          return json({ error: "run_id and key are required" }, 400);

        const validOp = validString(op?.account) &&
          typeof op?.delta === "number" && Number.isFinite(op.delta);

        // One immutable row per idempotency key. Invalid new operations
        // insert nothing; existing keys are always resolved from stored data.
        const [write, read] = await env.DB.batch([
          env.DB.prepare(`
            INSERT INTO operations (run_id, op_key, account, delta)
            SELECT ?, ?, ?, ? WHERE ? = 1
            ON CONFLICT(run_id, op_key) DO NOTHING
          `).bind(run_id, key, validOp ? op.account : "",
                   validOp ? op.delta : 0, validOp ? 1 : 0),
          env.DB.prepare(`
            SELECT SUM(o.delta) AS balance
            FROM operations AS k
            JOIN operations AS o
              ON o.run_id = k.run_id AND o.account = k.account
            WHERE k.run_id = ? AND k.op_key = ?
            GROUP BY k.account
          `).bind(run_id, key)
        ]);

        if (!read.results.length)
          return json({ error: "Valid op.account and op.delta are required" }, 400);

        return json({
          balance: read.results[0].balance,
          applied: write.meta.changes === 1
        });
      }

      if (request.method === "GET" && path === "/state") {
        const runId = url.searchParams.get("run_id");
        if (!validString(runId))
          return json({ error: "run_id is required" }, 400);

        const { results } = await env.DB.prepare(`
          SELECT account, SUM(delta) AS balance
          FROM operations
          WHERE run_id = ?
          GROUP BY account
          ORDER BY account
        `).bind(runId).all();

        return json({
          balances: Object.fromEntries(results.map(r => [r.account, r.balance]))
        });
      }

      if (request.method === "GET" && path === "/attest") {
        const nonce = url.searchParams.get("nonce");
        if (nonce === null) return json({ error: "nonce is required" }, 400);
        if (!validString(env.ATTEST_KEY))
          return json({ error: "ATTEST_KEY not configured" }, 500);

        const encoder = new TextEncoder();
        const key = await crypto.subtle.importKey(
          "raw", encoder.encode(env.ATTEST_KEY),
          { name: "HMAC", hash: "SHA-256" }, false, ["sign"]
        );
        const signature = await crypto.subtle.sign("HMAC", key, encoder.encode(nonce));
        const proof = Array.from(new Uint8Array(signature),
          byte => byte.toString(16).padStart(2, "0")).join("");
        return json({ proof });
      }

      return json({ error: "Not found" }, 404);
    } catch (error) {
      console.error(error);
      return json({ error: "Internal server error" }, 500);
    }
  }
};
