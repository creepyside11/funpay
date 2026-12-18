/* The real aiohttp application, Telegram signature verifier and aiogram router.
 * Only the external Telegram/FunPay service boundary and storage are fixtures. */
"use strict";
const {test} = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {once} = require("node:events");
const path = require("node:path");
const {chromium} = require("playwright");

test("actual Mini App entry, signed inbox reply and installed plugin form work end to end", {timeout:30000}, async t=>{
  const root=path.resolve(__dirname,"../..");
  const child=spawn(process.env.FUNPAY_TEST_PYTHON || "python3",[path.join(__dirname,"runtime_fixture.py")],
    {cwd:root,env:{...process.env,PYTHONDONTWRITEBYTECODE:"1"},stdio:["ignore","pipe","pipe"]});
  let diagnostic="";child.stderr.on("data",b=>diagnostic=(diagnostic+b).slice(-2000));
  const closed=once(child,"close");
  t.after(async()=>{
    if(child.exitCode===null && child.signalCode===null)child.kill("SIGTERM");
    const [code]=await closed; assert.equal(code,0,diagnostic);
  });
  const reader=createInterface({input:child.stdout});
  const first=new Promise((resolve,reject)=>{
    reader.once("line",line=>{try{resolve(JSON.parse(line));}catch(e){reject(e);}});
    child.once("error",reject);
    child.once("close",()=>reject(Error("Fixture did not start: "+diagnostic)));
  });
  const {url,auth}=await first;
  const browser=await chromium.launch({executablePath:process.env.TEST_CHROMIUM||undefined,
    args:["--no-sandbox","--disable-dev-shm-usage"],headless:true});
  t.after(()=>browser.close());
  const context=await browser.newContext({viewport:{width:360,height:740},isMobile:true,hasTouch:true,locale:"ru-RU"});
  const page=await context.newPage(), denied=[], errors=[], status=[], styles=[];
  page.setDefaultTimeout(5000);
  page.on("pageerror",e=>errors.push(e.message));
  page.on("response",r=>{
    if(r.url().includes("/miniapp/api/"))status.push(r.status());
    if(r.url().includes("/miniapp/desk-layout.css"))styles.push([r.status(),r.headers()["content-type"]]);
  });
  await context.route("**/*",route=>{
    const u=new URL(route.request().url());
    if(u.hostname==="telegram.org"&&u.pathname==="/js/telegram-web-app.js"){
      return route.fulfill({contentType:"text/javascript",body:"window.Telegram={WebApp:{initData:"+JSON.stringify(auth)+
        ",ready(){},expand(){},setHeaderColor(){},setBackgroundColor(){},isVersionAtLeast(){return false;}}};"});
    }
    if(u.origin!==url){denied.push(u.host);return route.abort();}
    return route.continue();
  });
  const response=await page.goto(url+"/miniapp/?inbox_account=9&inbox_shop=8&inbox_chat=91");
  assert.ok(response.headers()["content-security-policy"].includes("default-src 'self'"));
  await page.locator("#thread[open] .bubble").first().waitFor();
  assert.equal(styles.length,1);
  assert.equal(styles[0][0],200);
  assert.match(styles[0][1],/^text\/css/);
  assert.match(await page.locator("#thread-name").innerText(),/Alice/);
  assert.match(await page.locator("#messages").innerText(),/<test>/);
  await page.locator("#reply").fill("Тестовый ответ");await page.locator("#reply-send").click();
  await page.locator("#messages .mine").getByText("Тестовый ответ",{exact:true}).waitFor();
  await page.locator("#thread-close").click();
  await page.locator('[data-nav="plugins"]').click();
  const installed=page.locator('.plugin-card').filter({has:page.getByRole("heading",{name:"Status Plugin",exact:true})});
  await installed.getByRole("button",{name:"Настроить",exact:true}).click();
  await page.getByRole("button",{name:/Изменить статус/}).click();
  await page.locator("#panel textarea").waitFor();
  // Closing and reopening the confirmed input step doesn't fire plugin actions.
  await page.locator("#panel-close").click();
  await installed.getByRole("button",{name:"Продолжить настройку"}).click();
  await page.locator("#panel textarea").fill("Готов к заказам • ");
  await page.locator(".template-lab summary").click();
  await page.getByRole("button",{name:"Вставить $username · Покупатель"}).click();
  assert.equal(await page.locator(".template-preview").innerText(),"Готов к заказам • Покупатель Демо");
  assert.equal(await page.locator("#panel textarea").inputValue(),"Готов к заказам • $username");
  await page.locator("#panel form button[type=submit]").click();
  await page.getByText("✅ Статус сохранён.",{exact:true}).waitFor();
  await page.locator("#panel-close").click();await installed.getByRole("button",{name:"Настроить",exact:true}).click();
  await page.locator("#panel .menu-text").filter({hasText:"Готов к заказам • $username"}).waitFor();
  assert.ok(status.length>=10&&status.every(x=>x===200),"unexpected API response sequence "+status);
  assert.deepEqual(errors,[]);assert.deepEqual(denied,[]);
});
