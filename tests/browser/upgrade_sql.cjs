/* Exercise the exact ordered DDL issued by Database.connect; no remote DB. */
"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {execFileSync} = require("node:child_process");
const path=require("node:path");
const {PGlite}=require("@electric-sql/pglite");

test("full startup schema upgrades an existing shop twice without replacing its team ledger",async()=>{
  const code=[
    "import asyncio,json",
    "from unittest.mock import AsyncMock,patch",
    "from bot import Database",
    "async def capture():",
    "    db=Database('offline')",
    "    db.seed_official_plugins=AsyncMock(); db.seed_official_playerok_plugins=AsyncMock()",
    "    db.execute=AsyncMock()",
    "    with patch('bot.asyncpg.create_pool', new=AsyncMock()): await db.connect()",
    "    assert all(len(call.args)==1 for call in db.execute.await_args_list)",
    "    print(json.dumps([call.args[0] for call in db.execute.await_args_list]))",
    "asyncio.run(capture())",
  ].join("\n");
  const sql=JSON.parse(execFileSync(process.env.FUNPAY_TEST_PYTHON||"python3",["-c",code],
    {cwd:path.resolve(__dirname,"../.."),encoding:"utf8"}));
  const pin=sql.find(s=>s.includes("CREATE TABLE IF NOT EXISTS funpay_dashboard_plugin_pins"));
  const cutover=sql.find(s=>s.includes("CREATE TABLE IF NOT EXISTS autosmm_fulfillment_release"));
  assert.ok(pin && cutover && sql.length>6);
  const db=new PGlite();
  try{
    for(const stmt of sql.filter(s=>s!==pin && s!==cutover))await db.exec(stmt);
    await db.exec("INSERT INTO funpay_users(telegram_id) VALUES(271);"+
      "INSERT INTO marketplace_accounts(id,telegram_id,marketplace,label,external_id,proxy_enc,credential_enc) VALUES(14,271,'funpay','Fixture','88','not-a-secret','not-a-secret');"+
      "INSERT INTO funpay_plugins(telegram_id,uuid,filename,name,version,description,credits,source) VALUES(271,'module','m.py','Fixture','1','','','fixture');"+
      "INSERT INTO funpay_dashboard_team_orders(account_id,order_id,assignee_id,paid_at) VALUES(14,'TEST1',271,NOW())");
    const boundaries=[];
    for(let i=0;i<2;i++){
      for(const stmt of sql)await db.exec(stmt);
      boundaries.push((await db.query("SELECT release,starts_at::text AS since FROM autosmm_fulfillment_release")).rows);
      if(i===0)await db.exec("INSERT INTO funpay_dashboard_plugin_pins(account_id,telegram_id,plugin_uuid) VALUES(14,271,'module')");
    }
    const result=await db.query("SELECT a.label,p.plugin_uuid,r.order_id,(r.paid_at IS NOT NULL) AS paid FROM marketplace_accounts a "+
      "JOIN funpay_dashboard_plugin_pins p ON p.account_id=a.id JOIN funpay_dashboard_team_orders r ON r.account_id=a.id");
    assert.deepEqual(result.rows,[{label:"Fixture",plugin_uuid:"module",order_id:"TEST1",paid:true}]);
    assert.equal(boundaries[0].length,2);
    assert.deepEqual(boundaries[0].map(r=>r.release).sort(),["autosmm-fresh-orders-v1","autosmm-linked-sales-v2"]);
    assert.deepEqual(boundaries[1],boundaries[0],"restart must not move the deployment cutover");
  }finally{await db.close();}
});
