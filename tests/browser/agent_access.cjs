/* Signed Mini App and machine HTTP API, TLS ingress proxy, PostgreSQL, fake shops only. */
"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const crypto=require("node:crypto");
const {spawn,execFileSync}=require("node:child_process");
const {createInterface}=require("node:readline");
const fs=require("node:fs/promises");
const http=require("node:http");
const https=require("node:https");
const os=require("node:os");
const path=require("node:path");
const {PGlite}=require("@electric-sql/pglite");
const {chromium}=require("playwright");

test("owner can issue, use, rotate and revoke a code without crossing FunPay shops", {timeout:90000}, async t=>{
  const tmp=await fs.mkdtemp(path.join(os.tmpdir(),"funpay-agent-tls-"));
  t.after(()=>fs.rm(tmp,{recursive:true,force:true}));
  const key=path.join(tmp,"key.pem"),cert=path.join(tmp,"cert.pem");
  execFileSync("openssl",["req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=localhost",
    "-addext","subjectAltName=IP:127.0.0.1","-keyout",key,"-out",cert],{stdio:"ignore"});
  const ca=await fs.readFile(cert);
  let upstream;
  const proxy=https.createServer({key:await fs.readFile(key),cert:ca},(req,res)=>{
    if(!upstream){res.writeHead(503);return res.end();}
    const r=http.request({hostname:"127.0.0.1",port:upstream,path:req.url,method:req.method,
      headers:{...req.headers,"x-forwarded-proto":"https"}}, reply=>{
        res.writeHead(reply.statusCode,reply.headers);reply.pipe(res);
      });
    r.on("error",()=>{res.writeHead(502);res.end();});req.pipe(r);
  });
  await new Promise(resolve=>proxy.listen(0,"127.0.0.1",resolve));
  t.after(()=>new Promise(resolve=>{
    proxy.close(resolve);proxy.closeAllConnections();
  }));
  const origin="https://127.0.0.1:"+proxy.address().port;
  const db=new PGlite();
  const root=path.resolve(__dirname,"../..");
  const child=spawn(process.env.FUNPAY_TEST_PYTHON||"python3",["-u","tests/browser/agent_access_fixture.py"],{
    cwd:root,stdio:["pipe","pipe","pipe"],env:{...process.env,PYTHONDONTWRITEBYTECODE:"1",
      FUNPAY_AGENT_ORIGIN:origin,FUNPAY_AGENT_PROXY_CIDRS:"127.0.0.1/32"},
  });
  let diagnostic="",effects=null;
  child.stderr.on("data",chunk=>{diagnostic=(diagnostic+chunk).slice(-6000);});
  const exited=new Promise((ok,bad)=>{child.on("exit",ok);child.on("error",bad);});
  t.after(async()=>{
    if(child.exitCode===null){
      child.kill("SIGTERM");
      const force=setTimeout(()=>{if(child.exitCode===null)child.kill("SIGKILL");},2500);
      try{await exited;}finally{clearTimeout(force);}
    }
    await db.close();
  });
  let ready, stopReject;
  const started=new Promise((ok,fail)=>{ready=ok;stopReject=fail;});
  child.on("exit",()=>stopReject(Error("Fixture stopped before readiness "+diagnostic)));
  const reader=createInterface({input:child.stdout});
  const bridge=(async()=>{
    for await(const line of reader){
      const request=JSON.parse(line);
      if(request.server){upstream=request.server;ready(request);continue;}
      if(request.effects){effects=request.effects;continue;}
      let payload;
      try{
        const result=request.mode==="execute"&&!request.args.length
          ?(await db.exec(request.sql)).at(-1):await db.query(request.sql,request.args);
        payload={rows:result.rows,fields:result.fields,affected:result.affectedRows};
      }catch(err){payload={error:err.message};}
      child.stdin.write(JSON.stringify(payload,(_,v)=>typeof v==="bigint"?v.toString():v)+"\n");
    }
  })();
  const {owner,foreign}=await started;
  const browser=await chromium.launch({executablePath:process.env.TEST_CHROMIUM||undefined,
    args:["--no-sandbox","--disable-dev-shm-usage"],headless:true});
  t.after(()=>browser.close());
  const ctx=await browser.newContext({ignoreHTTPSErrors:true,viewport:{width:360,height:740},
    isMobile:true,hasTouch:true,locale:"ru-RU"});
  const page=await ctx.newPage(),errors=[],outsiders=[],urls=[];
  page.setDefaultTimeout(5000);
  page.on("pageerror",err=>errors.push(err.message));
  await ctx.route("**/*",route=>{
    const url=new URL(route.request().url());urls.push(url.href);
    if(url.hostname==="telegram.org")return route.fulfill({contentType:"text/javascript",body:
      "window.Telegram={WebApp:{initData:"+JSON.stringify(owner)+",ready(){},expand(){},setHeaderColor(){},setBackgroundColor(){},isVersionAtLeast(){return true;},"+
      "BackButton:{show(){},hide(){},onClick(f){this.press=f;}}}};"});
    if(url.origin!==origin){outsiders.push(url.hostname);return route.abort();}
    return route.continue();
  });

  function post(target,body,authorization,headers={}){
    return new Promise((ok,bad)=>{
      const payload=Buffer.from(JSON.stringify(body));
      const r=https.request(origin+target,{ca,method:"POST",
        headers:{"Content-Type":"application/json","Content-Length":payload.length,Authorization:authorization,...headers}},
      response=>{
        const parts=[];response.on("data",part=>parts.push(part));response.on("end",()=>{
          const text=Buffer.concat(parts).toString();
          let json;try{json=JSON.parse(text);}catch{json={};}
          ok({status:response.statusCode,json,headers:response.headers});
        });
      });
      r.setTimeout(8000,()=>r.destroy(Error("Synthetic HTTP request timed out")));
      r.on("error",bad);r.end(payload);
    });
  }
  const ownerPost=(subject,values)=>post("/miniapp/api/agents",{subject,...values},"tma "+owner);
  const machine=(code,action,body,headers)=>post("/agent/v1/"+action,body,"Bearer "+code,headers);
  const idem=key=>({"Idempotency-Key":key});
  const fieldset={"fields[summary][ru]":"Синтетический лот","fields[summary][en]":"Synthetic offer","price":"25.50"};

  await page.goto(origin+"/miniapp/#access");
  await page.locator("#agent-access > summary").click();
  await page.locator("#agent-account").selectOption("11");
  await page.locator("#agent-create").click();
  await page.getByLabel("Имя агента",{exact:true}).fill("Тестовый помощник");
  assert.equal((await ownerPost("11",{operation:"create",name:"Без подтверждения"})).status,400);
  await page.getByRole("checkbox",{name:/Подтверждаю полный доступ/}).check();
  await page.getByRole("button",{name:"Выдать код",exact:true}).click();
  const shown=page.locator(".agent-secret");
  await shown.waitFor();
  const code=await shown.innerText();
  assert.match(code,/^fpag1_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}$/);
  const id=code.split(".")[0].slice(6);
  await page.evaluate(()=>window.Telegram.WebApp.BackButton.press());
  await shown.waitFor({state:"detached"});
  assert.equal((await page.locator("body").textContent()).includes(code),false);
  assert.equal(await page.evaluate(()=>Object.values(localStorage).length+Object.values(sessionStorage).length),0);
  assert.ok(urls.every(url=>!url.includes(code)));

  const stored=(await db.query("SELECT digest,account_id,seller_id FROM funpay_agent_keys WHERE id=$1",[id])).rows[0];
  assert.ok(stored.account_id==11 && stored.seller_id==="21");
  assert.equal(stored.digest,crypto.createHash("sha256").update(code).digest("hex"));
  const inventory=await machine(code,"snapshot",{part:"lots"});
  assert.equal(inventory.status,200,JSON.stringify(inventory.json));
  assert.equal(inventory.json.account.name,"Demo Shop 11");
  assert.equal(inventory.json.lots[0].title,"Bound lot 11");
  assert.equal(inventory.json.accounts,undefined);
  const authOnly=await machine(code,"chats",{});
  assert.equal(authOnly.json.chats[0].text,"Private chat only in 11");
  assert.equal((await machine(code,"snapshot",{part:"orders"})).json.orders[0].title,"Sale only in 11");
  const statistics=await machine(code,"statistics",{days:7});
  assert.deepEqual(statistics.json,{days:7,orders:1,closed:0,paid:1,refunds:0,buyers:1,revenue:{},partial:false});
  assert.equal((await machine(code,"snapshot",{account:"9"})).status,403);
  assert.equal((await machine(code,"order",{order:"SALE0009"})).status,400);
  assert.equal((await machine(code,"settings",{name:"auto_raise_enabled",value:true})).status,403);
  assert.equal((await machine(code,"switch",{target:"9"})).status,403);
  assert.equal((await machine(code,"access",{operation:"create"})).status,403);
  assert.equal((await machine(code,"agents",{operation:"create"})).status,403);
  assert.equal((await post("/miniapp/api/agents",{operation:"list",subject:"11"},"tma "+foreign)).status,403);
  assert.equal((await post("/miniapp/api/agents",{operation:"list",subject:"11"},"Bearer "+code)).status,401);
  assert.equal((await post("/miniapp/api/shared/chats",{},"Bearer "+code)).status,401);
  assert.equal((await post("/agent/v1/chats",{},"tma "+owner)).status,401);
  for(const headers of [{Origin:origin},{Cookie:"agent=1"},{"Sec-Fetch-Site":"same-origin"}]){
    const blocked=await machine(code,"snapshot",{},headers);
    assert.equal(blocked.status,403);
    assert.equal(blocked.headers["access-control-allow-origin"],undefined);
  }
  assert.equal((await machine(code,"send",{chat:"91",text:code},idem("unsafe-secret-test-11"))).status,400);

  const lock=idem("send-must-not-repeat-11"), message={chat:"91",text:"Synthetic buyer message"};
  const sent=await machine(code,"send",message,lock);
  assert.equal(sent.status,200,JSON.stringify(sent.json));
  assert.equal(sent.json.sent.author,"Demo Shop 11");
  assert.equal((await machine(code,"send",message,lock)).json.replayed,true);
  assert.equal((await machine(code,"send",{...message,text:"A conflicting attempt"},lock)).status,409);
  const uncertain=idem("uncertain-send-11"), lost={chat:"91",text:"Simulate a committed upstream response loss"};
  assert.equal((await machine(code,"send",lost,uncertain)).status,502);
  assert.equal((await machine(code,"send",lost,uncertain)).status,409);
  const picture={chat:"91",image:"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6Is0AAAAASUVORK5CYII="};
  const image=await machine(code,"image",picture,idem("bound-picture-11"));
  assert.equal(image.status,200,JSON.stringify(image.json));
  assert.equal(image.json.sent.has_image,true);
  assert.equal((await machine(code,"image",picture,idem("bound-picture-11"))).json.replayed,true);
  const reply={order:"SALE0011",text:"Спасибо, $username! $stars"};
  const review=await machine(code,"review-reply",reply,idem("bound-review-reply-11"));
  assert.equal(review.status,200,JSON.stringify(review.json));
  assert.equal((await machine(code,"review-reply",reply,idem("bound-review-reply-11"))).json.replayed,true);
  const raise=await machine(code,"raise",{confirm:true},idem("same-shop-raise-11"));
  assert.equal(raise.status,200,JSON.stringify(raise.json));
  assert.match(raise.json.message,/Fixture game/);
  assert.equal((await machine(code,"raise",{confirm:true},idem("same-shop-raise-11"))).json.replayed,true);
  const form=await machine(code,"lot-create",{operation:"form",section:"18"});
  assert.equal(form.status,200,JSON.stringify(form.json));
  assert.equal(JSON.stringify(form.json).includes("fixture-hidden-csrf"),false);
  const preview=await machine(code,"lot-create",{operation:"prepare",section:"18",fields:fieldset});
  assert.equal(preview.status,200,JSON.stringify(preview.json));
  assert.equal(preview.json.preview.price,"25.50");
  const confirmation=preview.json.confirmation;
  const publish={operation:"publish",section:"18",fields:fieldset,confirmation};
  assert.equal((await machine(code,"lot-create",{...publish,fields:{...fieldset,price:"90"}},idem("wrong-price-rejected"))).status,400);
  const created=await machine(code,"lot-create",publish,idem("same-publication-11"));
  assert.equal(created.status,200,JSON.stringify(created.json));
  assert.equal(created.json.lot,"888");
  assert.equal((await machine(code,"lot-create",publish,idem("same-publication-11"))).json.replayed,true);
  assert.equal((await machine(code,"lot-create",publish,idem("new-key-same-confirmation"))).status,409);
  const previous=await machine(code,"lot",{lot:"501"});
  const edited=await machine(code,"lot",{lot:"501",original:previous.json.values,currency:"RUB",changes:{price:35}},idem("bound-lot-edit-11"));
  assert.equal(edited.status,200,JSON.stringify(edited.json));
  const refund=await machine(code,"refund",{operation:"prepare",order:"SALE0011"});
  assert.equal(refund.status,200,JSON.stringify(refund.json));
  const approve={operation:"commit",order:"SALE0011",confirmation:refund.json.confirmation};
  assert.equal((await machine(code,"refund",approve,idem("bound-refund-one-11"))).status,200);
  assert.equal((await machine(code,"refund",approve,idem("bound-refund-one-11"))).json.replayed,true);
  assert.equal((await machine(code,"refund",approve,idem("bound-refund-two-11"))).status,400);
  const shorthand={operation:"save",title:"Синтетический шаблон",text:"Ответ для магазина 11"};
  const saved=await machine(code,"quick-replies",shorthand,idem("bound-quick-reply-11"));
  assert.equal(saved.status,200,JSON.stringify(saved.json));
  assert.equal(saved.json.templates[0].text,shorthand.text);
  assert.equal((await db.query("SELECT account_id FROM funpay_quick_replies")).rows[0].account_id.toString(),"11");
  assert.equal((await machine(code,"quick-replies",shorthand,idem("bound-quick-reply-11"))).json.replayed,true);

  const old=await ownerPost("11",{operation:"list"});
  const serial=JSON.stringify(old.json);
  assert.ok(serial.includes("lot-create.commit")&&serial.includes("refund.commit"));
  assert.ok(old.json.activity.some(row=>row.action==="send"&&row.state==="unknown"));
  for(const secret of [code,"Synthetic buyer message","never-sent-credential","unsafe-secret-test-11",lost.text])
    assert.equal(serial.includes(secret),false,secret);
  assert.equal(Number((await db.query("SELECT COUNT(*) AS n FROM funpay_agent_writes")).rows[0].n),9);
  const rotated=(await ownerPost("11",{operation:"rotate",id,confirm:id})).json.code;
  assert.match(rotated,/^fpag1_/);assert.notEqual(rotated,code);
  assert.equal((await machine(code,"snapshot",{})).status,401);
  assert.equal((await machine(rotated,"snapshot",{})).status,200);
  // Keep the database record ID but replace the seller identity, as relinking
  // a shop could do. A previous token must not silently cross to it.
  await db.query("UPDATE marketplace_accounts SET external_id='99' WHERE id=11");
  assert.equal((await machine(rotated,"snapshot",{})).status,401);
  await db.query("UPDATE marketplace_accounts SET external_id='21' WHERE id=11");
  const live=machine(rotated,"history",{chat:"91",before:"99"});
  await new Promise(resolve=>setTimeout(resolve,130));
  assert.equal((await ownerPost("11",{operation:"revoke",id,confirm:id})).status,200);
  assert.equal((await live).status,401,"revoking while an upstream read is in flight must suppress the response");
  assert.equal((await machine(rotated,"snapshot",{})).status,401);

  const limited=(await ownerPost("11",{operation:"create",name:"Лимит",confirm_full_access:true})).json.code;
  let denied=false;
  for(let i=0;i<43;i++){
    const r=await machine(limited,"snapshot",{});
    if(r.status===429){assert.equal(r.headers["retry-after"],"60");denied=true;break;}
    assert.equal(r.status,200);
  }
  assert.ok(denied,"per-code rate limit");
  assert.deepEqual(errors,[]);assert.deepEqual(outsiders,[]);
  assert.equal(diagnostic.includes(code),false);assert.equal(diagnostic.includes(rotated),false);
  child.kill("SIGTERM");
  assert.equal(await exited,0,diagnostic);
  await bridge;
  assert.deepEqual(effects,[["send",11,false],["uncertain-send",11,false],["upload",11,false],["image",11,false],["review",11,false],
    ["raise",11,false],["publish",11,false],["edit",11,false],["refund",11,false]]);
});
