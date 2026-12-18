(() => {
  "use strict";
  function mount({byId, element, request, context, demo}) {
    const box = byId("agent-access");
    const select = byId("agent-account");
    const sheet = byId("agent-code-sheet");
    const body = byId("agent-code-body");
    const status = byId("agent-status");
    const date = new Intl.DateTimeFormat("ru-RU",{dateStyle:"short",timeStyle:"short"});
    let epoch=0, dialogEpoch=0, clearTimer=0, busy=false;
    const actions = {
      "credential.create":"Код выпущен","credential.rotate":"Код заменён","credential.revoke":"Код отозван",
      snapshot:"Сводка",showcase:"Каталог",orders:"Заказы",chats:"Чаты",history:"Переписка",send:"Сообщение",
      image:"Фото",profile:"Профиль",lot:"Лот","lot-create":"Форма лота","lot-create.commit":"Публикация лота",
      refund:"Предпросмотр возврата","refund.commit":"Возврат",raise:"Поднятие лотов",settings:"Настройки",
      confirmation:"Статусы подтверждения","team-orders":"Назначения","quick-replies":"Шаблоны",
      plugins:"Плагины",plugin:"Закрепление",access:"Доступы",denied:"Недоступное действие",
      statistics:"Статистика","review-reply":"Ответ на отзыв",
    };
    const states={started:"начато",done:"готово",unknown:"не подтверждено",denied:"запрещено"};

    function notice(message="") { status.textContent=message; status.hidden=!message; }
    function clearDialog() {
      ++dialogEpoch;
      clearTimeout(clearTimer);
      clearTimer=0;
      body.replaceChildren();
    }
    function close() {
      ++epoch;
      clearDialog();
      if(sheet.open)sheet.close();
      box.open=false;
      select.replaceChildren();
      byId("agent-account-wrap").hidden=true;
      byId("agent-endpoint").textContent="";
      byId("agent-list").replaceChildren();
      byId("agent-activity").replaceChildren();
      byId("agent-create").disabled=true;
      notice();
      busy=false;
    }
    function action(text,fn,primary=false) {
      const b=element("button",primary?"button button-primary":"button button-secondary",text);
      b.type="button";b.onclick=fn;return b;
    }
    function render(data) {
      const cards=byId("agent-list"), audit=byId("agent-activity");
      cards.replaceChildren();audit.replaceChildren();
      if(!data.codes.length)cards.append(element("p","agent-muted","Действующих кодов нет."));
      for(const row of data.codes){
        const card=element("article","agent-card");
        const name=element("div","agent-card-label");
        name.append(element("strong","",row.name),element("small","","Полный доступ · "+date.format(new Date(row.rotated_at||row.created_at))));
        const controls=element("div","agent-actions");
        controls.append(action("Заменить",()=>compose(row)),action("Отозвать",()=>void revoke(row)));
        card.append(name,controls);cards.append(card);
      }
      for(const row of data.activity){
        const li=element("li","");
        li.append(element("strong","",actions[row.action]||"Действие"),
          element("span","",row.name+" · "+(states[row.state]||"")+" · "+date.format(new Date(row.at))));
        audit.append(li);
      }
      byId("agent-activity-wrap").hidden=!data.activity.length;
      byId("agent-create").disabled=data.codes.length>=10;
    }
    async function list(id,revision) {
      const data=await request({operation:"list",subject:id});
      if(revision===epoch && box.open && select.value===id)render(data);
    }
    async function show() {
      const revision=++epoch;
      notice("Загрузка…");
      if(demo){notice("В демо коды не выпускаются.");return;}
      try{
        const data=await request({operation:"accounts"});
        if(revision!==epoch || !box.open)return;
        if(!data.available){notice("Машинный API пока не настроен на сервере.");return;}
        byId("agent-endpoint").textContent=data.endpoint;
        select.replaceChildren(...data.accounts.map(account=>new Option(account.name,account.id)));
        if(data.accounts.some(account=>account.id===context()?.key))select.value=context().key;
        byId("agent-account-wrap").hidden=!select.value;
        if(!select.value){notice("Сначала подключите аккаунт FunPay.");return;}
        notice();await list(select.value,revision);
      }catch{if(revision===epoch)notice("Не удалось открыть список кодов. Закройте раздел и попробуйте ещё раз.");}
    }
    async function refreshList() {
      const revision=++epoch;
      byId("agent-create").disabled=true;
      byId("agent-list").replaceChildren();
      byId("agent-activity").replaceChildren();
      byId("agent-activity-wrap").hidden=true;
      notice("Загрузка…");
      try{await list(select.value,revision);if(revision===epoch)notice();}
      catch{if(revision===epoch)notice("Список недоступен. Откройте раздел заново.");}
    }
    async function revoke(row) {
      const id=select.value, revision=epoch;
      if(busy||!confirm("Отозвать код «"+row.name+"»? Агент сразу потеряет доступ."))return;
      busy=true;
      try{
        await request({operation:"revoke",subject:id,id:row.id,confirm:row.id});
        if(revision===epoch && select.value===id){await list(id,revision);notice("Код отозван.");}
      }catch{if(revision===epoch)notice("Отзыв не подтверждён. Сначала проверьте список кодов.");}
      finally{if(revision===epoch)busy=false;}
    }
    function reveal(code) {
      if(typeof code!=="string"||!/^fpag1_[0-9a-f]{32}\.[A-Za-z0-9_-]{43}$/.test(code))
        throw Error("Получение кода не подтверждено. Проверьте список и замените код.");
      const out=element("output","agent-secret",code);
      out.setAttribute("aria-label","Новый код агента");
      const info=element("p","agent-warning","Код показан один раз и будет скрыт через минуту. Сохраните его в хранилище секретов приложения, не в чате и не в ссылке.");
      const copy=action("Скопировать код",async()=>{
        try{await navigator.clipboard.writeText(out.textContent);copy.textContent="Скопировано";}
        catch{copy.textContent="Выделите код вручную";}
      },true);
      body.replaceChildren(info,out,copy);
      clearTimer=setTimeout(()=>{if(sheet.open){clearDialog();sheet.close();}},60_000);
      copy.focus();
    }
    function compose(row=null) {
      const id=select.value, revision=epoch;
      if (!id||busy||sheet.open)return;
      clearDialog();
      const generation=dialogEpoch;
      byId("agent-code-title").textContent=row?"Заменить код":"Новый код агента";
      const form=element("form","agent-form");
      const accountName=select.selectedOptions[0]?.textContent;
      form.append(element("p","agent-muted","Аккаунт: "+accountName));
      form.append(element("p","agent-warning",row
        ?"Старый код сразу перестанет работать. Новый даст полный доступ к этому аккаунту."
        :"Полный доступ: агент сможет читать переписку и заказы, отправлять сообщения, публиковать лоты, менять их и оформлять возвраты."));
      const label=element("label","","Имя агента");
      const name=document.createElement("input");
      name.autocomplete="off";name.maxLength=64;name.required=true;
      if(!row){label.append(name);form.append(label);}
      const ack=element("label","agent-ack","Подтверждаю полный доступ к этому аккаунту");
      const check=document.createElement("input");check.type="checkbox";check.required=true;
      ack.prepend(check);form.append(ack);
      const failure=element("p","access-error");failure.setAttribute("role","alert");form.append(failure);
      const submit=element("button","button button-primary",row?"Выдать новый код":"Выдать код");
      submit.type="submit";form.append(submit);
      form.onsubmit=async event=>{
        event.preventDefault();
        if(submit.disabled||!check.checked)return;
        submit.disabled=true;
        try{
          const result=await request(row?{operation:"rotate",subject:id,id:row.id,confirm:row.id}
            :{operation:"create",subject:id,name:name.value.trim(),confirm_full_access:true});
          if(sheet.open&&generation===dialogEpoch&&revision===epoch&&select.value===id)reveal(result.code);
          if(revision===epoch&&box.open)void list(id,revision).catch(()=>notice("Обновите список кодов."));
        }catch(e){
          if(generation===dialogEpoch){
            failure.textContent=e.message||"Выпуск не подтверждён. Проверьте список кодов.";
            submit.disabled=false;
          }
        }
      };
      body.replaceChildren(form);sheet.showModal();
    }
    box.addEventListener("toggle",()=>{if(box.open)void show();else close();});
    select.onchange=()=>void refreshList();
    byId("agent-create").onclick=()=>compose();
    byId("agent-code-close").onclick=()=>{clearDialog();sheet.close();};
    sheet.addEventListener("close",clearDialog);
    document.addEventListener("visibilitychange",()=>{
      if(document.hidden&&sheet.open){clearDialog();sheet.close();}
    });
    window.addEventListener("pagehide",close);
    return {close};
  }
  window.FunPayAgentAccess={mount};
})();
