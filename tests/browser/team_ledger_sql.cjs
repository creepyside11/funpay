/* Optional real PostgreSQL-engine regression. No remote database. */
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const path = require("node:path");
const { PGlite } = require("@electric-sql/pglite");
test("ledger counts every assignment, excludes cleared rows, and paginates equal timestamps without cross-account data",async()=>{
  const sql=JSON.parse(execFileSync(process.env.PYTHON || "python3",["-c",
    "import json,miniapp_team_orders as t; print(json.dumps({k:getattr(t,k) for k in ('DB_SCHEMA','LEDGER_TOTALS','LEDGER_ROWS')}))"],
    {cwd:path.resolve(__dirname,"../.."),encoding:"utf8"}));
  const db=new PGlite();
  try {
    await db.exec("CREATE TABLE marketplace_accounts(id bigint PRIMARY KEY, telegram_id bigint, marketplace text, enabled boolean);CREATE TABLE funpay_dashboard_guest_aliases(account_id bigint,guest_id bigint,alias text,PRIMARY KEY(account_id,guest_id));");
    await db.exec(sql.DB_SCHEMA);
    await db.exec("INSERT INTO marketplace_accounts VALUES(1,10,'funpay',true),(2,10,'funpay',true),(3,20,'funpay',true),(4,10,'funpay',false); INSERT INTO funpay_dashboard_guest_aliases VALUES(1,21,'A'),(2,21,'B');");
    await db.exec("INSERT INTO funpay_dashboard_team_orders(account_id,order_id,assignee_id,paid_at,updated_at) SELECT 1, 'ORD'||lpad(x::text,4,'0'),CASE WHEN x>30 THEN NULL WHEN x<=20 THEN 21 ELSE 10 END,CASE WHEN x<=3 THEN '2026-01-02T10:00:00Z'::timestamptz ELSE NULL END,'2026-01-01T10:00:00Z' FROM generate_series(1,32) x; INSERT INTO funpay_dashboard_team_orders(account_id,order_id,assignee_id) VALUES(2,'OTHR1',21),(3,'OTHR2',20),(4,'OTHR3',10);");
    const counts=async(a,u,m)=>{const [r]=(await db.query(sql.LEDGER_TOTALS,[a,u,m])).rows;return [Number(r.assigned),Number(r.marked)];};
    assert.deepEqual(await counts(1,10,null),[30,3]);assert.deepEqual(await counts(1,10,21),[20,3]);
    assert.deepEqual(await counts(2,10,null),[1,0]);assert.deepEqual(await counts(3,10,null),[0,0]);assert.deepEqual(await counts(4,10,null),[0,0]);
    const records=async(member,paid,at,id,max)=>(await db.query(sql.LEDGER_ROWS,[1,10,member,paid,at,id,max])).rows;
    const one=await records(null,null,null,null,25), last=one.at(-1), next=await records(null,null,last.updated_at,last.order_id,25);
    assert.equal(one.length,25);assert.equal(next.length,5);
    assert.equal(new Set([...one,...next].map(r=>r.order_id)).size,30);
    assert.ok([...one,...next].every(r=>r.order_id.startsWith("ORD")&&r.assignee_id!==null));
    const paid=await records(21,true,null,null,25);
    assert.equal(paid.length,3);assert.ok(paid.every(r=>r.alias==="A"&&r.paid_at!==null));
    assert.equal((await records(21,false,null,null,25)).length,17);
  } finally {await db.close();}
});
