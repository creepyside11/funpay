/* Optional real-browser regressions. Run: node --test tests/browser/workbench.cjs
 * Requires Playwright + Chromium. No Telegram, FunPay or third-party requests. */
"use strict";
const {before, after, test} = require("node:test");
const assert = require("node:assert/strict");
const http = require("node:http");
const fs = require("node:fs/promises");
const path = require("node:path");
const { chromium } = require("playwright");

let server, origin, browser;
before(async () => {
  const root = path.join(__dirname, "../../miniapp");
  server = http.createServer(async (req, res) => {
    try {
      const file = new URL(req.url, "http://localhost").pathname.replace(/^\/miniapp\/?/, "") || "index.html";
      if (!/^[\w.-]+$/.test(file)) throw Error();
      const bytes = await fs.readFile(path.join(root, file));
      const types = {html:"text/html; charset=utf-8", js:"text/javascript; charset=utf-8", css:"text/css; charset=utf-8", webp:"image/webp", svg:"image/svg+xml"};
      res.writeHead(200, {"Content-Type":types[file.split(".").at(-1)] || "application/octet-stream"});
      res.end(bytes);
    } catch { res.writeHead(404); res.end(); }
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  origin = "http://127.0.0.1:" + server.address().port;
  browser = await chromium.launch({executablePath:process.env.TEST_CHROMIUM || undefined,
    args:["--no-sandbox","--disable-dev-shm-usage"], headless:true});
});
after(async () => { await browser?.close(); if (server) await new Promise(ok => server.close(ok)); });

const base = {state:"connected", account:{id:"20",key:"9",name:"FixtureShop",active_sales:1,currency:"RUB"},
  accounts:[{name:"FixtureShop",key:"9"},{name:"OtherShop",key:"11"}], settings:{}, orders:[], lots:[]};
async function surface(t, options = {}) {
  const ctx = await browser.newContext({viewport:{width:options.width || 360,height:740}, isMobile:true, hasTouch:true, locale:"ru-RU"});
  const page = await ctx.newPage(), requests = [], errors = [], external = [];
  page.setDefaultTimeout(4500);
  page.on("pageerror", e => errors.push(e.message));
  t.after(async () => { await ctx.close(); assert.deepEqual(errors, []); assert.deepEqual(external, []); });
  await ctx.route("**/*", async r => {
    const url = new URL(r.request().url());
    if (url.hostname === "telegram.org" && url.pathname === "/js/telegram-web-app.js") {
      const fake = "window.Telegram={WebApp:{initData:"+JSON.stringify(options.signed ? "test-boundary" : "")+
        ",ready(){},expand(){},setHeaderColor(){},setBackgroundColor(){},isVersionAtLeast(){return true;},"+
        "BackButton:{show(){this.visible=true;},hide(){this.visible=false;},onClick(f){this.press=f;}}}};";
      return r.fulfill({contentType:"text/javascript",body:fake});
    }
    if(options.media && Object.hasOwn(options.media,url.href))return r.fulfill(options.media[url.href]);
    if (url.origin !== origin) { external.push(url.hostname); return r.abort(); }
    if (!url.pathname.includes("/miniapp/api/")) return r.continue();
    const action = url.pathname.split("/").pop(), body = r.request().postDataJSON();
    requests.push({action, body});
    const result = await options.api?.(action, body, url);
    if (result !== undefined) return r.fulfill({status:result.status || 200,json:result.json ?? result});
    const defaults = {
      snapshot:base, plugins:{plugins:[]}, chats:{chats:[
        {id:"77",name:"First",text:"hello",time:"12:01"},{id:"88",name:"Second",text:"world",time:"12:02"}]},
      history:{messages:[{id:"1",author:body.chat === "77" ? "First" : "Second",text:"hello",time:"12:00"}]},
      "quick-replies":{templates:[]}, "team-orders":{members:[],self_id:"1",records:[]}, settings:{settings:{}}
    };
    assert.ok(Object.hasOwn(defaults, action), "unexpected fixture request: " + action);
    return r.fulfill({json:defaults[action]});
  });
  return {page, requests, open:q=>page.goto(origin+"/miniapp/"+q)};
}
const row = (p,id) => p.locator('#chat-list [data-chat-id="' + id + '"]');
const visible = async (p,selector) => p.locator(selector).waitFor({state:"visible"});
const clickClose = async p => { await p.locator("#thread-close").click(); await p.locator("#thread").waitFor({state:"hidden"}); };
const onePixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6EwgAAAAASUVORK5CYII=","base64");
test("catalog keeps the active game and filters, discloses native dependent ranges, and opens an offer", async t=>{
  const {page:p,open,requests}=await surface(t,{signed:true,width:340,api(action, body){
    if(action!=="showcase")return;
    if(body.operation==="games")return body.game
      ? {game:{id:"7",name:"Fixture Tower",sections:[{id:"lot-18",name:"Аккаунты"},{id:"chip-21",name:"Золото"}]}}
      : {games:[{id:"7",name:"Fixture Tower",count:2},{id:"8",name:"Fixture Race",count:1}]};
    const listing={id:"101",title:"Arcade account",seller:"Fixture vendor",amount:2,online:true,auto:false,price:"140.25",currency:"RUB",reviews:8};
    if(body.operation==="detail"){
      assert.equal(body.section,"lot-18");assert.equal(body.id,"101");
      return {listing:{...listing,description:"Детали предложения",
        attributes:[{name:"Регион",value:"Европа"}],url:"https://funpay.com/lots/offer?id=101"}};
    }
    if(body.operation==="list")return {title:"Аккаунты",flags:["online","desc"],currencies:["RUB"],at:"2026-03-21T11:55:00Z",
      total:1,next:null,revision:"fixture",listings:[listing],
      fields:[
        {key:"f-type",name:"Режим",kind:"select",conditions:[],options:[{value:"competitive",name:"Competitive"}]},
        {key:"f-elo",name:"CS Rating",kind:"range",conditions:[{key:"f-type",values:["competitive"]}],options:[]},
      ]};
  }});
  await open("#catalog");
  await p.getByRole("searchbox",{name:"Поиск игры или сервиса"}).fill("tower");
  assert.equal(await p.locator(".market-pick").count(),1);
  await p.getByRole("button",{name:/Fixture Tower/}).click();
  await p.getByRole("button",{name:/Аккаунты/}).click();
  await p.getByRole("button",{name:/Arcade account/}).waitFor();
  await p.getByText("Цена и фильтры",{exact:true}).click();
  await p.getByText("Фильтры категории",{exact:true}).click();
  assert.equal(await p.getByRole("textbox",{name:"CS Rating: от"}).isVisible(),false);
  await p.getByLabel("Режим",{exact:true}).selectOption("competitive");
  await p.getByRole("textbox",{name:"CS Rating: от"}).fill("120");
  await p.getByRole("textbox",{name:"Цена от",exact:true}).fill("95,75");
  await p.getByLabel("Порядок",{exact:true}).selectOption("price_up");
  await p.getByRole("checkbox",{name:"Продавцы онлайн"}).check();
  await p.getByRole("button",{name:"Показать предложения"}).click();
  await p.getByRole("button",{name:/Arcade account/}).click();
  assert.deepEqual(requests.filter(({action,body})=>action==="showcase"&&body.operation==="list").at(-1).body,{
    operation:"list",section:"lot-18",online:true,sort:"price_up",min:"95.75",max:"",
    filters:{"f-type":"competitive","f-elo":{"min":"120","max":""}},offset:0,
  });
  await p.getByRole("dialog",{name:"Arcade account"}).getByText("Детали предложения").waitFor();
  assert.equal(await p.getByRole("link",{name:"Открыть на FunPay"}).getAttribute("href"),"https://funpay.com/lots/offer?id=101");
  assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),340);
  await p.evaluate(()=>window.Telegram.WebApp.BackButton.press());
  await p.getByRole("dialog",{name:"Arcade account"}).waitFor({state:"hidden"});
  await p.getByText(/^Цена и фильтры ·/).click();
  assert.equal(await p.getByRole("textbox",{name:"Цена от",exact:true}).inputValue(),"95,75");
  await p.evaluate(()=>window.Telegram.WebApp.BackButton.press());
  await p.getByRole("button",{name:/Золото/}).waitFor();
});

test("catalog does not render late results after leaving an abandoned selection", async t=>{
  let arrived;
  const hold=new Promise(r=>arrived=r);
  const {page:p,open}=await surface(t,{signed:true,width:390,async api(action,body){
    if(action!=="showcase")return;
    if(body.operation==="games")return body.game
      ? {game:{id:"7",name:"Fixture first",sections:[{id:"lot-1",name:"Fixture old"},{id:"lot-2",name:"Fixture new"}]}}
      : {games:[{id:"7",name:"Fixture first",count:2}]};
    if(body.section==="lot-1")await hold;
    return {title:"Test",flags:["desc"],fields:[],currencies:["EUR"],total:1,next:null,revision:"r",
            listings:[{id:body.section,title:body.section==="lot-1"?"Old offer":"New offer",price:"1.50",currency:"EUR"}]};
  }});
  t.after(()=>arrived());
  await open("#catalog");
  await p.getByRole("button",{name:/Fixture first/}).click();
  await p.getByRole("button",{name:/Fixture old/}).click();
  await p.evaluate(()=>window.Telegram.WebApp.BackButton.press());
  await p.getByRole("button",{name:/Fixture new/}).click();
  arrived();
  await p.getByRole("button",{name:/New offer/}).waitFor();
  assert.equal(await p.getByRole("button",{name:/Old offer/}).count(),0);
});

test("compact actions remain usable at narrow mobile widths",async t=>{
  const projects=[320,360,390,430];
  for(const width of projects){
    const {open,page:p}=await surface(t,{width});
    await open("?demo=1#plugins");
    const filters=p.locator("#plugin-filters button");
    assert.ok(await filters.count()>=4);
    for (const control of await filters.all()){
      const box=await control.boundingBox(); assert.ok(box.height>=43.9&&box.x>=0&&box.x+box.width<=width+0.1);
    }
    await p.locator('.plugin-more summary').first().click();
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
    await open("?demo=1#orders");
    const ledger=p.locator("#team-ledger-open");
    await ledger.click();
    assert.ok((await p.locator(".ledger-edit").first().boundingBox()).height>=44);
    assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth),width);
    await open("?demo=1#chats");
    for(const control of await p.locator("#chat-filters button").all()){
      const box=await control.boundingBox();
      assert.ok(box.height>=43.9&&box.x+box.width<=width+0.1, JSON.stringify({width,box}));
      const actual=await control.evaluate(b=>[b.textContent,b.scrollWidth,b.clientWidth]);
      assert.ok(actual[1]<=actual[2]+1, JSON.stringify({width,actual}));
    }
  }
});

async function attach(p, file) {
  const chooser = p.waitForEvent("filechooser");
  await p.locator("#attach").click();
  await (await chooser).setFiles(file);
}
test("a Telegram notification opens only its account and chat; busy primary history is retried before templates", async t => {
  let n = 0;
  const {page:p, open, requests} = await surface(t,{signed:true,api(action) {
    if (action === "history" && ++n === 1) return {status:429,json:{error:"Дождитесь окончания операции."}};
  }});
  await open("?inbox_account=9&inbox_shop=20&inbox_chat=77");
  await visible(p,"#thread[open] .bubble");
  assert.match(await p.locator("#thread-name").innerText(),/First/);
  assert.equal(new URL(p.url()).hash,"#chats"); assert.equal(new URL(p.url()).search,"");
  await p.waitForFunction(()=>document.querySelector("#quick-toolbar") && !document.querySelector("#quick-toolbar").hidden);
  assert.equal(requests.filter(r=>r.action==="history").length,2);
  assert.ok(requests.filter(r=>r.action==="history").every(r=>r.body.chat==="77" && r.body.account==="9"));
  assert.equal(requests.some(r=>r.action==="switch"),false);
  await clickClose(p); await p.locator("#refresh").click();
  await visible(p,'[data-chat-id="88"]'); assert.equal(await p.locator("#thread").isVisible(),false);
});
test("stale notification with an identical chat number in another account never opens history or changes account",async t=>{
  const {page:p,open,requests}=await surface(t,{signed:true});
  await open("?inbox_account=11&inbox_shop=30&inbox_chat=77"); await visible(p,"#inbox-entry");
  assert.match(await p.locator("#inbox-entry").innerText(),/другому аккаунту/);
  assert.equal(requests.some(r=>["history","switch","send"].includes(r.action)),false);
  await p.locator("#inbox-entry a").click(); await visible(p,"#bot"); assert.equal(requests.some(r=>r.action==="switch"),false);
});
test("relinking a seller under the same saved slot invalidates an old Mini App chat shortcut",async t=>{
  const {page:p,open,requests}=await surface(t,{signed:true});
  await open("?inbox_account=9&inbox_shop=999&inbox_chat=77"); await visible(p,"#inbox-entry");
  assert.equal(await p.locator("#thread").isVisible(),false);assert.equal(requests.some(r=>r.action==="history"),false);
});
test("drafts are per buyer, searchable, restored, and cleared only by a confirmed message; preview alone never sends",async t=>{
  const {page:p,open,requests}=await surface(t);
  await open("?demo=1#chats");
  await row(p,"1").click(); assert.equal(await p.locator("#reply-send").isDisabled(),true);
  await p.locator("#reply").fill("Проверю остаток"); await clickClose(p);
  await row(p,"2").click(); assert.equal(await p.locator("#reply").inputValue(),""); await clickClose(p);
  await p.locator("#inbox-draft-tab").click(); assert.equal(await p.locator("#chat-list .chat-row").count(),1);
  await p.locator("#chat-search").fill("оСтАтОк"); assert.equal(await row(p,"1").isVisible(),true);
  await row(p,"1").click(); assert.equal(await p.locator("#reply").inputValue(),"Проверю остаток");
  await attach(p,{name:"proof.png",mimeType:"image/png",buffer:onePixel});
  await visible(p,"#photo-review"); assert.equal(await p.locator("#messages .mine").count(),0);
  await p.locator("#photo-remove").click(); assert.equal(await p.locator("#photo-review").isVisible(),false);
  await attach(p,{name:"proof.png",mimeType:"image/png",buffer:onePixel}); await visible(p,"#photo-review");
  await p.getByRole("button",{name:"Отправить фото",exact:true}).click();
  await visible(p,'#messages img[alt="Фото в демо-чате"]');
  assert.equal(await p.locator("#reply").inputValue(),"Проверю остаток");
  await p.locator("#reply").press("Control+Enter");
  await p.waitForFunction(()=>document.querySelector("#reply").value==="");
  assert.equal(await p.locator("#messages .mine").count(),2);
  await clickClose(p); assert.equal(await p.locator("#inbox-drafts").textContent(),"0");
  assert.equal(requests.length,0);
});
test("an older send settling cannot clear or disable a different buyer's draft",async t=>{
  let finish, started; const begun=new Promise(ok=>started=ok);
  const {page:p,open,requests}=await surface(t,{signed:true,api:async(action,body)=>{
    if (action==="send") {started(); await new Promise(ok=>finish=ok);return {sent:{id:"62",mine:true,text:body.text}};}
  }});
  await open("#chats"); await row(p,"77").click(); await visible(p,"#thread .bubble");
  await p.locator("#reply").fill("Для первого"); await p.locator("#reply-send").click(); await begun;
  await clickClose(p); await row(p,"88").click(); await p.locator("#reply").fill("Для второго");
  assert.equal(await p.locator("#reply-send").isDisabled(),false); finish();
  await p.waitForFunction(()=>document.querySelector("#inbox-drafts").textContent==="1");
  assert.equal(await p.locator("#reply").inputValue(),"Для второго");
  await clickClose(p); await row(p,"77").click(); assert.equal(await p.locator("#reply").inputValue(),"");
  assert.deepEqual(requests.filter(r=>r.action==="send").map(r=>[r.body.chat,r.body.text]),[["77","Для первого"]]);
});
test("order and chat buyer filters do not conflate partial names or send anything", async t=>{
  const {page:p,open}=await surface(t); await open("?demo=1#orders");
  await p.locator("#order-search").fill("arcadia"); await p.locator("#orders-list .order-row").first().click();
  await p.getByRole("button",{name:"Найти чат покупателя"}).click(); await visible(p,"#chat-buyer-filter");
  assert.equal(await p.locator("#chat-list .chat-row").count(),1); assert.equal(await p.locator("#thread").isVisible(),false);
  await row(p,"1").click(); await p.locator("#thread-orders").click(); await visible(p,"#order-buyer-filter");
  assert.equal(await p.locator("#orders-list .order-row").count(),1);
  await p.locator("#order-buyer-filter button").click();
  assert.ok((await p.locator("#orders-list .order-row").count())>1);
});
test("guest without order or reply permissions never sees writer or order shortcuts",async t=>{
  const {page:p,open,requests}=await surface(t,{signed:true,api(action){
    if(action==="snapshot")return {...base,permissions:["chats"],account:{...base.account,key:"guest-fixture"}};
  }});
  await open("?guest=guest-fixture#chats"); await row(p,"77").click(); await visible(p,"#thread .bubble");
  for(const id of ["#compose","#thread-orders","#quick-toolbar","#inbox-draft-tab"]){
    assert.equal(await p.locator(id).isVisible(),false,id);
  }
  assert.equal(requests.some(r=>r.action==="quick-replies" || r.action==="send"),false);
});

test("plugin pins survive a reload, never start a disabled module, and state and text filters compose",async t=>{
  let pinned=false;
  const defs=()=>[
    {uuid:"alpha",name:"Статус",version:"1",description:"Ответ на команду",installed:true,enabled:false,settings:true,pinned},
    {uuid:"beta",name:"Лоты",version:"2",description:"Категории",installed:true,enabled:true,settings:true,pinned:false},
    {uuid:"gamma",name:"Каталог",version:"1",description:"Пример",installed:false,enabled:false,settings:false,pinned:false},
  ];
  const {page:p,open,requests}=await surface(t,{signed:true,api(action,body){
    if(action==="plugins")return {plugins:defs(),pins_available:true};
    if(action==="plugin") {
      assert.equal(body.action,"pin"); assert.equal(body.uuid,"alpha");
      pinned=body.value; return {uuid:"alpha",pinned};
    }
  }});
  await open("#plugins");
  await p.getByRole("button",{name:"Закрепить Статус",exact:true}).click();
  await visible(p,'[data-plugin-id="alpha"].is-pinned');
  await p.reload(); await visible(p,'[data-plugin-id="alpha"].is-pinned');
  await p.locator('#plugin-filters [data-filter="pinned"]').click();
  assert.equal(await p.locator(".plugin-card").count(),1);
  assert.equal(await p.getByRole("switch",{name:"Включить Статус"}).getAttribute("aria-checked"),"false");
  await p.locator("#plugin-state").selectOption("on"); await visible(p,".plugin-empty");
  await p.locator("#plugin-state").selectOption("off"); await p.locator("#plugin-search").fill("КоМаНдУ");
  assert.equal(await p.locator(".plugin-card").count(),1);
  await p.getByRole("button",{name:"Открепить Статус",exact:true}).click(); await visible(p,".plugin-empty");
  assert.deepEqual(requests.filter(r=>r.action==="plugin").map(r=>[r.body.action,r.body.value]),[["pin",true],["pin",false]]);
});
test("filtering a long live menu does not submit, retains original button IDs and can be reset",async t=>{
  const keys=Array.from({length:10},(_,i)=>({id:i,label:"Раздел "+i}));
  keys[7]={id:7,label:"Настройки отчётов"};
  const {page:p,open,requests}=await surface(t,{signed:true,api(action,body){
    if(action==="plugins")return {plugins:[{uuid:"a",name:"Проверка",version:"1",description:"",
      installed:true,enabled:true,settings:true,pinned:false}]};
    if(action==="menu") return {step:"test-step",blocks:[{text:body.tool?"Меню плагина":"Открыты отчёты",
      rows:body.tool?keys.map(k=>[k]):[]}],alerts:[],prompt:false};
  }});
  await open("#plugins"); await p.getByRole("button",{name:"Настроить",exact:true}).click();
  const field=p.getByRole("searchbox",{name:"Найти действие в этом меню"});
  await field.fill("отчетов"); assert.equal(await p.locator(".menu-row:not([hidden])").count(),1);
  assert.equal(requests.filter(r=>r.action==="menu").length,1);
  await p.locator(".action-search-reset").click(); assert.equal(await p.locator(".menu-row:not([hidden])").count(),10);
  await field.fill("отч"); await p.getByRole("button",{name:"Настройки отчётов"}).click();
  await p.getByText("Открыты отчёты",{exact:true}).waitFor();
  assert.deepEqual(requests.filter(r=>r.action==="menu")[1].body,{step:"test-step",button:7,account:"9"});
});

test("owner can filter the whole team ledger, mark one demo order and see totals move without money transfers", async t=>{
  const {page:p,open,requests}=await surface(t);
  await open("?demo=1#orders"); await p.locator("#team-ledger-open").click();
  const tile=k=>p.locator('#ledger-tabs [data-state="'+k+'"]');
  await p.locator("#ledger-rows .ledger-row").first().waitFor();
  assert.equal(await tile("all").locator("strong").innerText(),"3");
  await p.locator("#ledger-member").selectOption("2"); await tile("unpaid").click();
  assert.equal(await p.locator(".ledger-row").count(),1);
  assert.match(await p.locator(".ledger-row").innerText(),/Алексей/);
  await p.locator(".ledger-row .ledger-edit").click(); await visible(p,"#team-order-editor");
  await p.locator("#team-order-paid").check(); await p.locator('#team-order-form button[type="submit"]').click();
  await p.waitForFunction(()=>document.querySelector('#ledger-tabs [data-state="unpaid"] strong').textContent==="0");
  assert.equal(await p.locator(".ledger-row").count(),0);
  assert.equal(await tile("paid").locator("strong").innerText(),"2");
  await tile("paid").click(); assert.equal(await p.locator(".ledger-row").count(),2);
  await p.locator("#ledger-close").click();
  assert.equal(await p.locator("#orders").isVisible(),true);assert.equal(requests.length,0);
});
test("a sales page arriving during team loading gets exact annotations, not mistaken unassigned rows",async t=>{
  let release, start; const inside=new Promise(ok=>start=ok);
  const old={id:"OLD0001",title:"Old assigned",buyer:"Buyer",date:"2026-01-02T10:00:00Z",status:"closed",price:50,currency:"RUB"};
  const sale2={...old,id:"NEW0002",title:"No assignee"};
  const member={id:"83",name:"Олег"};
  const {page:p,open,requests}=await surface(t,{signed:true,api:async(action,body,url)=>{
    if(action==="snapshot")return {...base,orders:url.searchParams.has("fast")?null:[old,sale2]};
    if(action==="team-orders") {
      if(body.order_ids?.length===0 && !release){start();await new Promise(ok=>release=ok);}
      return {members:[member],self_id:"1",records:body.order_ids?.includes(old.id)
        ? [{order_id:old.id,assignee_id:"83",assignee_name:"Олег",paid:false,version:4}]:[]};
    }
  }});
  await open("#orders");await inside;
  await p.locator("#orders-list .order-row").first().waitFor();
  assert.equal(await p.locator(".team-order-meta").count(),0);
  release(); await p.locator('[data-team-order-id="OLD0001"] .team-order-person').waitFor();
  assert.equal(await p.locator('[data-team-order-id="OLD0001"] .team-order-person').innerText(),"Олег");
  await p.locator('#team-orders-filters [data-filter="unassigned"]').click();
  assert.equal(await p.locator("#orders-list .order-row").count(),1);
  assert.match(await p.locator("#orders-list").innerText(),/NEW0002/);
  assert.ok(requests.filter(r=>r.action==="team-orders").every(r=>Array.isArray(r.body.order_ids)&&r.body.order_ids.length<=150));
});
test("a slow prior ledger filter cannot overwrite a more recent filter",async t=>{
  let release,start;const pending=new Promise(ok=>start=ok);
  const {page:p,open}=await surface(t,{signed:true,api:async(action,body)=>{
    if(action!=="team-orders" || body.operation!=="ledger") return;
    if(body.state==="unpaid"){start();await new Promise(ok=>release=ok);}
    const paid=body.state==="paid";
    return {members:[{id:"1",name:"Я"}],self_id:"1",totals:{all:2,paid:1,unpaid:1},next:null,
      records:[{order_id:paid?"PAID01":"UNPAID02",assignee_id:"1",assignee_name:"Я",paid,updated_at:"2026-01-01T10:00:00Z",version:1}]};
  }});
  await open("#orders");await p.locator("#team-ledger-open").click();await visible(p,".ledger-row");
  await p.locator('#ledger-tabs [data-state="unpaid"]').click();await pending;
  await p.locator('#ledger-tabs [data-state="paid"]').click();await p.getByText("#PAID01",{exact:true}).waitFor();
  const received=p.waitForResponse(r=>r.url().endsWith("/team-orders")&&r.request().postDataJSON().state==="unpaid");
  release();await received;await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.equal(await p.locator(".ledger-order strong").innerText(),"#PAID01");
});

test("launching chat does not scrape sales or lots; only the opened section loads once and is reused",async t=>{
  const parts=[];
  const {page:p,open}=await surface(t,{signed:true,api(action,body,url){
    if(action!=="snapshot") return;
    const part=url.searchParams.get("part"); if(part)parts.push(part);
    return {...base,orders:part==="orders"?[]:null,lots:part==="lots"?[]:null};
  }});
  await open("#chats"); await row(p,"77").waitFor(); assert.deepEqual(parts,[]);
  await p.locator('[data-nav="lots"]').click(); await p.getByText("Лоты не найдены",{exact:true}).waitFor();
  assert.deepEqual(parts,["lots"]);
  await p.locator('[data-nav="orders"]').click(); await p.getByText("Заказы не найдены",{exact:true}).waitFor();
  assert.deepEqual(parts,["lots","orders"]);
  await p.locator('[data-nav="chats"]').click();await row(p,"77").waitFor();
  await p.locator('[data-nav="lots"]').click();await p.getByText("Лоты не найдены",{exact:true}).waitFor();
  assert.deepEqual(parts,["lots","orders"]);
});
test("Telegram Back closes only the top dialog and preserves the draft before returning to the prior section",async t=>{
  const {page:p,open}=await surface(t,{signed:true}); await open("#overview");
  await p.locator('[data-nav="chats"]').click();await row(p,"77").click();await visible(p,"#thread .bubble");
  await p.locator("#reply").fill("Оставить текст");await p.locator("#quick-open").click();await visible(p,"#quick-sheet");
  const back=()=>p.evaluate(()=>window.Telegram.WebApp.BackButton.press());
  await back();await p.locator("#quick-sheet").waitFor({state:"hidden"});
  assert.equal(await p.locator("#thread").isVisible(),true);assert.equal(await p.locator("#reply").inputValue(),"Оставить текст");
  await back();await p.locator("#thread").waitFor({state:"hidden"});
  await p.waitForFunction(()=>document.querySelector("#inbox-drafts").textContent==="1");
  await back();await visible(p,"#overview");
  assert.equal(await p.evaluate(()=>window.Telegram.WebApp.BackButton.visible),false);
});

test("revoked team access clears drafts, hidden rows and cached buyer data",async t=>{
  let revoked=false;
  const {page:p,open}=await surface(t,{signed:true,api(action,body,url){
    if(action==="snapshot"){
      if(revoked)return {status:403,json:{error:"Доступ отозван",access_revoked:true}};
      return {...base,permissions:["chats","orders","reply"],account:{...base.account,key:"guest-fixture"},
        orders:url.searchParams.has("part")?[{id:"ORD123",buyer:"PRIVATE_BUYER",title:"PRIVATE_LOT",price:99,status:"PAID"}]:null};
    }
    if(action==="chats")return {chats:[{id:"77",name:"PRIVATE_BUYER",text:"PRIVATE_PREVIEW"}]};
  }});
  await open("?guest=guest-fixture#orders");
  await p.locator("#orders-list .order-row").first().waitFor();
  await p.locator('[data-nav="chats"]').click();await row(p,"77").click();await visible(p,"#thread .bubble");
  await p.locator("#reply").fill("PRIVATE_DRAFT");await clickClose(p);await p.getByText("PRIVATE_DRAFT",{exact:false}).first().waitFor();
  revoked=true;await p.locator("#refresh").click();await p.locator('body[data-state="unavailable"]').waitFor();
  const scene=await p.evaluate(()=>document.body.textContent+" "+Array.from(document.querySelectorAll("input,textarea")).map(n=>n.value).join(" "));
  for(const secret of ["PRIVATE_BUYER","PRIVATE_LOT","PRIVATE_PREVIEW","PRIVATE_DRAFT"]) assert.equal(scene.includes(secret),false,secret);
});

test("stock filters distinguish zero, low and unpublished quantities without touching marketplace",async t=>{
  const rows=[
    ["01","Витрина 20","Steam",null],["02","Витрина 3","Steam",2],
    ["03","Другой раздел","Discord",0],["04","Витрина 11","Steam",9],["05","Пусто","Steam",0],
  ].map(([id,title,category,amount])=>({id,title,category,amount,price:50,currency:"RUB",auto:true}));
  const {page:p,open,requests}=await surface(t,{signed:true,width:320,api(a,b,url){
    if(a==="snapshot")return {...base,lots:url.searchParams.get("part")==="lots"?rows:null};
  }});
  await open("#lots");await p.locator("#lots-list .lot-card").first().waitFor();
  await p.getByText("Остаток не указан",{exact:true}).waitFor();await p.locator("#lot-controls summary").click();
  await p.locator("#lot-category").selectOption("Steam");await p.locator("#lot-sort").selectOption("stock");
  assert.deepEqual(await p.locator(".lot-card strong").allTextContents(),["Пусто","Витрина 3","Витрина 11","Витрина 20"]);
  await p.locator('#lot-filters [data-filter="low"]').click();
  assert.deepEqual(await p.locator(".lot-card strong").allTextContents(),["Витрина 3"]);
  await p.locator('#lot-filters [data-filter="empty"]').click();
  assert.deepEqual(await p.locator(".lot-card strong").allTextContents(),["Пусто"]);
  await p.locator("#lot-search").fill("нет такого");assert.equal(await p.locator(".lot-card").count(),0);
  await p.locator("#lot-reset").click();assert.equal(await p.locator(".lot-card").count(),5);
  assert.equal(await p.locator("#lot-sort").inputValue(),"source");assert.equal(await p.locator("#lot-category").inputValue(),"");
  assert.equal(requests.some(r=>r.action!=="snapshot"),false);
});

test("plugin form resumes read-only after closing and can restart without saving typed text",async t=>{
  let paused=false, writes=0, roots=0, resumes=0;
  const {page:p,open}=await surface(t,{signed:true,api(a,b){
    if(a==="plugins")return {plugins:[{uuid:"u",name:"Статус",version:"1",description:"Тест",installed:true,enabled:true,settings:true,can_resume:paused}]};
    if(a==="menu"){
      if(b.tool&&!b.resume){roots++;paused=false;return {step:"home",prompt:false,blocks:[{text:"Настройки",rows:[[{id:0,label:"Изменить подпись"}]]}],alerts:[]};}
      if(b.resume)resumes++;if(b.text)writes++;
      paused=true;return {step:"edit",prompt:true,input_kind:"text",blocks:[{text:"Введите подпись",rows:[]}],alerts:[]};
    }
  }});
  await open("#plugins");await p.getByRole("button",{name:"Настроить",exact:true}).click();
  await p.getByRole("button",{name:"Изменить подпись"}).click();await p.locator("#panel textarea").fill("НЕ ОТПРАВЛЕНО");
  await p.locator("#panel-close").click();await p.getByRole("button",{name:"Продолжить настройку"}).click();
  await p.locator("#panel textarea").waitFor();assert.equal(await p.locator("#panel textarea").inputValue(),"");
  assert.deepEqual([roots,resumes,writes],[1,1,0]);
  await p.getByRole("button",{name:"В начало",exact:true}).click();await p.getByRole("button",{name:"Изменить подпись"}).waitFor();
  assert.deepEqual([roots,resumes,writes],[2,1,0]);
});

test("cabinet, plugin workshop, team ledger and thread fit small phones and desktop",async t=>{
  async function check(p,scope="html"){
    const sizes=await p.locator(scope).evaluate(e=>({content:e.scrollWidth,box:e.clientWidth}));
    assert.ok(sizes.content<=sizes.box+1,"horizontal overflow in "+scope+": "+JSON.stringify(sizes));
  }
  async function capture(p,name){
    const dir=process.env.WORKBENCH_SCREENSHOTS;
    if(!dir)return;
    await fs.mkdir(dir,{recursive:true});
    await p.screenshot({path:path.join(dir,name+".png"),animations:"disabled",timeout:5000});
  }
  for(const width of [320,390,768,1280]){
    const {page:p,open}=await surface(t,{width});await open("?demo=1#plugins");
    await p.locator(".plugin-card").first().waitFor();await check(p);await check(p,"#plugins");
    if(width===390||width===1280)await capture(p,"plugins-"+width);
    await p.locator('[data-nav="orders"]').click();await p.locator("#team-ledger-open").click();
    await p.locator(".ledger-row").first().waitFor();await check(p,"#team-ledger");await check(p,".ledger-body");
    if(width===390)await capture(p,"ledger-"+width);
    await p.locator("#ledger-close").click();await p.locator('[data-nav="chats"]').click();
    await row(p,"0").click();await p.locator("#thread .bubble").first().waitFor();
    await check(p,"#thread");await check(p,"#messages");
    const bounds=await p.locator("#compose").evaluate(f=>Array.from(f.querySelectorAll("button,textarea"),e=>{
      const {x,right,width,y,bottom}=e.getBoundingClientRect();return {x,right,width,y,bottom};
    }));
    assert.ok(bounds.every(b=>b.width>=36 && b.x>=0 && b.right<=width+1),"clipped controls at "+width);
    if(width===390)await capture(p,"thread-"+width);
  }
});

test("reading older history retains position, counts only new incoming messages and preserves large ID order",async t=>{
  const first=9007199254740991n;
  const feed=Array.from({length:36},(_,i)=>({id:String(first+BigInt(i)),author:"First",text:"Строка "+i,
    time:"11:00",day:i<15?"2026-12-01":"2026-12-02"}));
  const {page:p,open,requests}=await surface(t,{signed:true,api(a){if(a==="history")return {messages:[...feed].reverse()};}});
  await p.clock.install();await open("#chats");await row(p,"77").click();await p.locator("#thread .bubble").first().waitFor();
  assert.deepEqual(await p.locator(".feed-day").evaluateAll(nodes=>nodes.map(n=>n.dateTime)),["2026-12-01","2026-12-02"]);
  assert.match(await p.locator(".feed-day").first().innerText(),/декабря/);
  assert.equal(await p.locator("#messages .bubble>p").first().innerText(),"Строка 0");
  assert.equal(await p.locator("#messages .bubble>p").last().innerText(),"Строка 35");
  await p.locator("#messages .bubble").first().evaluate(n=>n.dataset.readerAnchor="preserved");
  await p.locator("#timeline").evaluate(el=>{el.scrollTop=0;});
  feed.push({id:String(first+36n),author:"First",text:"Новое",day:"2026-12-02",time:"11:01"},
    {id:String(first+37n),mine:true,author:"Shop",text:"Своё со второго устройства",time:"11:02"});
  const update=p.waitForResponse(r=>r.url().endsWith("/history"));await p.clock.fastForward(12500);await update;
  await p.locator("#thread-jump").waitFor();assert.equal(await p.locator("#thread-jump").innerText(),"↓ Новые сообщения: 1");
  assert.equal(await p.locator("#timeline").evaluate(el=>el.scrollTop),0);
  assert.equal(await p.locator("#messages .bubble").first().getAttribute("data-reader-anchor"),"preserved");
  assert.equal(requests.filter(r=>r.action==="history").at(-1).body.after,String(first+35n));
  await p.locator("#thread-jump").click();await p.locator("#thread-jump").waitFor({state:"hidden"});
  assert.ok(await p.locator("#timeline").evaluate(el=>el.scrollHeight-el.scrollTop-el.clientHeight<2));
  assert.equal(requests.some(r=>r.action==="send"),false);
});

test("short keyboard and landscape viewports keep a readable thread, preview, templates and send controls",async t=>{
  for(const [width,height] of [[320,400],[412,315],[740,320]]){
    const {page:p,open}=await surface(t,{width});await open("?demo=1#chats");
    await row(p,"0").click();await p.locator("#thread .bubble").first().waitFor();
    const draft="Сохранить длинный черновик даже при повороте экрана";
    await p.locator("#reply").fill(draft);await p.setViewportSize({width,height});
    await attach(p,{name:"proof.png",mimeType:"image/png",buffer:onePixel});await visible(p,"#photo-review");
    await p.locator("#thread.short-viewport").waitFor();
    const proof=await p.evaluate(()=>Object.fromEntries(["#thread-close","#attach","#reply","#reply-send","#quick-open","#photo-remove"].map(id=>{
      const rect=document.querySelector(id).getBoundingClientRect();return [id,[rect.top,rect.bottom,rect.width,rect.height]];
    })));
    assert.ok(Object.values(proof).every(([top,bottom,w,h])=>top>=0&&bottom<=height+1&&w>=36&&h>=36),JSON.stringify(proof));
    assert.ok(await p.locator("#timeline").evaluate(el=>el.clientHeight>=78),"not enough readable conversation at "+width+"×"+height);
    const target=await p.locator("#reply-send").boundingBox();assert.ok(target.height>=44&&target.width>=44);
    await p.setViewportSize({width:390,height:780});await p.locator("#thread:not(.short-viewport)").waitFor();
    assert.equal(await p.locator("#reply").inputValue(),draft);assert.equal(await p.locator("#photo-review").isVisible(),true);
  }
});

test("sending while history is in flight keeps one correctly ordered copy of every bubble",async t=>{
  let release,started;const paused=new Promise(ok=>started=ok);
  const first={id:"1",author:"First",text:"Начало",time:"12:00",day:"2026-12-01"};
  const mine={id:"2",mine:true,author:"Shop",text:"Мой ответ",time:"12:01",day:"2026-12-01"};
  const last={id:"3",author:"First",text:"Принято",time:"12:02",day:"2026-12-01"};
  const {page:p,open}=await surface(t,{signed:true,api:async(a,b)=>{
    if(a==="send")return {sent:{...mine,id:2}};
    if(a==="history" && b.after){started();await new Promise(ok=>release=ok);return {messages:[last,mine,first]};}
    if(a==="history")return {messages:[first]};
  }});
  await p.clock.install();await open("#chats");await row(p,"77").click();await visible(p,"#thread .bubble");
  await visible(p,"#quick-toolbar");await p.clock.fastForward(12500);await paused;
  await p.locator("#reply").fill("Мой ответ");await p.locator("#reply-send").click();
  await p.locator("#messages").getByText("Мой ответ",{exact:true}).waitFor();assert.equal(await p.locator("#reply").inputValue(),"");
  release();await p.locator("#messages").getByText("Принято",{exact:true}).waitFor();
  assert.deepEqual(await p.locator("#messages .bubble>p").allTextContents(),["Начало","Мой ответ","Принято"]);
});

test("an obsolete access denial cannot erase the freshly authorized guest view",async t=>{
  let roleChanged=false,release,started;const paused=new Promise(ok=>started=ok);
  const {page:p,open}=await surface(t,{signed:true,api:async(a,b,url)=>{
    if(a==="snapshot" && url.searchParams.has("part") && !roleChanged){
      started();await new Promise(ok=>release=ok);
      return {status:403,json:{error:"Старый доступ отозван",access_revoked:true}};
    }
    if(a==="snapshot")return {...base,permissions:roleChanged?["chats"]:["chats","orders"],
      account:{...base.account,key:"guest-fixture"},orders:null,lots:null};
  }});
  await open("?guest=guest-fixture#chats");await row(p,"77").waitFor();
  await p.locator('[data-nav="orders"]').click();await paused;
  await p.locator('[data-nav="chats"]').click();await row(p,"77").waitFor();
  roleChanged=true;await p.locator("#refresh").click();
  await p.waitForFunction(()=>document.querySelector('[data-nav="orders"]').hidden &&
    document.querySelector('#refresh').getAttribute("aria-busy")!=="true");
  await row(p,"77").click();await visible(p,"#thread .bubble");
  const settled=p.waitForResponse(r=>r.status()===403);release();await settled;
  await p.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert.equal(await p.locator("body").getAttribute("data-state"),"connected");
  assert.equal(await p.locator("#thread").isVisible(),true);assert.equal(await row(p,"77").count(),1);
});

test("open and zoom a buyer photo inside chat; Telegram Back clears the viewer, not the draft",async t=>{
  const first="https://sfunpay.com/s/chat/fixture/original.jpg", alternate="https://sfunpay.com/s/chat/fixture/alt.gif";
  const {page:p,open,requests}=await surface(t,{signed:true,width:320,
    media:{[first]:{status:404,body:"not found"},[alternate]:{contentType:"image/gif",
      body:Buffer.from("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw==","base64")}},
    api(a){if(a==="history")return {messages:[{id:"1",author:"First",text:"Фото заказа",image:first,image_alternates:[alternate]}]};}});
  await open("#chats");await row(p,"77").click();
  await p.waitForFunction(()=>document.querySelector("#messages .chat-image img")?.naturalWidth>0);
  await p.locator("#reply").fill("Мой черновик");
  await p.getByRole("link",{name:"Открыть фото в чате"}).click();
  await visible(p,"#photo-view[open]");await p.waitForFunction(()=>!document.querySelector("#photo-zoom").disabled);
  assert.equal(await p.locator("#photo-caption").innerText(),"Фото заказа");
  assert.equal(await p.locator("#photo-original").getAttribute("href"),first);
  assert.equal(await p.locator("#photo-large").getAttribute("src"),alternate);
  await p.locator("#photo-zoom").click();assert.equal(await p.locator("#photo-zoom").getAttribute("aria-pressed"),"true");
  assert.equal(await p.locator("#photo-stage").evaluate(n=>n.scrollWidth>n.clientWidth),true);
  await p.evaluate(()=>Telegram.WebApp.BackButton.press());
  await p.locator("#photo-view").waitFor({state:"hidden"});
  await p.waitForFunction(()=>!document.querySelector("#photo-large").hasAttribute("src"));
  assert.equal(await p.locator("#photo-caption").textContent(),"");assert.equal(await p.locator("#thread").isVisible(),true);
  assert.equal(await p.locator("#reply").inputValue(),"Мой черновик");
  assert.equal(requests.some(r=>r.action==="image"||r.action==="send"),false);
  const invalid=await p.evaluate(()=>["javascript:alert(1)","https://funpay.com.example.test/a.jpg",
    "https://sfunpay.com/s/avatar/x/a.jpg","https://user:pass@funpay.com/a.png","https://sfunpay.com:8443/s/chat/a.jpg"].map(FunPayPhotos.remote));
  assert.deepEqual(invalid,[null,null,null,null,null]);
});
