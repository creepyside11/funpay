/* Optional PostgreSQL-engine regression: node --test tests/browser/plugin_pins_sql.cjs
 * Requires the development-only @electric-sql/pglite package, not a live database. */
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const { PGlite } = require("@electric-sql/pglite");
test("real PostgreSQL pin queries isolate accounts and owners, are idempotent and cascade",async()=>{
  const sql = JSON.parse(execFileSync(process.env.PYTHON || "python3",["-c",
    "import json,miniapp_plugin_pins as p; print(json.dumps({k:getattr(p,k) for k in ('DB_SCHEMA','PIN','UNPIN','LIST')}))"],
    {cwd:path.resolve(__dirname,"../.."),encoding:"utf8"}));
  const db = new PGlite();
  try {
    await db.exec("CREATE TABLE marketplace_accounts(id bigint PRIMARY KEY, telegram_id bigint, marketplace text, enabled boolean);CREATE TABLE funpay_plugins(telegram_id bigint,uuid text, PRIMARY KEY(telegram_id,uuid));");
    await db.exec(sql.DB_SCHEMA); await db.exec(sql.DB_SCHEMA);
    await db.exec("INSERT INTO marketplace_accounts VALUES(1,10,'funpay',true),(2,10,'funpay',true),(3,20,'funpay',true),(4,10,'funpay',false),(5,10,'playerok',true); INSERT INTO funpay_plugins VALUES(10,'p'),(20,'q');");
    for(const args of [[1,20,"q"],[2,10,"q"],[3,10,"p"],[4,10,"p"],[5,10,"p"],[1,10,"never-installed"]])
      assert.deepEqual((await db.query(sql.PIN,args)).rows,[]);
    const rows = async(ac,user)=>(await db.query(sql.LIST,[ac,user])).rows.map(r=>r.plugin_uuid);
    for(let i=0;i<2;i++) assert.equal((await db.query(sql.PIN,[1,10,"p"])).rows.length,1);
    assert.deepEqual(await rows(1,10),["p"]); assert.deepEqual(await rows(1,20),[]); assert.deepEqual(await rows(2,10),[]);
    assert.deepEqual((await db.query(sql.UNPIN,[1,20,"p"])).rows,[]); assert.deepEqual(await rows(1,10),["p"]);
    for(let i=0;i<2;i++) await db.query(sql.UNPIN,[1,10,"p"]);
    assert.deepEqual(await rows(1,10),[]);
    await db.query(sql.PIN,[2,10,"p"]); await db.query(sql.PIN,[3,20,"q"]);
    await db.exec("DELETE FROM funpay_plugins WHERE telegram_id=10 AND uuid='p';");
    assert.deepEqual(await rows(2,10),[]); assert.deepEqual(await rows(3,20),["q"]);
    await db.exec("DELETE FROM marketplace_accounts WHERE id=3;");
    assert.equal((await db.query("SELECT COUNT(*)::int AS n FROM funpay_dashboard_plugin_pins")).rows[0].n,0);
  } finally {await db.close();}
});
