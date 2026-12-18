(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  const textNum = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:12});
  const countNum = new Intl.NumberFormat("ru-RU", {maximumFractionDigits:0});
  const codec = new Intl.DateTimeFormat("ru-RU",{hour:"2-digit",minute:"2-digit",timeZone:"Europe/Moscow"});
  const signs = {RUB:"₽",EUR:"€",USD:"$",UAH:"₴"};
  const GAME_PAGE = 30;
  const e = (tag, cls, label) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (label != null) node.textContent = label;
    return node;
  };
  const elementButton = (label, cls, handler) => {
    const b = e("button", cls, label);
    b.type = "button";
    b.addEventListener("click",handler);
    return b;
  };
  const button = (label, handler, primary=false) =>
    elementButton(label,"button "+(primary ? "button-primary" : "button-secondary"),handler);
  const symbol = id => {
    const svg = document.createElementNS("http://www.w3.org/2000/svg","svg");
    const use = document.createElementNS(svg.namespaceURI,"use");
    svg.setAttribute("class","icon"); svg.setAttribute("aria-hidden","true");
    use.setAttribute("href","#i-"+id); svg.append(use);
    return svg;
  };
  function plain(href, label, cls="button button-secondary") {
    const link = e("a",cls,label);
    if (/^https:\/\/funpay\.com\/(?:lots|chips)\/(?:\d+\/|offer\?id=[\d-]+)$/.test(href || "")) {
      link.href = href;link.target = "_blank";link.rel = "noopener noreferrer";
    }
    return link;
  }
  const price = (amount,currency) => amount != null && amount !== "" && Number.isFinite(Number(amount))
    ? textNum.format(Number(amount)) + " " + (signs[currency] || currency || "") : "Цена не указана";
  const keyOf = value => String(value || "").trim().toLocaleLowerCase("ru").replace(/ё/g,"е");

  function demoQuery(request) {
    const games = [{id:"1",name:"Демо RPG",sections:[{id:"lot-1",name:"Предметы"},{id:"chip-1",name:"Валюта"}]},
      {id:"2",name:"Демо арена",sections:[{id:"lot-2",name:"Услуги"}]}];
    if (request.operation === "games") return request.game
      ? {game:games.find(g=>g.id===request.game)}
      : {games:games.map(g=>({id:g.id,name:g.name,count:g.sections.length}))};
    const currency = request.section==="chip-1";
    const rows = [
      {id:"81001",title:currency ? "Золотые монеты" : "Набор начинающего",price:currency ? "0.025" : "125",currency:"RUB",
        seller:"Лесной торговец",amount:140,online:true,auto:!currency,reviews:12,type:"starter"},
      {id:"81002",title:currency ? "Серебряные монеты" : "Лунный амулет",price:currency ? "0.041" : "440",currency:"RUB",
        seller:"Дежурный торговец",amount:6,online:false,auto:false,reviews:5,type:"rare"},
    ];
    if (request.operation === "detail") return {listing:{...rows.find(r=>r.id===request.id),
      description:"Это пример просмотра объявления, не реальное предложение FunPay.",
      attributes:[{name:"Способ получения",value:"По договорённости"}],images:[]}};
    const active = rows.filter(r=>(!request.online||r.online) && (!request.auto||r.auto)
      && (!request.filters?.["f-type"]||r.type===request.filters["f-type"])
      && (!request.q||keyOf(r.title).includes(keyOf(request.q)))
      && (!request.min||+r.price>=+request.min) && (!request.max||+r.price<=+request.max));
    if (request.sort==="price_down") active.reverse();
    return {title:games.flatMap(g=>g.sections).find(s=>s.id===request.section)?.name,
      fields:currency ? [] : [{key:"f-type",name:"Тип лота",conditions:[],options:[
        {value:"starter",name:"Начальный"},{value:"rare",name:"Редкий"}]}],
      flags:currency ? ["online"] : ["online","auto","desc"],currencies:["RUB"],
      listings:active,total:active.length,revision:"demo",next:null};
  }

  function create({demo,getAuth}) {
    const main=$("market-main"), trail=$("market-trail"), status=$("market-status");
    const dialog=$("market-detail"), detail=$("market-detail-content");
    const state={games:null,game:null,section:null,document:null,filters:{},applied:{},facetsOpen:false,filterOpen:false,
      gameSearch:"",gamesShown:GAME_PAGE,busy:false,error:null,mode:"games"};
    let active=false, controller=null, detailController=null, generation=0, detailTrigger=null;
    let nodes={};
    function say(message) {status.textContent=message;}

    async function request(payload, signal) {
      if (demo) return demoQuery(payload);
      const auth=getAuth();
      if (!auth) throw Error("Откройте каталог через Mini App в Telegram.");
      const response=await fetch("/miniapp/api/showcase",{
        method:"POST",cache:"no-store",credentials:"omit",signal,
        headers:{"Content-Type":"application/json","Authorization":"tma "+auth},
        body:JSON.stringify(payload),
      });
      if (response.status===401) throw Error("Сессия истекла. Переоткройте кабинет в Telegram.");
      const data=await response.json().catch(()=>({}));
      if (!response.ok) {
        const error=Error(data.error || "Каталог временно недоступен.");
        error.changed=data.changed;
        throw error;
      }
      return data;
    }

    async function fetchMain(payload, success, {append=false}={}) {
      controller?.abort();
      const own=new AbortController();
      controller=own;
      const ticket=++generation;
      state.busy=true; state.error=null;
      say(demo ? "Загрузка примера…" : "Загружаем данные FunPay…");
      main.setAttribute("aria-busy","true");
      try {
        const result=await request(payload,own.signal);
        if (ticket===generation && active) {
          state.busy=false; say(""); success(result);
        }
      } catch (error) {
        if (ticket!==generation || error.name==="AbortError" || !active) return;
        state.busy=false;
        const msg=error instanceof TypeError ? "Соединение прервалось. Проверьте сеть и повторите." : error.message;
        state.error={message:msg,retry:()=>error.changed ? loadOffers() : fetchMain(payload,success,{append})};
        say(msg);
        if (state.mode==="offers" && nodes.results?.isConnected) paintResults({keep:append});
        else renderStage();
      } finally {
        if (ticket===generation) main.removeAttribute("aria-busy");
      }
    }

    function updateTrail() {
      trail.replaceChildren(); trail.hidden=state.mode==="games";
      if (trail.hidden) return;
      const all=button("Все игры",()=>openGames(true));
      all.prepend(symbol("arrow"));
      trail.append(all);
      if (state.game) {
        if (state.mode==="offers") trail.append(button(state.game.name,()=>showGame(state.game,true)));
        else trail.append(e("span","market-current",state.game.name));
      }
    }

    function failure(error) {
      const block=e("div","market-empty");
      block.append(e("strong",null,"Не получилось загрузить"),e("p",null,error.message),button("Повторить",error.retry));
      return block;
    }
    function empty(title,message,action) {
      const block=e("div","market-empty");
      block.append(e("strong",null,title),e("p",null,message));
      if (action) block.append(action);
      return block;
    }
    function focusStage() {main.querySelector("h2")?.focus({preventScroll:true});}
    function heading(text,subtext) {
      const node=e("div","market-heading");
      const title=e("h2",null,text); title.tabIndex=-1;
      node.append(title,e("p",null,subtext));return node;
    }
    function gameList() {
      const block=e("section","market-panel");
      block.append(heading("Игры и сервисы",demo ? "Демонстрационные записи, не реальные предложения." :
        "Выберите игру, чтобы увидеть её категории и предложения."));
      const label=e("label","search market-search"); label.append(symbol("search"));
      const input=e("input"); input.type="search"; input.maxLength=120; input.placeholder="Название игры или сервиса";
      input.setAttribute("aria-label","Поиск игры или сервиса"); input.value=state.gameSearch;
      label.append(input); block.append(label);
      const shown=e("p","market-meta");
      const grid=e("div","market-grid");
      const more=button("Показать ещё игры",()=>{state.gamesShown+=GAME_PAGE;paint(true);});
      block.append(shown,grid,more);
      function paint(keep=false) {
        const search=keyOf(state.gameSearch);
        const filtered=state.games.filter(game=>keyOf(game.name).includes(search));
        const existing=keep ? grid.querySelectorAll(".market-pick").length : 0;
        if (!keep) grid.replaceChildren();
        shown.textContent=search ? "Найдено: "+countNum.format(filtered.length) : "В каталоге: "+countNum.format(filtered.length);
        for (const game of filtered.slice(existing,state.gamesShown)) {
          grid.append(pick(game.name,game.count+" кат.",()=>loadGame(game)));
        }
        more.hidden=filtered.length<=state.gamesShown;
        if (!filtered.length) grid.append(empty("Игра не найдена","Проверьте название или попробуйте короткий запрос."));
      }
      input.addEventListener("input",()=>{state.gameSearch=input.value;state.gamesShown=GAME_PAGE;paint();});
      paint();return block;
    }
    function pick(name,meta,select) {
      const card=elementButton("","market-pick",select);
      const words=e("span","market-pick-text");
      words.append(e("strong",null,name),e("small",null,meta));
      card.append(words,symbol("arrow"));return card;
    }
    function renderStage() {
      updateTrail();
      main.replaceChildren();
      if (state.error) {main.append(failure(state.error));return;}
      if (state.mode==="games" && state.games) {main.append(gameList());return;}
      if (state.mode==="sections" && state.game?.sections) {
        const block=e("section","market-panel");
        block.append(heading(state.game.name,"Выберите категорию FunPay."));
        const grid=e("div","market-grid");
        for (const item of state.game.sections) grid.append(pick(item.name,item.id.startsWith("chip-") ? "Игровая валюта" : "Объявления",()=>openSection(item)));
        block.append(grid);main.append(block);return;
      }
      if (state.mode==="offers") {renderOffers();return;}
      main.append(empty("Загрузка каталога","Получаем список с FunPay."));
    }
    function openGames(focus=false, reload=false) {
      controller?.abort(); generation++; say("");
      main.removeAttribute("aria-busy");
      Object.assign(state,{mode:"games",game:null,section:null,document:null,error:null,busy:false});
      if (reload) state.games=null;
      renderStage();
      if (state.games) {if(focus) focusStage(); return;}
      void fetchMain({operation:"games"},data=>{state.games=data.games;renderStage();if(focus) focusStage();});
    }
    function loadGame(game) {
      Object.assign(state,{mode:"sections",game,section:null,document:null,error:null});
      renderStage();
      void fetchMain({operation:"games",game:game.id},data=>showGame(data.game,true));
    }
    function showGame(game,focus=false) {
      controller?.abort(); generation++; main.removeAttribute("aria-busy"); say("");
      if (!game.sections) {loadGame(game);return;}
      Object.assign(state,{mode:"sections",game,section:null,document:null,error:null,busy:false});
      renderStage();if(focus)focusStage();
    }
    function openSection(section) {
      Object.assign(state,{mode:"offers",section,document:null,filters:{},applied:{},error:null,
        facetsOpen:false,filterOpen:innerWidth>730});
      renderStage();focusStage();loadOffers();
    }

    function selectBox(name,options,value="") {
      const label=e("label","market-field",name);
      const field=e("select");
      field.setAttribute("aria-label",name);
      for (const o of options) field.add(new Option(o.name,o.value,false,o.value===value));
      label.append(field); return [label,field];
    }
    function inputBox(name,type,value="",placeholder="") {
      const label=e("label","market-field",name);
      const field=e("input");field.type=type;field.value=value;field.placeholder=placeholder;
      field.setAttribute("aria-label",name);
      label.append(field);return [label,field];
    }
    function renderOffers() {
      const section=e("section","market-panel market-offers");
      const header=heading(state.section.name,state.game?.name || "Каталог FunPay");
      section.append(header);
      const form=e("form","market-form");
      form.setAttribute("aria-label","Фильтры предложений");
      const filterPanel=e("details","market-filter-panel");
      const filterTitle=e("summary","market-filter-title");
      filterTitle.append(symbol("sliders"),e("span",null,"Цена и фильтры"));
      filterPanel.open=state.filterOpen;filterPanel.append(filterTitle,form);
      filterPanel.addEventListener("toggle",()=>{if(filterPanel.isConnected)state.filterOpen=filterPanel.open;});
      const results=e("div","market-results");
      section.append(filterPanel,results);main.append(section);
      nodes={form,results,filterPanel,filterTitle};
      drawControls();paintResults();
    }
    function drawControls() {
      const {form}=nodes,d=state.document;
      if (!d) {nodes.filterPanel.hidden=true;return;}
      nodes.filterPanel.hidden=false;form.replaceChildren();
      const fields=e("div","market-fields");
      const values=state.filters;
      const priceControls={};
      if (d.flags.includes("desc")) {
        const [label,input]=inputBox("Поиск по описанию","search",values.q,"Например, название предмета");
        input.maxLength=120; input.addEventListener("input",()=>values.q=input.value);
        label.classList.add("market-span");fields.append(label);
      }
      for (const [k,name] of [["min","Цена от"],["max","Цена до"]]) {
        const [label,input]=inputBox(name,"text",values[k],d.currencies.length===1 ? "0 "+signs[d.currencies[0]] : "0");
        input.maxLength=25;input.inputMode="decimal";input.addEventListener("input",()=>{
          for(const node of Object.values(priceControls)) node.setCustomValidity("");
          values[k]=input.value.trim();
        });fields.append(label);priceControls[k]=input;
      }
      if (d.currencies.length>1) {
        const options=[{value:"",name:"Все валюты"},...d.currencies.map(c=>({value:c,name:signs[c]+" "+c}))];
        const [label,input]=selectBox("Валюта",options,values.currency);
        input.onchange=()=>values.currency=input.value; fields.append(label);
      }
      const [sortLabel,sort]=selectBox("Порядок",[
        {value:"native",name:"Как на FunPay"},{value:"price_up",name:"Сначала дешевле"},
        {value:"price_down",name:"Сначала дороже"},{value:"stock",name:"Больше в наличии"},
      ],values.sort||"native");
      if(d.currencies.length<2)sortLabel.classList.add("market-span");
      sort.onchange=()=>values.sort=sort.value;fields.append(sortLabel);
      const switches=e("div","market-switches"), facetArea=e("div","market-fields");
      const native=e("details","market-native"), nativeTitle=e("summary",null,"Фильтры категории");
      native.open=state.facetsOpen; native.append(nativeTitle,facetArea);
      native.addEventListener("toggle",()=>{if(native.isConnected)state.facetsOpen=native.open;});
      const facetValues=values.filters ||= {};
      const controls=new Map(), diversions=new Map(), rangeInputs=new Map();
      const activeValue=v=>typeof v==="object" ? Boolean(v?.min||v?.max) : Boolean(v);
      function syncBadge() {
        const n=Object.values(facetValues).filter(activeValue).length;
        nativeTitle.textContent="Фильтры категории"+(n ? " · "+n : "");
      }
      for (const f of d.fields) {
        if(f.kind==="range"){
          const field=e("fieldset","market-range"), legend=e("legend",null,f.name);
          field.append(legend);
          const inputs={};
          for(const [k,name] of [["min","От"],["max","До"]]){
            const [label,input]=inputBox(name,"text",facetValues[f.key]?.[k],"—");
            input.setAttribute("aria-label",f.name+": "+name.toLocaleLowerCase("ru"));
            input.inputMode="decimal";input.maxLength=25;
            input.addEventListener("input",()=>{
              for (const node of Object.values(inputs)) node.setCustomValidity("");
              (facetValues[f.key] ||= {})[k]=input.value.trim();syncBadge();
            });
            inputs[k]=input;field.append(label);
          }
          facetArea.append(field);
          controls.set(f.key,[field,Object.values(inputs),f]);
          rangeInputs.set(f.key,inputs);
          continue;
        }
        const [label,select]=selectBox(f.name,[{value:"",name:"Все варианты"},
          ...f.options.filter(o=>!o.section)],facetValues[f.key]);
        if (f.options.some(o=>!o.section)) facetArea.append(label);
        controls.set(f.key,[label,[select],f]);
        const destinations=f.options.filter(o=>o.section);
        if (destinations.length) diversions.set(f.key,[f,destinations]);
        select.onchange=()=>{facetValues[f.key]=select.value; syncFacets();};
      }
      function syncFacets() {
        for (let i=0;i<controls.size;i++) for (const [key,[label,inputs,f]] of controls) {
          label.hidden=!f.conditions.every(c=>c.values.includes(facetValues[c.key]||""));
          for (const input of inputs) input.disabled=label.hidden;
          if (label.hidden) {
            delete facetValues[key];
            for(const input of inputs){input.value="";input.setCustomValidity("");}
          }
        }
        syncBadge();
      }
      syncFacets();
      for (const [key,label] of [["online","Продавцы онлайн"],["auto","Автовыдача"]]) if (d.flags.includes(key)) {
        const node=e("label","market-switch");
        const input=e("input");input.type="checkbox";input.checked=!!values[key];
        input.onchange=()=>values[key]=input.checked;node.append(input,e("span",null,label));switches.append(node);
      }
      const footer=e("div","market-filter-actions");
      const submit=e("button","button button-primary","Показать предложения");submit.type="submit";
      footer.append(submit,button("Сбросить",()=>{
        state.filters={};state.applied={};drawControls();loadOffers();
      }));
      const appliedCount=Object.entries(state.applied)
        .filter(([k,v])=>k==="filters" ? Object.keys(v).length : v&&v!=="native")
        .reduce((n,[k,v])=>n+(k==="filters" ? Object.keys(v).length : 1),0);
      nodes.filterTitle.querySelector("span").textContent="Цена и фильтры"+(appliedCount ? " · "+appliedCount : "");
      form.append(fields,switches);
      if(facetArea.childElementCount || diversions.size)form.append(native);
      form.append(footer);
      for (const [f,options] of diversions.values()) {
        const item=e("div","market-diversion");
        item.append(e("p",null,f.name+" · перейти в раздел"));
        for (const o of options) item.append(button(o.name,()=>openSection({id:o.section,name:o.name})));
        native.append(item);
      }
      form.onsubmit=event=>{
        event.preventDefault();
        function validateRange(raw,inputs){
          for(const k of ["min","max"]){
            const v=raw[k];
            if(v&&!/^\d{1,12}([,.]\d{1,12})?$/.test(v)){
              inputs[k].setCustomValidity("Введите число, например 250,50.");inputs[k].reportValidity();return false;
            }
          }
          if(raw.min&&raw.max&&Number(raw.min.replace(",","."))>Number(raw.max.replace(",","."))){
            inputs.max.setCustomValidity("Максимум не может быть меньше минимума.");inputs.max.reportValidity();return false;
          }
          return true;
        }
        if(!validateRange(values,priceControls))return;
        const {filters={}, ...rest}=values;
        const formatted={};
        for(const [k,v] of Object.entries(filters).filter(([,v])=>activeValue(v))){
          if(typeof v==="object"){
            native.open=true;
            if(!validateRange(v,rangeInputs.get(k)))return;
            formatted[k]={min:v.min?.replace(",",".")||"",max:v.max?.replace(",",".")||""};
          }else formatted[k]=v;
        }
        state.applied={...rest,min:rest.min?.replace(",",".")||"",max:rest.max?.replace(",",".")||"",
          filters:formatted};
        if(innerWidth<=730){state.filterOpen=false;nodes.filterPanel.open=false;nodes.filterTitle.focus({preventScroll:true});}
        loadOffers();
      };
    }
    function loadOffers(offset=0) {
      const section=state.section;
      const previous=state.document;
      if(!offset&&nodes.results?.isConnected){
        nodes.results.replaceChildren(empty("Проверяем предложения","Применяем фильтры к текущей витрине FunPay."));
      }
      const trigger=nodes.results?.querySelector("[data-more-market]");
      if(trigger) trigger.disabled=true;
      void fetchMain({operation:"list",section:section.id,...state.applied,offset,
                      revision:offset ? previous?.revision : undefined},
        result=>{
          const sameControls=previous && JSON.stringify([previous.fields,previous.flags,previous.currencies])===
            JSON.stringify([result.fields,result.flags,result.currencies]);
          state.document=offset && previous ? {...result,listings:[...previous.listings,...result.listings]} : result;
          if (!nodes.results?.isConnected) renderStage();
          else {
            if (!sameControls) drawControls();
            else {
              const {filters={}, ...applied}=state.applied;
              const n=Object.values(applied).filter(v=>v&&v!=="native").length+Object.keys(filters).length;
              nodes.filterTitle.querySelector("span").textContent="Цена и фильтры"+(n ? " · "+n : "");
            }
            paintResults();
          }
          if(offset && trigger && !trigger.isConnected) nodes.results.querySelectorAll(".market-offer")[offset]?.focus({preventScroll:true});
        },{append:offset>0});
    }
    function offerCard(row) {
      const node=elementButton("","market-offer",()=>openDetail(row,node));
      const content=e("span","market-offer-main");
      content.append(e("strong",null,row.title));
      const facts=[row.seller,row.amount!=null ? countNum.format(row.amount)+" в наличии" : "",row.server!==row.title ? row.server : ""].filter(Boolean);
      if(facts.length) content.append(e("small",null,facts.join(" · ")));
      const badges=e("span","market-badges");
      if(row.online)badges.append(e("span","market-online","Онлайн"));
      if(row.auto)badges.append(e("span","market-auto","Автовыдача"));
      if(badges.childElementCount)content.append(badges);
      const end=e("span","market-offer-end");
      const charge=e("span","market-charge");
      charge.append(e("strong",null,price(row.price,row.currency)));
      if(state.section.id.startsWith("chip-")&&row.price!=null) charge.append(e("small",null,"за единицу"));
      end.append(charge,symbol("arrow"));
      node.append(content,end);return node;
    }
    function paintResults({keep=false}={}) {
      const {results}=nodes,d=state.document;
      if(!keep) results.replaceChildren();
      else results.querySelectorAll(".market-empty,[data-more-market]").forEach(node=>node.remove());
      if(state.error){results.append(failure(state.error));return;}
      if(!d){results.append(empty("Загружаем витрину","Цены и фильтры появятся после ответа FunPay."));return;}
      const summary=e("div","market-summary");
      const stamp=new Date(d.at || 0);
      summary.append(e("strong",null,"Найдено: "+countNum.format(d.total)));
      if(d.at&&Number.isFinite(stamp.getTime())) summary.append(e("span",null,"Данные на "+codec.format(stamp)+" МСК"));
      if(d.url) summary.append(plain(d.url,"На FunPay","market-out"));
      results.append(summary);
      if(!d.listings.length){
        results.append(empty("Нет предложений","Измените диапазон цены, параметры или выберите другую категорию."));
      }else{
        const listing=e("div","market-list");
        for(const row of d.listings) listing.append(offerCard(row));
        results.append(listing);
      }
      if(d.next!=null){
        const more=button("Загрузить ещё",()=>loadOffers(d.next));
        more.dataset.moreMarket="";results.append(more);
      }
      say(demo ? "Демонстрационный каталог." : "Предложений: "+countNum.format(d.total)+".");
    }
    async function openDetail(row,trigger) {
      detailController?.abort();
      const own=new AbortController();detailController=own;detailTrigger=trigger;
      $("market-detail-title").textContent=row.title;
      detail.replaceChildren(empty("Загрузка объявления","Получаем описание с FunPay."));
      if(!dialog.open)dialog.showModal();
      $("market-close").focus({preventScroll:true});
      try{
        const {listing}=await request({operation:"detail",section:state.section.id,id:row.id},own.signal);
        if(detailController!==own || !dialog.open)return;
        $("market-detail-title").textContent=listing.title;
        const panel=e("div","market-detail-body");
        const headline=e("div","market-detail-price");
        const unit=state.section.id.startsWith("chip-")&&listing.price!=null ? " за единицу" : "";
        headline.append(e("strong",null,price(listing.price,listing.currency)+unit));
        if(listing.seller)headline.append(e("span",null,"Продавец: "+listing.seller+(listing.reviews!=null ? " · "+countNum.format(listing.reviews)+" отзывов" : "")));
        panel.append(headline);
        if(listing.attributes?.length){
          const attrs=e("dl","market-attributes");
          for(const attribute of listing.attributes){
            const pair=e("div");pair.append(e("dt",null,attribute.name),e("dd",null,attribute.value));attrs.append(pair);
          }
          panel.append(attrs);
        }
        panel.append(e("h3",null,"Описание"),
          e("p","market-description",listing.description||"Продавец не добавил подробное описание."));
        if(listing.images?.length){
          const pictures=e("div","market-pictures");
          for(const [i,url] of listing.images.entries()) if(/^https:\/\/sfunpay\.com\/s\/[\w/.-]+$/.test(url)){
            const image=e("img");image.src=url;image.loading="lazy";image.decoding="async";image.alt="Фото объявления "+(i+1);
            image.addEventListener("error",()=>image.remove());pictures.append(image);
          }
          panel.append(pictures);
        }
        if(listing.url) panel.append(plain(listing.url,"Открыть на FunPay", "button button-primary"),
          e("p","market-meta","Покупка оформляется только на FunPay."));
        detail.replaceChildren(panel);
      }catch(error){
        if(detailController!==own||own.signal.aborted||!dialog.open)return;
        detail.replaceChildren(failure({message:error.message,retry:()=>openDetail(row,trigger)}));
      }
    }
    $("market-close").onclick=()=>dialog.close();
    dialog.addEventListener("close",()=>{detailController?.abort();if(detailTrigger?.isConnected&&active)detailTrigger.focus({preventScroll:true});});
    return {
      show(){active=true;if(!main.childElementCount || state.busy){
        if(state.mode==="offers") loadOffers();
        else if(state.mode==="sections"&&state.game) loadGame(state.game);
        else openGames();
      }},
      hide(){active=false;controller?.abort();generation++;main.removeAttribute("aria-busy");if(dialog.open)dialog.close();},
      refresh(){if(state.mode==="offers")loadOffers();else if(state.game)loadGame(state.game);else openGames(false,true);},
      back(){
        if(state.mode==="offers"){showGame(state.game,true);return true;}
        if(state.mode==="sections"){openGames(true);return true;}
        return false;
      },
    };
  }
  window.FunpayCatalog={create};
})();
