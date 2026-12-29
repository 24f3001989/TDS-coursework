// Local Worker test using real SQLite and a D1-compatible adapter.
// No Cloudflare account or personal attest key required. Node 22.13+.
import { DatabaseSync } from "node:sqlite";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import worker from "./worker.js";

const dir = mkdtempSync(join(tmpdir(), "ledger-test-"));
const filename = join(dir, "ledger.sqlite");
function openDB() {
  const db = new DatabaseSync(filename);
  db.exec(readFileSync(new URL("./schema.sql", import.meta.url), "utf8"));
  return {
    prepare(sql) {
      return { bind(...args) {
        const s = db.prepare(sql);
        return {
          exec() {
            if (/^\s*INSERT/i.test(sql)) {
              return { meta: { changes: s.run(...args).changes }, results: [] };
            }
            return { results: s.all(...args) };
          },
          async all() { return this.exec(); }
        };
      }};
    },
    async batch(statements) {
      db.exec("BEGIN IMMEDIATE");
      try {
        const result = statements.map(s => s.exec());
        db.exec("COMMIT");
        return result;
      } catch(e) { db.exec("ROLLBACK"); throw e; }
    },
    close() { db.close(); }
  };
}
let env = { DB: openDB(), ATTEST_KEY: "local-test-key" };
async function call(path, body) {
  const result = await worker.fetch(new Request("https://local.test" + path,
    body === undefined ? {} : {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(body)
    }), env);
  assert.equal(result.status, 200);
  return result.json();
}
const apply = (run_id, key, account, delta) =>
  call("/apply", { run_id, key, op: { account, delta } });
try {
  assert.deepEqual(await apply("r", "k1", "ACC_A", 20), { balance: 20, applied: true });
  assert.deepEqual(await apply("r", "k1", "ACC_A", 20), { balance: 20, applied: false });
  assert.deepEqual(await apply("r", "k1", "ACC_B", 999), { balance: 20, applied: false });
  assert.deepEqual(await apply("r", "k2", "ACC_A", -5), { balance: 15, applied: true });
  assert.deepEqual(await apply("r", "k1", "ACC_B", -999), { balance: 15, applied: false });
  assert.deepEqual(await apply("r", "k3", "ACC_B", -15), { balance: -15, applied: true });
  assert.deepEqual(await apply("another", "k1", "ACC_A", 42), { balance: 42, applied: true });
  assert.deepEqual(await call("/state?run_id=r"), { balances: { ACC_A: 15, ACC_B: -15 } });
  assert.deepEqual(await call("/state?run_id=another"), { balances: { ACC_A: 42 } });
  assert.deepEqual(await call("/state?run_id=empty"), { balances: {} });
  // Close and reopen SQLite, simulating a Worker/database client restart.
  env.DB.close();
  env.DB = openDB();
  assert.deepEqual(await apply("r", "k1", "ACC_Z", 100), { balance: 15, applied: false });
  assert.deepEqual(await call("/state?run_id=r"), { balances: { ACC_A: 15, ACC_B: -15 } });
  const nonce = "hello + world";
  assert.deepEqual(await call("/attest?nonce=" + encodeURIComponent(nonce)), {
    proof: createHmac("sha256", env.ATTEST_KEY).update(nonce).digest("hex")
  });
  console.log("All local ledger tests passed.");
} finally {
  env.DB.close();
  rmSync(dir, { recursive: true, force: true });
}
