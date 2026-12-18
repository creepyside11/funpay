(() => {
  "use strict";
  // This view only reads bookkeeping. The existing, version-checked team editor
  // is the sole writer and the journal never invokes a FunPay payout operation.
  function mount({byId, element, context, read, edit, date}) {
    const dialog = byId("team-ledger"), list = byId("ledger-rows"), member = byId("ledger-member");
    const more = byId("ledger-more"), status = byId("ledger-status");
    const tabs = [...byId("ledger-tabs").querySelectorAll("[data-state]")];
    let view = null;
    const valid = state => view === state && dialog.open && context()?.key === state.key;
    function paint(s) {
      if (!valid(s)) return;
      member.replaceChildren(new Option("Вся команда",""));
      const ids = new Set(s.members.map(m => String(m.id)));
      if (s.member) ids.add(s.member);
      for (const r of s.rows.values()) if (r.assignee_id != null) ids.add(String(r.assignee_id));
      for (const id of ids) {
        const name = s.names.get(id) || "Участник · " + id;
        member.append(new Option(name, id));
      }
      member.value = s.member;
      for (const t of tabs) {
        const key = t.dataset.state;
        t.setAttribute("aria-pressed", String(key === s.filter));
        const count = s.totals?.[key];
        t.querySelector("strong").textContent = Number.isSafeInteger(count) ? count.toLocaleString("ru-RU") : "—";
      }
      list.setAttribute("aria-busy", String(s.loading));
      list.replaceChildren(...[...s.rows.values()].map(row => {
        const line = element("article","ledger-row");
        const identity = element("div","ledger-order");
        identity.append(element("strong","", "#" + row.order_id), element("small","",row.assignee_name || "Участник"));
        const mark = element("div","ledger-mark");
        mark.append(element("span","ledger-badge " + (row.paid ? "paid":"unpaid"),row.paid ? "Выплата отмечена" : "Без отметки выплаты"),
          element("time","", date(row.paid_at || row.updated_at)));
        const action = element("button","ledger-edit","Изменить");
        action.type="button"; action.setAttribute("aria-label","Изменить отметку заказа #" + row.order_id);
        action.onclick = () => { if(valid(s)) edit(row,s.members,s.self); };
        line.append(identity,mark,action); return line;
      }));
      let msg = s.error || "";
      if (!msg && s.loading) msg = s.rows.size ? "Загружаем следующую страницу…" : "Загружаем ведомость…";
      if (!msg && !s.rows.size) msg = s.filter === "all" && !s.member
        ? "Назначьте исполнителя в заказе, и заказ появится здесь." : "Заказов с такими отметками нет.";
      status.hidden = !msg; status.textContent = msg;
      status.classList.toggle("error", !!s.error);
      more.hidden = !s.error && !s.next;
      more.disabled = s.loading;
      more.textContent = s.error ? "Повторить" : "Показать ещё";
    }
    async function load(s, append = false) {
      if (!valid(s) || (append && (s.loading || !s.next))) return;
      const seq = ++s.seq, cursor = append ? s.next : null;
      if (!append) {s.rows.clear();s.next = null; s.totals = null;}
      s.loading = true; s.error = ""; s.retryMore = append; paint(s);
      try {
        const result = await read({operation:"ledger",state:s.filter,member:s.member || null,cursor});
        if (!valid(s) || seq !== s.seq) return;
        if (!Array.isArray(result.records) || !Array.isArray(result.members) || !result.totals)
          throw Error("Сервер не подтвердил данные ведомости.");
        if (result.next && cursor?.id === result.next.id && cursor?.at === result.next.at)
          throw Error("Получена повторная страница. Закройте и откройте ведомость заново.");
        s.members = result.members; s.self = String(result.self_id);
        for (const m of s.members) s.names.set(String(m.id),m.name);
        for (const row of result.records) {
          if (!s.names.has(String(row.assignee_id))) s.names.set(String(row.assignee_id),row.assignee_name);
          s.rows.set(row.order_id,row);
        }
        s.totals=result.totals; s.next=result.next || null;
      } catch(e) {
        if (valid(s) && seq===s.seq) s.error=e.message || "Не удалось загрузить ведомость.";
      } finally {
        if (valid(s) && seq===s.seq) {s.loading=false; paint(s);}
      }
    }
    function clear() {
      if (dialog.open) return;
      view=null; list.replaceChildren(); member.replaceChildren(new Option("Вся команда",""));
      status.textContent=""; status.hidden=true; more.hidden=true;
      for(const tab of tabs) tab.querySelector("strong").textContent="—";
      byId("ledger-account").textContent="КОМАНДА";
    }
    dialog.addEventListener("close",clear);
    byId("ledger-close").onclick = () => dialog.close();
    for (const t of tabs) t.onclick=()=>{
      if (!view || t.dataset.state===view.filter) return;
      view.filter=t.dataset.state; void load(view);
    };
    member.onchange = () => {if(view) {view.member=member.value; void load(view);}};
    more.onclick = () => {if(view) void load(view, view.error ? view.retryMore : true);};
    return {
      open() {
        const account=context();
        if (!account || dialog.open) return;
        view={key:account.key,member:"",filter:"all",members:[],self:null,names:new Map(),rows:new Map(),
          totals:null,next:null,loading:false,error:"",seq:0};
        byId("ledger-account").textContent=account.name || "КОМАНДА";
        dialog.showModal(); void load(view);
      },
      close() {if(dialog.open) dialog.close(); clear();},
      refresh() {if(view && valid(view)) void load(view);}
    };
  }
  window.FunPayTeamLedger={mount};
})();
