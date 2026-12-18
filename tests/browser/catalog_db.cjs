/* Open every supplied plugin's real root menu with an empty synthetic shop.
 * Like asyncpg, PostgreSQL accepts only one command per prepared statement. */
"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const {spawn}=require("node:child_process");
const {createInterface}=require("node:readline");
const path=require("node:path");
const {PGlite}=require("@electric-sql/pglite");

test("all bundled plugins register actionable Mini App settings on the production PostgreSQL schema", {timeout:60000},async t=>{
  const db=new PGlite(),child=spawn(process.env.FUNPAY_TEST_PYTHON||"python3",["-u","tests/browser/catalog_db_fixture.py"],
    {cwd:path.resolve(__dirname,"../.."),stdio:["pipe","pipe","pipe"]});
  let error="",menus=null;
  child.stderr.on("data",chunk=>{error=(error+String(chunk)).slice(-3000);});
  const exit=new Promise((ok,bad)=>{child.on("exit",ok);child.on("error",bad);});
  t.after(async()=>{if(child.exitCode===null)child.kill();child.stdin.destroy();await db.close();});
  const lines=createInterface({input:child.stdout});
  for await(const line of lines){
    const req=JSON.parse(line);
    if(req.menus){menus=req.menus;continue;}
    let result;
    try{
      const answer=req.mode==="execute" && !req.args.length ? (await db.exec(req.sql)).at(-1) : await db.query(req.sql,req.args);
      result={rows:answer.rows,fields:answer.fields,affected:answer.affectedRows};
    }catch(e){result={error:e.message};}
    child.stdin.write(JSON.stringify(result,(_,v)=>typeof v==="bigint"?v.toString():v)+"\n");
  }
  assert.equal(await exit,0,error);
  assert.ok(menus && Object.keys(menus).length>=11);
  for(const name of ["Telegram Channel Boost","CS2 · LIS-SKINS","Private Channel Delivery","AutoSmm"])
    assert.ok(menus[name]>0,name);
});
