// Test the actual Worker against a local, persistent SQLite D1 adapter.
// Independent reference: pair adjacent nodes, carrying an odd node unchanged.
import assert from "node:assert/strict";
import { createHash, createHmac } from "node:crypto";
import { DatabaseSync } from "node:sqlite";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import worker, { buildTree } from "./worker.js";

const dir = mkdtempSync(join(tmpdir(), "merkle-"));
const file = join(dir, "test.sqlite");
function database() {
  const db = new DatabaseSync(file);
  db.exec(readFileSync(new URL("./schema.sql", import.meta.url), "utf8"));
  return {
    prepare(sql) {
      return { bind(...args) {
        const statement = db.prepare(sql);
        return {
          async run() { return this.exec(); },
          async all() { return this.exec(); },
          exec() {
            if (/^\s*(INSERT|DELETE)/i.test(sql))
              return { meta: { changes: statement.run(...args).changes }, results: [] };
            return { results: statement.all(...args) };
          }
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
const env = { DB: database(), ATTEST_KEY: "local-test-key" };
async function call(path, body, status = 200) {
  const response = await worker.fetch(new Request("https://local.test" + path,
    body === undefined ? {} : { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify(body) }), env);
  assert.equal(response.status, status);
  return response.json();
}

const sha = (...parts) => createHash("sha256").update(Buffer.concat(parts)).digest();
const leaves = data => data.map(s => sha(Buffer.from([0]), Buffer.from(s, "utf8")));
const node = (left, right) => sha(Buffer.from([1]), left, right);
function reference(data, index = -1) {
  let level = leaves(data), position = index;
  const path = [];
  if (!level.length) return { root: sha().toString("hex"), audit_path: [] };
  while (level.length > 1) {
    if (position >= 0) {
      const sibling = position % 2 ? position - 1 : position + 1;
      if (sibling < level.length) path.push(level[sibling].toString("hex"));
      position = Math.floor(position / 2);
    }
    const next = [];
    for (let i = 0; i < level.length; i += 2)
      next.push(i+1 < level.length ? node(level[i], level[i+1]) : level[i]);
    level = next;
  }
  return { root: level[0].toString("hex"), audit_path: path };
}

try {
  const run_id = "r";
  const data = ["", "hello", "hello", "ગુજરાતી", "नमस्ते", "😀", "\u0000", "line\nbreak",
    ...Array.from({length: 26}, (_, i) => "entry " + i)];
  assert.equal(Buffer.from((await buildTree([])).hash).toString("hex"), reference([]).root);
  assert.deepEqual(await call("/reset", {run_id}), {ok:true});
  await call("/proof?run_id=r&index=0", undefined, 404);
  for (let i = 0; i < data.length; i++) {
    const current = data.slice(0, i+1);
    assert.deepEqual(await call("/append", {run_id, data: data[i]}), {
      index:i, leaf_hash:leaves([data[i]])[0].toString("hex"), root:reference(current).root
    });
    for (const index of [0, i]) {
      assert.deepEqual(await call("/proof?run_id=r&index="+index), {
        leaf_hash:leaves([data[index]])[0].toString("hex"), ...reference(current,index)
      });
    }
  }
  env.DB.close();
  env.DB = database();
  for (let i=0; i<data.length; i++) {
    assert.deepEqual(await call("/proof?run_id=r&index="+i), {
      leaf_hash:leaves([data[i]])[0].toString("hex"), ...reference(data,i)
    });
  }
  await call("/proof?run_id=r&index="+data.length, undefined, 404);
  await call("/proof?run_id=r&index=-1", undefined, 400);
  await call("/proof?run_id=r&index=1.5", undefined, 400);
  assert.equal((await call("/append", {run_id:"separate",data:"x"})).index, 0);
  assert.equal((await call("/proof?run_id=r&index=0")).root, reference(data).root);
  await call("/reset", {run_id:"r"});
  assert.equal((await call("/append", {run_id:"r",data:"new"})).index,0);
  assert.equal((await call("/proof?run_id=separate&index=0")).root, reference(["x"]).root);
  const nonce = "hello + 🌳";
  assert.deepEqual(await call("/attest?nonce="+encodeURIComponent(nonce)), {
    proof:createHmac("sha256",env.ATTEST_KEY).update(nonce).digest("hex")
  });
  console.log("PASS: all 34 append roots, 102+ inclusion paths, odd tree sizes, UTF-8, duplicate entries, resets, restart persistence, run isolation, invalid indices, and HMAC");
} finally {
  env.DB.close();
  rmSync(dir,{recursive:true,force:true});
}
