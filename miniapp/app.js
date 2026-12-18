(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const telegram = window.Telegram?.WebApp;
  const params = new URLSearchParams(location.search);
  const guest = params.has("guest");
  const guestId = params.get("guest");
  const demo = !guest && (document.documentElement.dataset.mode === "demo" || params.get("demo") === "1");
  const pageTitles = { overview: "Обзор", orders: "Заказы", lots: "Лоты", chats: "Чаты", plugins: "Плагины", bot: "Бот", access: "Доступ к аккаунту" };
  const labels = {
    paid: "Оплачен", closed: "Закрыт", refunded: "Возврат",
    partially_refunded: "Частичный возврат", unpaid: "Не оплачен",
  };
  const statuses = {
    connected: "FunPay подключён",
    demo: "Демонстрационные данные",
    unlinked: "FunPay не подключён",
    disconnected: "Соединение с FunPay неактивно",
    loading: "Загрузка",
    unavailable: "Подключение недоступно",
  };
  const automate = [
    ["auto_delivery_enabled", "Автовыдача", "box"],
    ["autoreply_enabled", "Автоответчик", "zap"],
    ["auto_raise_enabled", "Автоподнятие лотов", "trend"],
    ["keep_online_enabled", "Поддержание онлайна", "clock"],
    ["autoreply_new_chats_only", "Отвечать только в новых чатах", "chat"],
    ["review_reply_enabled", "Ответы на отзывы", "chat"],
    ["multi_delivery_enabled", "Мультивыдача", "box"],
    ["delivery_auto_restore", "Возвращать лот при пополнении", "refresh"],
    ["delivery_auto_disable", "Скрывать пустой лот", "box"],
  ];
  const notifications = [
    ["notify_new_orders", "Новые заказы", "bag"],
    ["notify_order_status", "Статус заказа", "bag"],
    ["notify_reviews", "Отзывы", "chat"],
    ["notify_lots_raise", "Поднятие лотов", "trend"],
    ["notify_system", "Запуск и ошибки", "zap"],
    ["notify_messages", "Новые сообщения", "bell"],
    ["notify_delivery", "Результат автовыдачи", "box"],
  ];
  const currencySigns = { RUB: "₽", USD: "$", EUR: "€" };
  const moscow = "Europe/Moscow";
  const dayKey = new Intl.DateTimeFormat("sv-SE", { timeZone: moscow, year: "numeric", month: "2-digit", day: "2-digit" });
  const dateShort = new Intl.DateTimeFormat("ru-RU", { timeZone: moscow, day: "numeric", month: "short" });
  const formatDate = new Intl.DateTimeFormat("ru-RU", { timeZone: moscow, day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
  const formatNumber = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });

  let data = { state: "loading", account: null, orders: [], lots: [], settings: {} };
  let settingsVersion = 0;
  let orderFilter = "all";
  let lotFilter = "all";
  let visiblePage = "";
  let fetching = false;
  let paging = null;
  let statsPeriod = 7;

  function element(tag, classes, content) {
    const node = document.createElement(tag);
    if (classes) node.className = classes;
    if (content !== undefined && content !== null) node.textContent = content;
    return node;
  }

  function icon(name) {
    const ns = "http://www.w3.org/2000/svg";
    const node = document.createElementNS(ns, "svg");
    node.setAttribute("class", "icon");
    node.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(ns, "use");
    use.setAttribute("href", "#i-" + name);
    node.append(use);
    return node;
  }

  function tile(name, color) {
    const node = element("span", "tile-icon " + color);
    node.append(icon(name));
    return node;
  }

  function avatar(name, url, css = "") {
    const node = element("span", "avatar person-avatar " + css,
      (Array.from(String(name || "").trim())[0] || "?").toUpperCase());
    node.setAttribute("aria-hidden", "true");
    if (typeof url === "string" && (/^https:\/\//i.test(url) || (demo && url === "/miniapp/brand.svg"))) {
      const photo = element("img");
      photo.alt = "";
      photo.loading = "lazy";
      photo.decoding = "async";
      photo.referrerPolicy = "no-referrer";
      photo.onerror = () => photo.remove();
      photo.src = url;
      node.append(photo);
    }
    return node;
  }

  function money(price, currency) {
    if (price == null || !Number.isFinite(Number(price))) return "—";
    const sign = currencySigns[currency] || "";
    return formatNumber.format(price) + (sign ? " " + sign : "");
  }

  function dateLabel(raw, formatter = dateShort) {
    const date = new Date(raw);
    return raw && Number.isFinite(date.getTime()) ? formatter.format(date) : "—";
  }

  function orderStatus(order) {
    const key = Object.hasOwn(labels, order.status) ? order.status : "";
    return element("span", "status " + key, labels[key] || "Неизвестен");
  }

  function publicLink(kind, id, type) {
    if (demo) return "";
    const key = String(id ?? "");
    if (kind === "orders" && /^[a-z0-9]+$/i.test(key)) return "https://funpay.com/orders/" + key + "/";
    if (!/^\d+$/.test(key)) return "";
    if (kind === "profile") return "https://funpay.com/users/" + key + "/";
    return "https://funpay.com/" + (type === "currency" ? "chips" : "lots") + "/offer?id=" + key;
  }

  function showDetail(item, kind) {
    const isOrder = kind === "orders";
    const detail = byId("detail-content");
    const heading = element("h2", "", item.title || (isOrder ? "Заказ #" + item.id : "Лот #" + item.id));
    heading.id = "detail-title";
    const pairs = isOrder ? [
      ["Номер", "#" + item.id], ["Статус", labels[item.status] || "Неизвестен"],
      ["Покупатель", item.buyer || "—"], ["Раздел", item.category || "—"],
      ["Сумма сделки", money(item.price, item.currency)], ["Дата", dateLabel(item.date, formatDate)],
    ] : [
      ["Лот", "#" + item.id], ["Категория", item.category || "—"],
      ["Раздел", item.section || "—"], ["Цена", money(item.price, item.currency)],
      ["Наличие", item.amount == null ? "—" : item.amount + " шт."],
      ["Автовыдача FunPay", item.auto ? "Включена" : "Выключена"],
    ];
    const description = element("dl");
    for (const [label, value] of pairs) {
      const row = element("div");
      row.append(element("dt", "", label), element("dd", "", value));
      description.append(row);
    }
    detail.replaceChildren(isOrder && item.buyer
      ? avatar(item.buyer, item.buyer_avatar)
      : tile(isOrder ? "bag" : "box", isOrder ? "violet" : "blue"), heading, description);
    const url = publicLink(kind, item.id, item.kind);
    if (url) {
      const link = element("a", "button button-primary", "Открыть на FunPay");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.append(icon("up"));
      detail.append(link);
    }
    if (isOrder && !guest && data.account && confirmable(item)) {
      detail.append(button("Подготовить обращение", () => prepareConfirmation(item), "button button-secondary confirmation-open"));
    }
    if (!demo && data.account && (isOrder
      ? (!guest || can("refunds")) : (item.kind === "common" && can("edit_lots")))) {
      detail.append(button(isOrder ? "Управление заказом" : "Изменить лот", () => {
        if (!isOrder) return editLot(item);
        byId("detail").close();
        openPanel("Заказ #" + item.id,{ tool:"order", id:item.id });
      }));
    }
    if (!byId("detail").open) byId("detail").showModal();
  }

  async function editLot(lot) {
    byId("detail").close();
    byId("panel-title").textContent = "Лот #" + lot.id;
    const content = byId("panel-content");
    content.replaceChildren(element("p","loading","Загрузка лота…"));
    errorAt("panel-error");
    panel.showModal();
    const version = ++panelVersion;
    try {
      const { values, currency } = await api("lot", { lot:lot.id });
      if (!panel.open || version !== panelVersion) return;
      const form = element("form","menu-input");
      const labels = {
        price:"Цена продавца · " + currency, active:"Лот активен", amount:"Остаток",
        title_ru:"Название (RU)", description_ru:"Описание (RU)", title_en:"Название (EN)",
        description_en:"Описание (EN)"
      };
      for (const key of ["title_ru", "description_ru", "title_en", "description_en", "price", "amount", "active"]) {
        if (!Object.hasOwn(values,key)) continue;
        const label = labels[key];
        const field = element("label","",label);
        const input = element(key.startsWith("description") ? "textarea" : "input");
        input.name = key;
        if (key === "active") {
          input.type = "checkbox"; input.checked = values[key];
        } else {
          input.value = values[key] ?? "";
          if (key.startsWith("title") || key.startsWith("description")) input.maxLength = 12000;
          if (key.startsWith("description")) input.rows = 4;
          if (["price","amount"].includes(key)) {
            input.type = "number"; input.min = key === "amount" ? "0" : "0.000001";
            input.step = key === "amount" ? "1" : "any";
            input.required = true;
          }
        }
        field.append(input);
        form.append(field);
      }
      const save = element("button","button button-primary","Сохранить на FunPay");
      form.append(save);
      content.replaceChildren(form);
      form.onsubmit = async event => {
        event.preventDefault();
        const changes = {};
        for (const input of form.elements) {
          if (!input.name) continue;
          const val = input.type === "checkbox" ? input.checked : input.type === "number" ? input.valueAsNumber : input.value;
          if (val !== values[input.name]) changes[input.name] = val;
        }
        if (!Object.keys(changes).length) return errorAt("panel-error","Нет изменений.");
        if (!confirm("Сохранить изменения лота #" + lot.id + " на FunPay?")) return;
        save.disabled = true;
        try {
          await api("lot", {lot:lot.id,original:values,changes,currency});
          if (panel.open && version === panelVersion) panel.close();
          await refresh();
          showNotice("Лот #" + lot.id + " сохранён.");
        } catch(e) { errorAt("panel-error",e.message); }
        finally { save.disabled = false; }
      };
    } catch(e) {
      if (version === panelVersion) { content.replaceChildren(); errorAt("panel-error",e.message); }
    }
  }

  function orderRow(order) {
    const button = element("button", "order-row");
    button.type = "button";
    const main = element("span");
    main.append(
      element("strong", "row-title", order.title || "Заказ #" + order.id),
      element("span", "row-meta", [order.buyer, "#" + order.id, dateLabel(order.date)].filter(Boolean).join(" · ")),
    );
    const side = element("span", "row-right");
    side.append(element("span", "row-value", money(order.price, order.currency)), orderStatus(order));
    button.append(order.buyer ? avatar(order.buyer, order.buyer_avatar)
      : tile("bag", order.status === "paid" ? "amber" : "violet"), main, side);
    button.addEventListener("click", () => showDetail(order, "orders"));
    return button;
  }

  function lotCard(lot) {
    const button = element("button", "lot-card");
    button.type = "button";
    const top = element("span", "lot-top");
    top.append(element("span", "lot-category", lot.category || lot.section || "Лот FunPay"));
    if (lot.auto) top.append(element("span", "status on", "Автовыдача"));
    const bottom = element("span", "lot-bottom");
    bottom.append(element("b", "", money(lot.price, lot.currency)));
    if (lot.amount != null) bottom.append(element("span", "", lot.amount + " шт."));
    button.append(top, element("strong", "", lot.title || lot.section || "Лот #" + lot.id), bottom);
    button.addEventListener("click", () => showDetail(lot, "lots"));
    return button;
  }

  let activityDay = null;
  const activityCompactDate = new Intl.DateTimeFormat("ru-RU", {timeZone: moscow, day:"2-digit", month:"2-digit"});
  const activityLongDate = new Intl.DateTimeFormat("ru-RU", {timeZone: moscow, weekday:"long", day:"numeric", month:"long"});

  function drawActivity() {
    const chart = byId("chart"), detail = byId("activity-detail"), note = byId("activity-note");
    const orders = data.orders;
    const unavailable = !Array.isArray(orders) || !data.account;
    const baseNote = "По дате оформления заказа. Возвраты включены, неоплаченные заказы не учитываются.";
    if (unavailable) {
      const status = dataMessage(orders, "Нет данных о заказах.");
      chart.replaceChildren(element("p", "chart-placeholder", status));
      byId("activity-count").textContent = "—";
      byId("activity-today").textContent = "—";
      byId("activity-caption").textContent = "Семь календарных дней · МСК";
      detail.hidden = true;
      note.textContent = baseNote;
      activityDay = null;
      return;
    }
    const now = Date.now();
    const days = Array.from({ length: 7 }, (_, index) => {
      const date = new Date(now - (6 - index) * 86400000);
      return {date, label:activityCompactDate.format(date), key:dayKey.format(date), count:0};
    });
    let missingDate = false, beforeWindow = false;
    const byDay = new Map(days.map(day => [day.key, day]));
    const included = new Set(["paid", "closed", "refunded", "partially_refunded"]);
    for (const order of orders) {
      const timestamp = Date.parse(order.date);
      if (!Number.isFinite(timestamp)) {
        missingDate ||= order.status !== "unpaid";
        continue;
      }
      const key = dayKey.format(timestamp);
      if (key < days[0].key) beforeWindow = true;
      const day = byDay.get(key);
      if (day && included.has(order.status)) day.count++;
    }
    const partial = Boolean(data.orders_skipped || missingDate || (data.has_more_orders && !beforeWindow));
    const total = days.reduce((sum, day) => sum + day.count, 0), today = days.at(-1);
    const countValue = count => partial ? (count ? "≥" + formatNumber.format(count) : "—") : formatNumber.format(count);
    byId("activity-count").textContent = countValue(total);
    byId("activity-today").textContent = countValue(today.count);
    byId("activity-caption").textContent = days[0].label + " – " + today.label + " · МСК";
    note.textContent = baseNote + (partial ? " Загружены не все заказы: ≥ — минимум, «—» — точного числа нет." : "");
    const max = Math.max(...days.map(day => day.count));
    const step = Math.max(1, Math.ceil(max / 3));
    const top = 3 * step;
    const axisLabel = element("span", "chart-y-title", "Заказов");
    const axis = element("div", "chart-scale");
    axis.setAttribute("aria-hidden", "true");
    for (const tick of [top, step * 2, step, 0]) axis.append(element("span", "", formatNumber.format(tick)));
    const columns = element("div", "chart-columns");
    columns.setAttribute("role", "group");
    columns.setAttribute("aria-label", "Выбрать день");
    const markers = new Map();
    function pick(day) {
      activityDay = day.key;
      for (const [key, marker] of markers) marker.setAttribute("aria-pressed", String(key === day.key));
      const date = day === today ? "Сегодня, " + day.label : activityLongDate.format(day.date);
      detail.textContent = date + " · " + (partial && !day.count ? "точных данных нет"
        : (partial ? "найдено заказов: не менее " : "заказов: ") + formatNumber.format(day.count));
      detail.hidden = false;
    }
    for (const day of days) {
      const column = element("button", "chart-day" + (day === today ? " chart-today" : ""));
      column.type = "button";
      const label = (day === today ? "Сегодня, " : "") + activityLongDate.format(day.date);
      column.setAttribute("aria-label", label + " · " + (partial && !day.count ? "точного числа заказов нет"
        : (partial ? "заказов не менее " : "заказов: ") + formatNumber.format(day.count)));
      const plot = element("span", "chart-plot");
      const bar = element("span", "chart-bar");
      bar.style.setProperty("--bar-height", (day.count / top) * 100 + "%");
      bar.hidden = !day.count;
      plot.append(bar);
      column.append(element("span", "chart-number", countValue(day.count)), plot,
                    element("span", "chart-date", day.label));
      column.addEventListener("click", () => pick(day));
      markers.set(day.key, column);
      columns.append(column);
    }
    chart.replaceChildren(axisLabel, axis, columns, element("span", "chart-x-title", "День (МСК)"));
    pick(byDay.get(activityDay) || today);
  }

  function dataMessage(items, empty) {
    if (data.state === "loading") return "Загрузка…";
    if (items === null && fetching && data.account) return "Загрузка данных FunPay…";
    if (items === null || data.state === "unavailable") return "Данные недоступны. Попробуйте обновить.";
    if (data.state === "unlinked") return "Подключите FunPay в чате с ботом.";
    if (data.state === "disconnected") return "Переподключите FunPay в настройках аккаунта бота.";
    return empty;
  }

  const CONFIRMATION_AGE = 48 * 3600000;
  let confirmationList = {orders:[], cursor:null, ready:false, loading:false, key:null, skipped:0, error:""};
  const confirmationSheet = byId("confirmation-sheet"), confirmationBody = byId("confirmation-body");
  function confirmable(order) {
    return order.status === "paid" && Date.now() - Date.parse(order.date) > CONFIRMATION_AGE;
  }
  async function loadConfirmations(more = false, force = false) {
    if (guest || !data.account) return;
    const key = demo ? "demo" : data.account.key;
    if (key !== confirmationList.key || force) {
      confirmationList = {orders:[], cursor:null, ready:false, loading:false, key, skipped:0, error:""};
    }
    const current = confirmationList, cursor = more ? current.cursor : null;
    if (current.loading || (more && !cursor) || (!more && current.ready)) return;
    current.loading = true; current.error = ""; drawOrders();
    try {
      const result = demo ? { confirmations:data.orders.filter(confirmable), next_cursor:null, orders_skipped:0 }
        : await api("confirmation",{operation:"list",cursor});
      if (current !== confirmationList) return;
      if (!Array.isArray(result.confirmations)) throw Error("Не удалось загрузить список. Повтори обновление.");
      if (cursor && result.next_cursor === cursor) {
        current.cursor = null;
        throw Error("FunPay повторил страницу. Попробуй обновить список.");
      }
      const found = new Map((more ? current.orders : []).map(order=>[order.id,order]));
      for (const order of result.confirmations) found.set(order.id,order);
      current.orders = [...found.values()]; current.cursor = result.next_cursor;
      current.skipped = (more ? current.skipped : 0) + (result.orders_skipped || 0);
      current.ready = true;
      if (visiblePage === "orders") void loadTeamOrders(true, result.confirmations.map(order => String(order.id)));
    } catch (e) { if (current === confirmationList) current.error = e.message; }
    finally { if (current === confirmationList) { current.loading = false; drawOrders(); } }
  }

  async function prepareConfirmation(item) {
    if (guest || !data.account || !confirmable(item)) return;
    byId("detail").close();
    byId("confirmation-title").textContent = "Подтверждение заказа";
    byId("confirmation-order-tag").textContent = "ЗАКАЗ #" + item.id;
    confirmationBody.replaceChildren(element("p","loading","Проверяю статус на FunPay…"));
    confirmationSheet.showModal();
    const key = data.account?.key;
    try {
      const info = demo ? {id:item.id,url:"",support:""} : await api("confirmation",{operation:"check",order:item.id});
      if (!confirmationSheet.open || data.account?.key !== key) return;
      const hint = element("p","confirmation-hint","FunPay проверит выполнение по переписке. Проверь, что товар уже передан или услуга выполнена. Само обращение не отправится.");
      const form = element("form","confirmation-form");
      const label = element("label","","Когда и как выполнен заказ?");
      const details = element("textarea");
      details.rows=4; details.required=true; details.maxLength=1200;
      details.placeholder="Например: 15 декабря в 18:20 передал товар; это видно в чате заказа.";
      label.append(details);
      const ack = element("label","confirmation-ack");
      const checked = element("input"); checked.type="checkbox"; checked.required=true;
      ack.append(checked, element("span","","Подтверждаю, что заказ выполнен полностью"));
      const create = element("button","button button-primary access-primary","Подготовить текст");
      const error = element("p","access-error"); error.hidden=true; error.setAttribute("role","alert");
      form.append(label,ack,create,error);
      form.onsubmit = event => {
        event.preventDefault();
        if (!checked.checked || !details.value.trim()) {
          error.hidden=false; error.textContent="Опиши выполнение и отметь галочку."; return;
        }
        confirmationDraft(info,details.value.trim());
      };
      confirmationBody.replaceChildren(hint,form);
    } catch(e) {
      if(confirmationSheet.open) confirmationBody.replaceChildren(element("p","access-error",e.message));
    }
  }

  function confirmationDraft(info, details) {
    byId("confirmation-title").textContent = "Обращение готово";
    const subject = "Покупатель не подтверждает заказ #" + info.id;
    const linkLine = info.url ? "\nСсылка: " + info.url : "";
    const message = "Здравствуйте! Прошу проверить выполнение заказа #" + info.id + " и помочь с подтверждением. Заказ выполнен, но покупатель ещё не подтвердил его." +
      linkLine + "\n\nКогда и как выполнен заказ:\n" + details + "\n\nСпасибо.";
    const status = element("p","confirmation-copy"); status.setAttribute("role","status");
    function copy(text,node,message) {
      return async () => {
        try { await navigator.clipboard.writeText(text); status.textContent=message; }
        catch { node.focus(); node.select(); status.textContent="Текст выделен. Скопируй его вручную."; }
      };
    }
    const subjectLabel=element("label","confirmation-field","Тема"), bodyLabel=element("label","confirmation-field","Текст обращения");
    const title=element("input"), body=element("textarea"); title.readOnly=true; title.value=subject; body.rows=7; body.readOnly=true; body.value=message;
    subjectLabel.append(title); bodyLabel.append(body);
    const actions=element("div","confirmation-actions");
    actions.append(button("Скопировать тему",copy(subject,title,"Тема скопирована.")),
                   button("Скопировать текст",copy(message,body,"Текст скопирован.")));
    if (info.support === "https://support.funpay.com/tickets/new") {
      const link=element("a","button button-primary access-primary","Открыть портал FunPay");
      link.href=info.support; link.target="_blank"; link.rel="noopener noreferrer"; link.append(icon("up"));
      actions.append(link);
    }
    confirmationBody.replaceChildren(element("p","confirmation-hint",demo
      ? "Демонстрационный черновик, ничего не отправлено."
      : "Вставь тему и текст в форму FunPay и отправь после проверки. При необходимости приложи скриншоты."),subjectLabel,bodyLabel,actions,status);
  }

  function orderMatches(order) {
    const matchesStatus = orderFilter === "all" || order.status === orderFilter
      || (orderFilter === "confirmation" && confirmable(order))
      || (orderFilter === "refund" && ["refunded", "partially_refunded"].includes(order.status));
    const query = byId("order-search").value.trim().toLowerCase().replace(/^#/, "");
    return matchesStatus && [order.title, order.buyer, order.id, order.category].some((value) =>
      String(value ?? "").toLowerCase().includes(query));
  }

  async function loadMore() {
    if (paging) return paging;
    const cursor = data.next_cursor, current = data;
    if (!cursor) return;
    byId("more-orders").disabled = true;
    paging = api("orders", {cursor}).then(page => {
      if (current !== data || data.next_cursor !== cursor) return;
      if (!Array.isArray(page.orders) || page.next_cursor === cursor) throw Error("Не удалось загрузить следующую страницу.");
      const orders = new Map(data.orders.map(o => [o.id,o]));
      page.orders.forEach(o => orders.set(o.id,o));
      if (orders.size === data.orders.length && page.next_cursor) throw Error("FunPay повторил страницу продаж.");
      data.orders = [...orders.values()];
      data.orders_skipped = (data.orders_skipped || 0) + (page.orders_skipped || 0);
      data.next_cursor = page.next_cursor;
      data.has_more_orders = !!page.next_cursor;
      drawOrders();
      if (visiblePage === "orders") void loadTeamOrders(true, page.orders.map(order => String(order.id)));
      drawActivity();
    }).finally(() => { paging = null; byId("more-orders").disabled = false; });
    return paging;
  }

  function showStats() {
    if (!can("orders")) return;
    if (!data.account) return showNotice(dataMessage([], "Подключите FunPay."));
    if (!panel.open) panel.showModal();
    const version = ++panelVersion, content = byId("panel-content");
    byId("panel-title").textContent = "Статистика продаж";
    errorAt("panel-error");
    const filters = element("div","filters periods");
    for (const [days,label] of [[1,"24 ч"],[7,"7 дн."],[30,"30 дн."],[90,"90 дн."],[365,"Год"],[0,"Всё время"]]) {
      const b = element("button","",label);
      b.setAttribute("aria-pressed", String(statsPeriod === days));
      b.onclick = () => { statsPeriod = days; showStats(); };
      filters.append(b);
    }
    const result = element("div","stats-result");
    content.replaceChildren(filters,result);
    const since = statsPeriod ? Date.now() - statsPeriod * 86400000 : 0;
    function draw() {
      if (!Array.isArray(data.orders)) {
        result.replaceChildren(element("p","empty", dataMessage(data.orders, "")));
        return false;
      }
      const orders = data.orders.filter(o => Date.parse(o.date) >= since);
      const more = data.next_cursor && !data.orders.some(o => Date.parse(o.date) < since);
      const closed = orders.filter(o => o.status === "closed");
      const revenue = new Map();
      for (const o of closed) revenue.set(o.currency, (revenue.get(o.currency) || 0) + Number(o.price));
      const rows = element("dl");
      for (const [label,value] of [
        ["Выручка", [...revenue].map(([c,n]) => money(n,c)).join(" · ") || "0"],
        ["Заказы",orders.length],["Закрыты",closed.length],
        ["Оплачены", orders.filter(o => o.status === "paid").length],
        ["Возвраты",orders.filter(o => o.status.includes("refund")).length],
        ["Покупатели",new Set(orders.map(o => o.buyer).filter(Boolean)).size]]) {
        const row = element("div");
        row.append(element("dt","",label),element("dd","",value));
        rows.append(row);
      }
      result.replaceChildren(rows,element("p","row-meta","Выручка по закрытым заказам"));
      if (data.orders_skipped || more) result.append(element("p","loading",
        more ? "Загружаем остальные заказы…" : "Часть заказов недоступна"));
      return more;
    }
    (async () => {
      try {
        let pages = 0;
        while (panel.open && version === panelVersion && draw()) {
          if (++pages > 200) throw Error("Показаны данные по загруженным страницам.");
          await loadMore();
        }
      } catch (e) {
        if (version === panelVersion) {
          result.querySelector(".loading")?.remove();
          errorAt("panel-error", "Данные неполные. " + e.message);
        }
      }
    })();
  }

  function newTeamOrders(key = null) {
    return {key, members:[], records:new Map(), self:null, filter:"all", ready:false, loading:false, error:""};
  }

  let teamOrders = newTeamOrders(), teamEdit = null;
  const teamEditor = byId("team-order-editor");

  function teamEnabled() {
    return !!data.account && (demo || data.state === "connected") && can("orders");
  }

  function paintTeamOrders() {
    const state = teamOrders;
    const visible = teamEnabled();
    byId("team-orders-tools").hidden = !visible;
    byId("team-member-names").hidden = !visible || guest;
    byId("team-orders-filters").hidden = !visible || !state.ready || guest;
    byId("team-orders-caption").textContent = guest
      ? "Ваши назначения • только просмотр"
      : "Назначения и ручные отметки. Деньги не переводятся.";
    const status = state.loading ? "Загружаем отметки команды…" : state.error;
    byId("team-orders-status").textContent = status;
    byId("team-orders-status").hidden = !status;
    byId("team-orders-refresh").disabled = state.loading;
    for (const control of byId("team-orders-filters").querySelectorAll("button")) {
      control.setAttribute("aria-pressed", String(control.dataset.filter === state.filter));
    }
  }

  async function loadTeamOrders(force = false, orderIds = null) {
    if (!teamEnabled()) return false;
    const key = data.account.key;
    if (teamOrders.key !== key) teamOrders = newTeamOrders(key);
    const state = teamOrders;
    if (state.loading || (state.ready && !force)) return state.ready;
    state.loading = true;
    state.error = "";
    const ids = orderIds && [...new Set(orderIds)].slice(0, 150);
    const scoped = !!ids?.length;
    paintTeamOrders();
    try {
      const result = demo ? {members:[{id:"1",name:"Вы"},...Object.entries(demoTeamNames).map(([id,name])=>({id,name:demoNames.get(id) || name}))],
        self_id:"1", records:[...state.records.values()].map(record=>({...record,assignee_name:demoNames.get(record.assignee_id) || demoTeamNames[record.assignee_id] || record.assignee_name}))} : await api("team-orders", {
          operation:"list", ...(scoped ? {order_ids:ids} : {})
        });
      if (state !== teamOrders || data.account?.key !== key) return false;
      state.members = result.members;
      state.self = result.self_id == null ? null : String(result.self_id);
      if (!scoped) state.records.clear();
      else for (const id of ids) state.records.delete(id);
      for (const record of result.records) state.records.set(String(record.order_id), record);
      state.ready = true;
      return true;
    } catch (e) {
      if (state === teamOrders) state.error = e.message;
      return false;
    } finally {
      if (state === teamOrders) {
        state.loading = false;
        drawOrders();
      }
    }
  }

  function teamOrderMatches(order) {
    if (!teamOrders.ready || teamOrders.filter === "all" || guest) return true;
    const record = teamOrders.records.get(String(order.id));
    if (record?.assignee_id == null) return false;
    const mine = String(record.assignee_id) === teamOrders.self;
    return teamOrders.filter === "mine" ? mine
      : teamOrders.filter === "team" ? !mine : !record.paid;
  }

  function teamOrderRow(order) {
    const card = orderRow(order);
    if (!teamEnabled() || !teamOrders.ready) return card;
    const record = teamOrders.records.get(String(order.id));
    const assigned = record?.assignee_id != null;
    if (guest && !assigned) return card;
    const row = element("div", "team-order-row"), meta = element("div", "team-order-meta");
    row.dataset.teamOrderId = String(order.id);
    const mine = assigned && String(record.assignee_id) === teamOrders.self;
    const assignee = assigned ? (mine ? "Я" : record.assignee_name || "Участник") : "Без исполнителя";
    const person = element("span", "team-order-person", guest && mine ? "Назначено вам" : assignee);
    if (!guest && assigned) person.title = "Исполнитель: " + assignee;
    meta.append(person);
    if (assigned) {
      const payout = element("span", "team-order-state " + (record.paid ? "is-paid" : "is-unpaid"),
        record.paid ? "Выплата отмечена" : "Без отметки выплаты");
      if (record.paid_at) payout.title = "Отмечено " + dateLabel(record.paid_at, formatDate);
      meta.append(payout);
    }
    if (!guest) {
      const edit = element("button", "team-edit-button", assigned ? "Изменить" : "Назначить");
      edit.type = "button";
      edit.setAttribute("aria-label", `Изменить назначение заказа #${order.id}`);
      edit.setAttribute("aria-haspopup", "dialog");
      edit.onclick = () => openTeamOrder(order);
      meta.append(edit);
    }
    row.append(card, meta);
    return row;
  }

  function updateTeamEdit(resetPaid = false) {
    const assignment = byId("team-order-assignee"), check = byId("team-order-paid");
    const hint = byId("team-order-hint");
    const changed = assignment.value !== teamEdit.original;
    const wasPaid = !!teamEdit.record?.paid;
    const inactive = !!assignment.value && [...assignment.options].some(option => option.value === assignment.value && option.disabled);
    if (resetPaid) check.checked = !changed && wasPaid;
    assignment.disabled = teamEdit.saving || wasPaid;
    check.disabled = teamEdit.saving || !assignment.value || changed || (inactive && !wasPaid);
    hint.textContent = wasPaid ? "Чтобы сменить исполнителя, снимите отметку выплаты и сохраните."
      : inactive ? "Этот исполнитель больше не в команде. Выберите другого."
      : !assignment.value ? "Сначала назначьте исполнителя."
      : changed ? "Сохраните исполнителя, затем отметьте выплату." : "";
    byId("team-order-form").querySelector('button[type="submit"]').disabled = teamEdit.saving ||
      (inactive && (!wasPaid || check.checked)) || (!changed && check.checked === wasPaid);
  }

  function fillTeamEdit() {
    const order = teamEdit.order;
    teamEdit.record = teamOrders.records.get(String(order.id));
    teamEdit.original = teamEdit.record?.assignee_id == null ? "" : String(teamEdit.record.assignee_id);
    byId("team-order-label").textContent = "#" + order.id + (order.title ? " · " + order.title : "");
    const assignment = byId("team-order-assignee");
    const members = new Map(teamOrders.members.map(member => [String(member.id), member.name]));
    if (teamOrders.self) members.set(teamOrders.self, "Я");
    const options = [new Option("Без исполнителя", "")];
    if (teamOrders.self) options.push(new Option("Назначить себе", teamOrders.self));
    for (const [id, name] of members) {
      if (id !== teamOrders.self) options.push(new Option(name || "Участник", id));
    }
    if (teamEdit.original && !members.has(teamEdit.original)) {
      const inactive = new Option((teamEdit.record.assignee_name || "Участник") + " · доступ отозван", teamEdit.original);
      inactive.disabled = true;
      options.push(inactive);
    }
    assignment.replaceChildren(...options);
    assignment.value = teamEdit.original;
    updateTeamEdit(true);
  }

  function openTeamOrder(order) {
    if (guest || !teamEnabled() || !teamOrders.ready || teamEditor.open) return;
    teamEdit = {order, state:teamOrders, saving:false};
    errorAt("team-order-error");
    fillTeamEdit();
    teamEditor.showModal();
  }

  async function saveTeamOrder(event) {
    event.preventDefault();
    const edit = teamEdit;
    const form = byId("team-order-form"), save = form.querySelector('button[type="submit"]');
    if (!edit || edit.saving || save.disabled || guest || edit.state !== teamOrders) return;
    const assignment = byId("team-order-assignee"), check = byId("team-order-paid");
    const assignee = assignment.value || null;
    const paid = !!(assignee && !check.disabled && check.checked);
    const order_id = String(edit.order.id);
    const version = edit.record?.version ?? 0;
    edit.saving = true;
    save.disabled = true;
    assignment.disabled = true;
    check.disabled = true;
    errorAt("team-order-error");
    try {
      const result = demo ? {record:{order_id, assignee_id:assignee, assignee_name:teamOrders.members.find(x=>x.id===assignee)?.name || null,
        paid, paid_at:paid ? new Date().toISOString() : null, version:version + 1}}
        : await api("team-orders", {operation:"set", order_id, assignee_id:assignee, paid, version});
      if (edit.state !== teamOrders) return;
      if (result.record == null) teamOrders.records.delete(order_id);
      else teamOrders.records.set(order_id, result.record);
      if (teamEdit === edit && teamEditor.open) teamEditor.close();
      drawOrders();
      const savedRow = [...byId("orders-list").querySelectorAll(".team-order-row")]
        .find(row => row.dataset.teamOrderId === order_id);
      savedRow?.querySelector(".team-edit-button")?.focus({preventScroll:true});
      byId("feedback").textContent = "Отметка команды сохранена. Деньги не переводились.";
    } catch (e) {
      if (teamEdit !== edit || edit.state !== teamOrders) return;
      if (await loadTeamOrders(true, [order_id]) && teamEdit === edit) {
        const latest = teamOrders.records.get(order_id);
        if (version !== (latest?.version ?? 0)) fillTeamEdit();
      }
      if (teamEdit === edit) errorAt("team-order-error", e.message);
    } finally {
      if (teamEdit === edit) {
        edit.saving = false;
        assignment.disabled = false;
        updateTeamEdit();
      } else if (!teamEdit) {
        assignment.disabled = false;
      }
    }
  }

  function drawOrders() {
    paintTeamOrders();
    const isConfirmation = orderFilter === "confirmation" && !guest;
    byId("confirmation-filter").hidden = guest;
    byId("confirmation-tip").hidden = !isConfirmation;
    const more = byId("more-orders"), list = byId("orders-list");
    if (isConfirmation) {
      const state = confirmationList, orders = state.orders.filter(order => orderMatches(order) && teamOrderMatches(order));
      const empty = state.error || (state.loading ? "Загрузка…" : state.cursor
        ? "На загруженной странице таких заказов нет." : "Заказы старше 48 часов без подтверждения не найдены.");
      renderRows(list, orders, teamOrderRow, empty);
      if (state.error && orders.length) list.append(element("p","access-error",state.error));
      more.hidden=!state.cursor && !state.error;
      more.disabled=state.loading;
      more.textContent=state.error && !state.cursor ? "Повторить загрузку" : "Загрузить ещё";
      byId("order-subtitle").textContent = "Ожидают подтверждения · " + state.orders.length +
        (state.cursor || state.skipped ? " · список неполный" : "");
      return;
    }
    const orders = (data.orders || []).filter(order => orderMatches(order) && teamOrderMatches(order));
    const empty = teamOrders.ready && teamOrders.filter !== "all"
      ? "На загруженных страницах таких заказов нет." : "Заказы не найдены";
    renderRows(list, orders, teamOrderRow, dataMessage(data.orders, empty));
    more.hidden=!data.next_cursor; more.disabled=!!paging; more.textContent="Загрузить ещё";
    byId("order-subtitle").textContent = data.orders_skipped
      ? "Неполные данные · пропущено строк " + data.orders_skipped : "Последние продажи на FunPay";
  }

  function drawLots() {
    const query = byId("lot-search").value.trim().toLowerCase().replace(/^#/, "");
    const lots = (data.lots || []).filter((lot) => (lotFilter !== "auto" || lot.auto)
      && [lot.title, lot.id, lot.category, lot.section].some((value) =>
        String(value ?? "").toLowerCase().includes(query)));
    renderRows(byId("lots-list"), lots, lotCard, dataMessage(data.lots, "Лоты не найдены"));
  }

  function renderRows(container, items, builder, message) {
    container.replaceChildren(...(items.length ? items.map(builder) : [element("p", "empty", message)]));
  }

  let chats = [], plugins = [], chatFilter = "all", pluginFilter = "all";
  let conversation = null, panelVersion = 0, pending = 0, listVersion = 0;
  const panel = byId("panel"), thread = byId("thread");
  const demoMessages = new Map();
  const publicProfiles = window.FunPayProfiles.mount({byId, element, avatar, icon, api, demo});

  function errorAt(id, message = "") {
    byId(id).textContent = message;
    byId(id).hidden = !message;
  }

  async function api(action, payload = {}) {
    if (demo || !telegram?.initData) throw Error("Откройте кабинет в Telegram.");
    const account = data.account?.key;
    pending++;
    try {
      const response = await fetch("/miniapp/api/" + (guest ? "shared/" : "") + action, {
        method: "POST", credentials: "omit", cache: "no-store",
        headers: { Authorization: "tma " + telegram.initData, "Content-Type": "application/json" },
        body: JSON.stringify({ ...payload, account, ...(guest ? {guest:guestId} : {}) }),
      });
      if ([401, 409].includes(response.status)) {
        const message = response.status === 401 ? "Сессия истекла. Откройте кабинет заново в Telegram."
          : "Аккаунт изменился. Обновите кабинет.";
        resetPrivate();
        data = { state: "unavailable", settings: {}, orders: null, lots: null };
        render();
        showNotice(message);
        throw Error(message);
      }
      const result = await response.json();
      if (!response.ok) {
        if (result.access_revoked) {
          resetPrivate();
          data = { state:"unavailable", settings:{}, orders:null, lots:null };
          render();
        }
        throw Error(result.error || "Действие не выполнено.");
      }
      if (account !== data.account?.key) throw Error("Обновите кабинет.");
      return result;
    } catch (e) {
      if (e instanceof TypeError || e instanceof SyntaxError) throw Error("Нет подтверждения от сервера. Проверьте данные перед повтором.");
      throw e;
    } finally { pending--; }
  }

  function resetPrivate() {
    listVersion++;
    publicProfiles.close();
    teamOrders = newTeamOrders();
    teamEdit = null;
    if (teamEditor.open) teamEditor.close();
    byId("team-order-assignee").disabled = false;
    for (const modal of [panel, thread, byId("detail"), byId("invite-sheet"), byId("quick-sheet"), confirmationSheet]) if (modal.open) modal.close();
    confirmationList = {orders:[], cursor:null, ready:false, loading:false, key:null, skipped:0, error:""};
    quickRevision++; quickKey=null; quickData=[]; quickLoaded=false; quickLoading=false; quickError="";
    accessVersion++; accessData = null; accessLoading = false; accessRename = null;
    conversation = null;
    chats = []; plugins = [];
    for (const id of ["chat-list", "plugin-list", "panel-content", "messages", "detail-content"]) byId(id).replaceChildren();
    byId("reply").value = "";
  }

  function button(label, fn, css = "button button-secondary") {
    const node = element("button", css, label);
    node.type = "button";
    node.onclick = async () => {
      node.disabled = true;
      showNotice("");
      try { await fn(); }
      catch (e) { showNotice(e.message); }
      finally { node.disabled = false; }
    };
    return node;
  }

  function toggle(enabled, title, action) {
    const control = button("", action, "switch");
    control.setAttribute("role", "switch");
    control.setAttribute("aria-label", title);
    control.setAttribute("aria-checked", String(enabled));
    return control;
  }

  function drawSettings(id, fields) {
    const known = fields.filter(([key]) => Object.hasOwn(data.settings, key));
    renderRows(byId(id), known, ([key, title, symbol]) => {
      const enabled = data.settings[key];
      const row = element("div", "setting-row");
      const control = toggle(enabled, title, async () => {
        settingsVersion++;
        if (demo) data.settings[key] = !enabled;
        else data.settings = (await api("settings", { name: key, value: !enabled })).settings;
        drawSettings(id, fields);
        byId("feedback").textContent = title + (data.settings[key] ? " включено" : " выключено");
        telegram?.HapticFeedback?.selectionChanged();
      });
      control.disabled = !data.account;
      row.append(tile(symbol, "blue"), element("strong", "row-title", title), control);
      return row;
    }, dataMessage([], "Настройки появятся после подключения."));
  }

  function pluginTelegramLink(url) {
    return typeof url === "string" && /^https:\/\/t\.me\/[a-z0-9_]{5,32}\?start=fplug_(info|telethon)_[a-f0-9-]{36}$/i.test(url);
  }

  function pluginTelegramButton(label, url) {
    const link = element("a", "button button-secondary", label);
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    if (typeof telegram?.openTelegramLink === "function") link.onclick = event => {
      event.preventDefault();
      telegram.openTelegramLink(url);
    };
    return link;
  }

  function pluginPublicLink(url) {
    return typeof url === "string" && (/^https:\/\/funpay\.com\/orders\/[a-z0-9_-]{4,40}\/?$/i.test(url)
      || /^https:\/\/funpay\.bothost\.tech\/cs2\/[a-z0-9_-]{8,80}\/?$/i.test(url));
  }

  function pluginMenuButton(item, step, content) {
    if (pluginTelegramLink(item.telegram)) return pluginTelegramButton(item.label, item.telegram);
    if (pluginPublicLink(item.href)) {
      const link = element("a", "button button-secondary", item.label);
      link.href = item.href;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      return link;
    }
    if (pluginPublicLink(item.copy)) return button(item.label, async () => {
      try {
        await navigator.clipboard.writeText(item.copy);
        byId("feedback").textContent = "Ссылка скопирована.";
        showNotice("Ссылка скопирована.");
      } catch {
        let field = content.querySelector(".plugin-copy-field");
        if (!field) {
          field = element("input", "plugin-copy-field");
          field.readOnly = true;
          field.setAttribute("aria-label", "Ссылка для копирования");
          content.append(field);
        }
        field.value = item.copy;
        field.focus();
        field.select();
      }
    });
    if (Number.isInteger(item.id)) return button(item.label, () => step(item.id));
    return null;
  }

  function drawPlugins() {
    const installed = plugins.filter(p => p.installed).length;
    byId("plugin-count").textContent = "Установлено " + installed + " · Активно " + plugins.filter(p => p.enabled).length;
    const query = byId("plugin-search").value.trim().toLocaleLowerCase("ru");
    const items = plugins.filter(p => (pluginFilter === "all" || p.installed === (pluginFilter === "installed"))
      && (!query || [p.name,p.description].join(" ").toLocaleLowerCase("ru").includes(query)));
    renderRows(byId("plugin-list"), items, p => {
      const card = element("article", "panel plugin");
      const head = element("div", "panel-head");
      const label = element("div");
      label.append(element("h2", "", p.name), element("p", "", "v" + p.version));
      head.append(label);
      if (p.installed) head.append(toggle(p.enabled, p.name, () => changePlugin(p, "enable")));
      else head.append(tile("plug", "blue"));
      card.append(head, element("p", "description", p.description));
      const actions = element("div", "plugin-actions");
      if (!p.installed) actions.append(button("Установить", () => changePlugin(p, "install"), "button button-primary"));
      else {
        if (p.settings && p.enabled) actions.append(button("Настроить", () => openPanel(p.name, {tool:"plugin", uuid:p.uuid}), "button button-primary"));
        else actions.append(element("small", "", p.enabled ? "Без настроек" : p.settings ? "Включите плагин для настройки" : "Выключен"));
        if (!demo && !guest) actions.append(button("В боте", async () => {
          try {
            const { telegram: url } = await api("plugin", {action:"telegram", uuid:p.uuid});
            if (pluginTelegramLink(url)) pluginTelegramButton("В боте", url).click();
          } catch (e) { showNotice(e.message); }
        }));
        actions.append(button("Удалить", () => changePlugin(p, "delete"), "remove"));
      }
      card.append(actions);
      return card;
    }, dataMessage([], query ? "По запросу ничего не найдено." : pluginFilter === "installed" ? "Выберите плагин в каталоге." : "Нет доступных плагинов."));
  }

  async function changePlugin(p, action) {
    if (action === "delete" && !confirm("Удалить " + p.name + " вместе с его данными?")) return;
    if (demo) {
      p.installed = action !== "delete";
      p.enabled = action === "install" || (action === "enable" && !p.enabled);
    } else {
      plugins = (await api("plugin", {action, uuid:p.uuid, value:!p.enabled, confirm:action === "delete" ? p.uuid : null})).plugins;
    }
    drawPlugins();
  }

  function can(permission) {
    return !guest || (data.permissions || []).includes(permission);
  }

  const accessGroups = [
    { title:"Продажи", symbol:"trend", names:["orders","balance","refunds"] },
    { title:"Лоты", symbol:"box", names:["lots","edit_lots","publish_lots","raise_lots"] },
    { title:"Переписки", symbol:"chat", names:["chats","reply"] },
  ];
  const accessShort = {
    orders:"Заказы и статистика", balance:"Баланс", refunds:"Возвраты", lots:"Просмотр лотов",
    edit_lots:"Редактирование", publish_lots:"Публикация", raise_lots:"Поднятие", chats:"Чтение чатов", reply:"Ответы",
  };
  let accessData = null, accessKey = null, accessVersion = 0, accessTab = "active", accessLoading = false;
  let accessRename = null;
  const demoNames = new Map(), demoTeamNames = {"2":"Алексей","3":"Мария"};
  const inviteSheet = byId("invite-sheet"), inviteBody = byId("invite-sheet-body");

  function demoAccess() {
    return { permissions:accessShort, requires:{ refunds:"orders", edit_lots:"lots",publish_lots:"lots",raise_lots:"lots",reply:"chats" },
      access:[
        { id:"sample-1",guest:"2",name:demoNames.get("2") || demoTeamNames["2"],alias:demoNames.get("2") || null,permissions:["orders","lots","edit_lots"] },
        { id:"sample-2",guest:"3",name:demoNames.get("3") || demoTeamNames["3"],alias:demoNames.get("3") || null,permissions:["chats","reply"] },
        { id:"sample-3",guest:null,target:"82001004",expires:new Date(Date.now()+23*3600000).toISOString(),
          permissions:["orders","balance","lots"] },
      ] };
  }

  function drawAccess() {
    if (visiblePage !== "access") return;
    byId("access-account-name").textContent = data.account?.name || "FunPay";
    const list = byId("access-entries");
    const rows = accessData?.access || [];
    const active = rows.filter(entry=>entry.guest), waiting = rows.filter(entry=>!entry.guest);
    byId("access-active-tab").setAttribute("aria-pressed", String(accessTab === "active"));
    byId("access-invited-tab").setAttribute("aria-pressed", String(accessTab === "invited"));
    byId("access-active-tab").querySelector("b").textContent = active.length;
    byId("access-invited-tab").querySelector("b").textContent = waiting.length;
    byId("access-invite").disabled = !accessData || !data.account || accessLoading;
    if (accessLoading && !accessData) { list.replaceChildren(element("p","loading access-loading","Загружаю доступы…")); return; }
    if (!accessData) {
      list.replaceChildren(element("p","empty", data.account ? "Не удалось получить доступы." : "Подключи аккаунт FunPay."));
      if (data.account) list.append(button("Повторить", () => loadAccess()));
      return;
    }
    const selected = accessTab === "active" ? active : waiting;
    if (!selected.length) {
      const empty = element("div","access-empty");
      empty.append(tile(accessTab === "active" ? "user" : "link","blue"),
        element("strong","",accessTab === "active" ? "Участников пока нет" : "Нет ожидающих приглашений"),
        element("p","","Создай ссылку и отправь её человеку в Telegram."));
      list.replaceChildren(empty);
      return;
    }
    list.replaceChildren(...selected.map(entry => {
      const live = Boolean(entry.guest), row = element("article","access-member");
      const heading = element("div","access-member-head");
      const info = element("div","access-member-label");
      const title = live ? entry.alias || entry.name || "Участник" : entry.target ? "Для ID " + entry.target : "Приглашение по ссылке";
      info.append(element("h3","",title),element("p",live ? "access-telegram-id" : "",live ? "Telegram ID: " + entry.guest : "Истекает " + dateLabel(entry.expires, formatDate)));
      heading.append(tile(live ? "user" : "link", live ? "blue" : "amber"), info,
        element("span","access-state "+(live?"active":"waiting"),live?"Активен":"Ожидает"));
      const details = element("div","access-member-foot"), chips = element("div","access-chips");
      if (entry.permissions.length === Object.keys(accessData.permissions).length) chips.append(element("span","","Полный доступ"));
      else for(const key of entry.permissions) chips.append(element("span","",accessShort[key] || accessData.permissions[key]));
      const revoke = button(live ? "Отозвать" : "Отменить ссылку",async () => {
        if (demo) return showNotice("В демо доступы не изменяются.");
        if (!confirm(live ? "Отозвать доступ у " + title + "?" : "Отменить одноразовое приглашение?")) return;
        try {
          const key = accessKey;
          const state = await api("access",{operation:"revoke",id:entry.id});
          if (key !== data.account?.key || key !== accessKey) return;
          accessVersion++; accessData = state; drawAccess();
          byId("feedback").textContent = live ? "Доступ отозван." : "Приглашение отменено.";
        } catch(e) { errorAt("access-error",e.message); }
      },"access-revoke");
      const actions = element("div","access-member-actions");
      if (live) {
        const rename = element("button","access-rename",entry.alias ? "Переименовать" : "Задать имя");
        rename.type = "button";
        rename.onclick = () => {
          accessRename = {id:entry.id,draft:entry.alias || "",busy:false,error:""};
          drawAccess();
          byId("access-member-name")?.focus();
        };
        actions.append(rename);
      }
      actions.append(revoke);
      details.append(chips,actions);
      row.append(heading,details);
      if (live && accessRename?.id === entry.id) row.append(memberNameEditor(entry));
      return row;
    }));
  }

  function memberNameEditor(entry) {
    const edit = accessRename;
    const form = element("form","access-member-editor");
    const label = element("label","","Имя участника");
    label.htmlFor = "access-member-name";
    const field = element("input");
    field.id = "access-member-name";
    field.type = "text";
    field.autocomplete = "off";
    field.maxLength = 64;
    field.value = edit.draft;
    field.placeholder = "Например, Катя";
    field.disabled = edit.busy;
    field.setAttribute("aria-describedby","access-member-name-hint");
    const hint = element("p","","Это имя будет видно в списке команды и заказах. Пустое поле возвращает имя из Telegram.");
    hint.id = "access-member-name-hint";
    const error = element("p","access-error",edit.error);
    error.setAttribute("role","alert");
    error.hidden = !edit.error;
    const actions = element("div","access-member-actions");
    const cancel = element("button","button button-secondary","Отмена");
    cancel.type = "button";
    cancel.disabled = edit.busy;
    cancel.onclick = () => {accessRename = null; drawAccess();};
    const save = element("button","button button-primary","Сохранить имя");
    save.type = "submit";
    const sync = () => {save.disabled = edit.busy || field.value.trim() === (entry.alias || "");};
    field.oninput = () => {edit.draft = field.value; sync();};
    form.onsubmit = async event => {
      event.preventDefault();
      if (save.disabled || edit !== accessRename || guest || !data.account) return;
      const key = data.account.key, name = field.value.trim();
      edit.busy = true; edit.error = ""; drawAccess();
      try {
        if (demo) {
          if (name) demoNames.set(entry.guest,name);
          else demoNames.delete(entry.guest);
        }
        const state = demo ? demoAccess() : await api("access",{operation:"rename",id:entry.id,name});
        if (key !== data.account?.key || key !== accessKey) return;
        accessVersion++; accessLoading = false; accessData = state;
        if (accessRename === edit) accessRename = null;
        drawAccess();
        // Keep assignments, invalidate the member-name cache; Orders reloads on entry.
        if (demo && teamOrders.key === key) await loadTeamOrders(true);
        else if (teamOrders.key === key) teamOrders = newTeamOrders();
        byId("feedback").textContent = name ? "Имя участника сохранено." : "Возвращено имя из Telegram.";
      } catch (e) {
        if (accessRename === edit) edit.error = e.message;
      } finally {
        if (accessRename === edit) {edit.busy = false; drawAccess();}
      }
    };
    sync();
    actions.append(cancel,save);
    form.append(label,field,hint,error,actions);
    return form;
  }

  async function loadAccess(force = false) {
    if (guest || visiblePage !== "access") return;
    const key = data.account?.key || (demo ? "demo" : null);
    if (key !== accessKey) {
      accessVersion++; accessLoading = false; accessKey = key; accessData = null; accessTab = "active"; accessRename = null;
    }
    if (!data.account || (!force && (accessLoading || accessData))) return drawAccess();
    const version = ++accessVersion;
    accessLoading = true; errorAt("access-error"); drawAccess();
    try {
      const state = demo ? demoAccess() : await api("access",{operation:"list"});
      if (version === accessVersion && key === accessKey) accessData = state;
    } catch(e) {
      if (version === accessVersion && visiblePage === "access") errorAt("access-error",e.message);
    } finally {
      if (version === accessVersion) { accessLoading = false; drawAccess(); }
    }
  }

  function openInviteComposer() {
    if (guest || !data.account || !accessData || inviteSheet.open) return;
    const {permissions,requires} = accessData;
    const full = Object.keys(permissions), picked = new Set(["orders","lots"].filter(key=>Object.hasOwn(permissions,key)));
    const accountName = data.account.name, key = data.account.key;
    byId("invite-sheet-title").textContent = "Новое приглашение";
    byId("invite-sheet-account").textContent = accountName;
    const form = element("form","invite-form");
    const scroll = element("div","invite-scroll");
    const presetRow = element("div","invite-presets");
    const presets = [
      { label:"Только просмотр", description:"Заказы и лоты", symbol:"trend", keys:["orders","lots"] },
      { label:"Полный доступ", description:"Все права аккаунта", symbol:"shield", keys:full },
    ].map(({label,description,symbol,keys}) => {
      const pick = element("button","invite-preset");
      pick.type = "button";
      pick.append(icon(symbol),element("strong","",label),element("span","",description));
      pick.onclick = () => { picked.clear(); keys.filter(k=>Object.hasOwn(permissions,k)).forEach(k=>picked.add(k)); sync(); };
      presetRow.append(pick);
      return { pick, keys:keys.filter(k=>Object.hasOwn(permissions,k)) };
    });
    scroll.append(element("p","invite-intro","Выбери готовый набор или настрой права по одному."),presetRow);
    const groups = element("div","invite-groups"), fields = new Map();
    for (const {title,symbol,names} of accessGroups) {
      const keys = names.filter(name=>Object.hasOwn(permissions,name));
      if (!keys.length) continue;
      const group = element("fieldset","invite-group");
      const legend = element("legend");
      legend.append(icon(symbol),element("span","",title));
      group.append(legend);
      for(const name of keys) {
        const input = element("input");
        input.type = "checkbox"; input.name = name;
        const row = element("label","invite-right");
        const box = element("span","invite-checkbox"); box.setAttribute("aria-hidden","true"); box.append(icon("check"));
        row.append(input, box, element("span","",permissions[name]));
        if(name === "refunds") row.append(element("small","invite-sensitive","Необратимо"));
        input.onchange = () => {
          if (input.checked) { picked.add(name); if(requires[name]) picked.add(requires[name]); }
          else { picked.delete(name); for(const [child,parent] of Object.entries(requires)) if(parent === name) picked.delete(child); }
          sync();
        };
        fields.set(name,input);
        group.append(row);
      }
      groups.append(group);
    }
    scroll.append(groups);
    const targetLabel = element("label","invite-recipient");
    const target = element("input"); target.type="text"; target.inputMode="numeric"; target.maxLength=19;
    target.autocomplete="off"; target.placeholder="Например, 123456789";
    targetLabel.append(element("strong","","Telegram ID получателя"),element("span","","Необязательно, но с ним ссылку сможет принять только этот человек."),target);
    scroll.append(targetLabel);
    const error = element("p","access-error"); error.hidden = true; error.setAttribute("role","alert"); scroll.append(error);
    const footer = element("div","invite-footer"), status = element("span","invite-count");
    status.setAttribute("aria-live","polite");
    const submit = element("button","button button-primary access-primary");
    submit.append(icon("link"),element("span","","Создать ссылку"));
    footer.append(status,submit);
    form.append(scroll,footer);
    inviteBody.replaceChildren(form);
    let sending = false;
    function sync() {
      for (const [k,input] of fields) input.checked = picked.has(k);
      for (const {pick,keys} of presets) pick.setAttribute("aria-pressed",String(keys.length === picked.size && keys.every(k=>picked.has(k))));
      status.textContent = "Выбрано " + picked.size + " из " + full.length;
      submit.disabled = sending || !picked.size;
    }
    function fail(message) { error.textContent = message; error.hidden = false; error.scrollIntoView({block:"nearest"}); }
    form.onsubmit = async event => {
      event.preventDefault();
      if (sending || !picked.size) return;
      const recipient = target.value.trim();
      if (recipient && !/^[1-9]\d{0,18}$/.test(recipient)) return fail("Нужен числовой Telegram ID.");
      if (demo) return fail("Демо: реальную ссылку можно создать из кабинета в Telegram.");
      // Be explicit because refund capability lets the invitee issue real refunds.
      if (picked.has("refunds") && !confirm("Приглашённый сможет возвращать деньги покупателям. Создать ссылку с этим правом?")) return;
      sending=true; error.hidden=true; sync();
      try {
        const state = await api("access",{operation:"create",permissions:[...picked],target:recipient});
        if (!inviteSheet.open || visiblePage !== "access" || key !== data.account?.key) return;
        accessVersion++; accessData=state; accessTab="invited"; drawAccess();
        if (!/^https:\/\/t\.me\/[A-Za-z0-9_]+\?start=fpview_[A-Za-z0-9_-]+$/.test(state.link || "")) return fail("Ссылка не получена. Проверь список приглашений.");
        invitationReady(state.link,recipient,permissions,[...picked]);
      } catch(e) { if(inviteSheet.open) fail(e.message); }
      finally { sending=false; sync(); }
    };
    sync(); inviteSheet.showModal();
  }

  function invitationReady(link, recipient, permissions, picked) {
    byId("invite-sheet-title").textContent = "Ссылка готова";
    const panel = element("div","invite-ready");
    const text = recipient ? "Приглашение сможет принять только Telegram ID " + recipient + "."
      : "Отправь ссылку только нужному человеку. Её примет тот, кто первым нажмёт «Старт» в боте.";
    const field = element("input","invite-readonly");
    field.value = link; field.readOnly = true; field.setAttribute("aria-label","Одноразовая ссылка");
    const message = element("p","invite-copy-status"); message.setAttribute("role","status");
    const chips = element("div","access-chips");
    picked.forEach(k=>chips.append(element("span","",accessShort[k] || permissions[k])));
    const copy = button("Скопировать ссылку",async () => {
      try { await navigator.clipboard.writeText(link); message.textContent = "Ссылка скопирована."; }
      catch { field.focus(); field.select(); message.textContent = "Ссылка выделена. Скопируй её вручную."; }
    },"button button-primary access-primary");
    copy.prepend(icon("link"));
    panel.append(element("p","",text),element("span","invite-ttl","Одно использование · 24 часа"),chips,
      field,copy,element("small","","Скопируй сейчас: после закрытия эту ссылку нельзя открыть снова."),message);
    inviteBody.replaceChildren(panel); copy.focus();
  }

  function openPanel(title, start) {
    if (!data.account) return showNotice(dataMessage([], "Подключите FunPay."));
    if (guest && !((start.tool === "fp_lot_create" && can("publish_lots"))
      || (start.tool === "order" && can("orders")))) return;
    byId("panel-title").textContent = title;
    if (!panel.open) panel.showModal();
    panel.removeAttribute("aria-busy");
    const version = ++panelVersion;
    const content = byId("panel-content");
    const step = async payload => {
      if (version !== panelVersion || !panel.open || panel.hasAttribute("aria-busy")) return;
      panel.setAttribute("aria-busy","true");
      errorAt("panel-error");
      const wait = element("p","loading","Загрузка…");
      content.prepend(wait);
      try {
        const result = await api("menu", payload);
        if (!panel.open || version !== panelVersion) return;
        content.replaceChildren();
        for (const block of result.blocks) {
          content.append(element("p","menu-text",block.text));
          for (const row of block.rows) {
            const group = element("div", "menu-row");
            for (const item of row) {
              const control = pluginMenuButton(item, id => step({step:result.step, button:id}), content);
              if (control) group.append(control);
            }
            if (group.childElementCount) content.append(group);
          }
        }
        for (const alert of result.alerts) {
          const message = element("p","menu-text plugin-setting-status",alert);
          message.setAttribute("role","status");
          content.append(message);
        }
        if (result.prompt) {
          const form = element("form","menu-input");
          const secret = result.input_kind === "secret";
          const stock = result.input_kind === "private-multiline";
          const input = element(secret || ["lot_search","channel_prefix"].includes(result.input_kind) ? "input" : "textarea");
          if (result.input_kind === "lot_search") input.type = "search";
          if (secret) input.type = "password";
          if (stock) input.classList.add("private-plugin-input");
          const kind = result.input_kind;
          input.maxLength = ({review_template:999, delivery_template:3000, channel_prefix:64, "private-multiline":500499})[kind] || 12000;
          if (!stock && !secret && typeof result.input_value === "string") input.value = result.input_value;
          input.autocomplete = secret ? "new-password" : "off";
          input.autocapitalize = "none";
          input.spellcheck = false;
          input.required = true;
          input.placeholder = result.input_kind === "lot_search" ? "Найти игру или сервис"
            : secret ? "Введите секретное значение" : stock ? "Добавьте позиции, по одной на строку"
              : kind === "review_template" ? "Шаблон ответа на отзыв"
              : kind === "delivery_template" ? "Шаблон сообщения покупателю"
              : kind === "channel_prefix" ? "Префикс названия канала" : "Введите значение";
          input.setAttribute("aria-label", input.placeholder);
          const submit = element("button","button button-primary",kind === "lot_search" ? "Найти"
            : stock ? "Пополнить склад" : ["review_template","delivery_template"].includes(kind)
              ? "Сохранить шаблон" : kind === "channel_prefix" ? "Сохранить префикс" : "Продолжить");
          form.append(input, submit);
          form.onsubmit = e => {
            e.preventDefault();
            const value = input.value.trim();
            if (!value) return;
            if (kind === "review_template" && value.split(/\r?\n/).length > 10)
              return errorAt("panel-error", "Шаблон должен содержать не больше 10 строк.");
            step({step:result.step,text:value});
          };
          if (result.input_kind === "lot_search") content.prepend(form);
          else content.append(form);
        }
        if (!content.childElementCount) content.append(element("p","menu-text", result.plugin_no_result
          ? "Плагин не вернул результат в Mini App. Проверьте сообщения бота и состояние настройки перед повтором."
          : "Ответ не получен. Проверьте состояние в боте."));
        if (["plugin","delivery","review_replies"].includes(start.tool)) {
          const nav = element("div","plugin-settings-nav");
          nav.append(element("strong","",start.tool === "plugin" ? "Настройки плагина" : title), button("В начало", () => {
            if (!panel.hasAttribute("aria-busy")) openPanel(title, start);
          }));
          if (pluginTelegramLink(result.telethon)) nav.append(pluginTelegramButton("Telethon в Telegram", result.telethon));
          if (pluginTelegramLink(result.telegram)) nav.append(pluginTelegramButton("Открыть в боте", result.telegram));
          content.prepend(nav);
        }
        panel.scrollTop = 0;
      } catch (e) {
        if (!panel.open || version !== panelVersion) return;
        content.replaceChildren(button("Открыть меню заново", () => openPanel(title, start)));
        errorAt("panel-error",e.message);
      }
      finally { wait.remove(); if (version === panelVersion) panel.removeAttribute("aria-busy"); }
    };
    content.replaceChildren();
    errorAt("panel-error");
    if (demo) content.append(element("p","menu-text","В демо доступны примеры чатов и переключатели. Для работы с реальными данными откройте кабинет в Telegram."));
    else step(start);
  }

  function chatState(kind, title, description, retry) {
    const node = element("div", "chat-state " + kind);
    node.setAttribute("role", "status");
    node.append(tile(kind === "error" ? "refresh" : "chat", "violet"),
      element("strong", "", title));
    if (description) node.append(element("p", "", description));
    if (retry) node.append(button("Повторить", retry));
    return node;
  }

  function drawChats() {
    const q = byId("chat-search").value.toLocaleLowerCase("ru").trim();
    const filtered = chats.filter(c => (chatFilter === "all" || c.unread)
      && (c.name + " " + c.text).toLocaleLowerCase("ru").includes(q));
    const unread = chats.filter(c => c.unread).length;
    byId("chat-count").textContent = "Диалоги: " + chats.length + " · Непрочитанные: " + unread;
    const list = byId("chat-list");
    if (!filtered.length) {
      return list.replaceChildren(q
        ? chatState("empty", "Поиск ничего не нашёл", "Попробуйте другое имя или слово из сообщения.")
        : chatFilter === "unread"
          ? chatState("empty", "Нет непрочитанных", "Все новые сообщения уже просмотрены.")
          : chatState("empty", "Диалогов пока нет", "Когда покупатели напишут на FunPay, переписка появится здесь."));
    }
    const selected = document.activeElement?.dataset?.chatId;
    list.replaceChildren(...filtered.map(chat => {
      const row = button("", () => openChat(chat), "order-row chat-row" + (chat.unread ? " unread" : ""));
      row.dataset.chatId = chat.id;
      const clock = typeof chat.time === "string" && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(chat.time) ? chat.time : "";
      if (chat.unread) row.setAttribute("aria-label", [chat.name, "непрочитанное сообщение", clock && clock + " МСК"].filter(Boolean).join(" · "));
      const summary = element("span", "chat-summary");
      const heading = element("span", "chat-row-heading");
      heading.append(element("strong", "row-title", chat.name));
      if (clock) {
        const time = element("time", "chat-preview-time", clock);
        time.dateTime = clock;
        time.title = "Время последнего сообщения · МСК";
        heading.append(time);
      }
      summary.append(heading, element("span", "row-meta", chat.text));
      const indicator = chat.unread ? element("span", "chat-unread-dot") : icon("arrow");
      if (!chat.unread) indicator.classList.add("chat-chevron");
      indicator.setAttribute("aria-hidden", "true");
      row.append(avatar(chat.name, chat.avatar), summary, indicator);
      return row;
    }));
    if (selected) [...list.children].find(row => row.dataset.chatId === selected)?.focus({preventScroll:true});
  }

  function syncChatViewport() {
    if (!thread.open || !window.visualViewport) return;
    thread.style.setProperty("--thread-viewport-height", Math.round(window.visualViewport.height) + "px");
    thread.style.setProperty("--thread-viewport-top", Math.round(window.visualViewport.offsetTop) + "px");
  }

  const defaultReplies = [
    { title:"Приветствие", text:"Здравствуйте! Чем могу помочь?" },
    { title:"Номер заказа", text:"Пришлите, пожалуйста, номер заказа на FunPay." },
    { title:"Уточнить детали", text:"Расскажите, пожалуйста, подробнее: на каком шаге возникла проблема?" },
    { title:"Проверю", text:"Спасибо, что написали. Проверю и отвечу здесь." },
    { title:"Спасибо", text:"Спасибо за покупку! Если будут вопросы, напишите сюда." },
  ];
  const quickSheet = byId("quick-sheet"), quickBody = byId("quick-body");
  let quickData = [], quickKey = null, quickLoaded = false, quickLoading = false, quickError = "", quickRevision = 0;
  let quickConversation = null, quickScreen = "list", quickQuery = "";

  function insertQuick(text, c) {
    if (!c || conversation !== c || c.sending || !can("reply")) return;
    const input = byId("reply"), old = input.value;
    const separator = old && !/\s$/.test(old) ? "\n" : "";
    if (old.length + separator.length + text.length > input.maxLength) {
      const message = "В черновике не хватает места для шаблона.";
      if (quickSheet.open) {
        const error = byId("quick-error"); if(error) { error.hidden=false; error.textContent=message; }
      } else errorAt("chat-error",message);
      return;
    }
    input.value = old + separator + text;
    if (quickSheet.open) quickSheet.close();
    input.focus();
    input.setSelectionRange(input.value.length,input.value.length);
    byId("feedback").textContent = "Шаблон добавлен в черновик. Сообщение не отправлено.";
  }

  function drawQuickToolbar(c) {
    byId("quick-toolbar").hidden = !can("reply");
    byId("quick-chips").replaceChildren(...[...quickData, ...defaultReplies].slice(0,4)
      .map(row => button(row.title, () => insertQuick(row.text,c),"quick-chip")));
  }

  async function loadQuickReplies(force = false) {
    if (guest || demo || !data.account) return;
    const key = data.account.key;
    if (key !== quickKey) {
      quickData = []; quickKey = key; quickLoaded = false; quickLoading = false; quickError = "";
    }
    if (quickLoading || (quickLoaded && !force)) return;
    quickLoading = true; quickError = "";
    const revision = quickRevision;
    try {
      const state = await api("quick-replies",{operation:"list"});
      if (key !== quickKey || revision !== quickRevision) return;
      quickData = state.templates || []; quickLoaded = true;
      if (conversation) drawQuickToolbar(conversation);
    } catch (e) { if (key === quickKey && revision === quickRevision) quickError = e.message; }
    finally {
      if (key === quickKey) {
        quickLoading=false;
        if (quickSheet.open && quickScreen === "list") renderQuickList();
      }
    }
  }

  function renderQuickList() {
    quickScreen = "list";
    byId("quick-title").textContent = "Быстрые ответы";
    const filter = element("input","quick-search");
    filter.type="search"; filter.placeholder="Поиск по шаблонам"; filter.value=quickQuery;
    filter.setAttribute("aria-label",filter.placeholder);
    const top = element("div","quick-sheet-controls");
    const error = element("p","access-error"); error.id="quick-error"; error.hidden = true; error.setAttribute("role","alert");
    top.append(element("p","quick-hint","Нажми на шаблон, чтобы добавить его в черновик. Сам он не отправится."),filter,error);
    if (!guest) {
      const add = button("Новый шаблон",() => editQuickReply(),"button button-secondary quick-add");
      add.prepend(icon("plus"));
      top.append(add);
    }
    if (quickLoading) top.append(element("p","quick-hint","Загружаю свои шаблоны…"));
    else if (quickError) top.append(element("p","quick-hint",quickError),button("Повторить",() => loadQuickReplies(true)));
    const list = element("div","quick-list");
    function cards() {
      list.replaceChildren();
      const query = filter.value.trim().toLocaleLowerCase("ru");
      for (const [label, rows] of [["Мои шаблоны",quickData],["Готовые ответы",defaultReplies]]) {
        const found = rows.filter(row => (row.title+" "+row.text).toLocaleLowerCase("ru").includes(query));
        if (!found.length) continue;
        list.append(element("h3","",label));
        for (const row of found) {
          const card = element("article","quick-card");
          const insert = button("",() => insertQuick(row.text,quickConversation),"quick-use");
          insert.append(element("strong","",row.title),element("span","",row.text));
          card.append(insert);
          if (row.id && !guest) {
            const edit = button("Изменить",() => editQuickReply(row),"quick-edit");
            edit.setAttribute("aria-label","Изменить «" + row.title + "»");
            card.append(edit);
          }
          list.append(card);
        }
      }
      if (!list.childElementCount) list.append(element("p","empty","Ничего не найдено."));
    }
    filter.oninput = () => { quickQuery = filter.value; cards(); };
    quickBody.replaceChildren(top,list); cards();
  }

  function editQuickReply(row = null) {
    if (guest || !quickSheet.open) return;
    quickScreen = "edit";
    byId("quick-title").textContent = row ? "Изменить шаблон" : "Новый шаблон";
    const form = element("form","menu-input quick-form");
    const title = element("input"), text = element("textarea");
    title.name="title"; title.required = true; title.maxLength=42; title.value=row?.title || "";
    text.name="text"; text.required = true; text.maxLength=1200; text.value=row?.text || ""; text.rows=5;
    const titleLabel = element("label","","Короткое название"); titleLabel.append(title);
    const textLabel = element("label","","Текст сообщения"); textLabel.append(text);
    const error=element("p","access-error"); error.hidden=true; error.setAttribute("role","alert");
    const footer=element("div","quick-form-actions");
    const back=button("Назад",renderQuickList), save=element("button","button button-primary access-primary","Сохранить");
    footer.append(back,save);
    form.append(titleLabel,textLabel,error,footer);
    const c=quickConversation, key=quickKey;
    async function change(operation, extra={}) {
      error.hidden = true;
      let state;
      if (demo) {
        const id=row?.id || "demo-" + String(Date.now());
        if (operation === "delete") quickData = quickData.filter(t=>t.id!==id);
        else quickData = [{id,...extra},...quickData.filter(t=>t.id!==id)];
        state={templates:quickData};
      } else state=await api("quick-replies",{operation,id:row?.id,...extra});
      if (key !== quickKey || c !== conversation) return;
      quickRevision++; quickError = "";
      quickData=state.templates || []; quickLoaded = true; drawQuickToolbar(c);
      if (quickSheet.open) renderQuickList();
    }
    if (row) footer.append(button("Удалить",async () => {
      if (!confirm("Удалить шаблон «" + row.title + "»?")) return;
      try { await change("delete"); } catch(e) { error.hidden=false; error.textContent=e.message; }
    },"access-revoke"));
    form.onsubmit=async event=>{
      event.preventDefault();
      if (save.disabled) return;
      if (!title.value.trim() || !text.value.trim()) { error.hidden=false; error.textContent="Введите название и текст шаблона."; return; }
      save.disabled=true;
      try { await change("save",{title:title.value.trim(),text:text.value.trim()}); }
      catch(e) { error.hidden=false; error.textContent=e.message; }
      finally { save.disabled=false; }
    };
    quickBody.replaceChildren(form);
  }

  function openQuickReplies() {
    if (!conversation || !can("reply") || quickSheet.open) return;
    quickConversation=conversation; quickQuery=""; renderQuickList(); quickSheet.showModal();
    if (!quickLoaded && !quickLoading) void loadQuickReplies();
  }

  function drawThreadPeer(chat) {
    const peer = element("button", "chat-profile-link");
    peer.type = "button";
    peer.setAttribute("aria-label", "Открыть профиль " + chat.name);
    peer.append(avatar(chat.name, chat.avatar), element("span", "", chat.name), icon("up"));
    peer.onclick = () => publicProfiles.open({name:chat.name, photo:chat.avatar, chat:chat.id});
    byId("thread-name").replaceChildren(peer);
  }

  function openChat(chat) {
    const c = conversation = { chat, messages:new Map(), reviews:new Map(), displayed:false, loading:false, sending:false };
    drawThreadPeer(chat);
    byId("reply").value = "";
    byId("photo").value = "";
    byId("older").hidden = true;
    byId("messages").replaceChildren(chatState("loading", "Загружаем переписку…"));
    errorAt("chat-error");
    thread.showModal();
    syncChatViewport();
    if (!guest && !demo && quickKey !== data.account?.key) quickData=[];
    drawQuickToolbar(c);
    void loadQuickReplies();
    return historyPage(c);
  }

  function reviewCard(review) {
    const card = element("section", "chat-review");
    card.append(element("strong", "", "Отзыв покупателя"));
    if (Number.isInteger(review.rating) && review.rating >= 1 && review.rating <= 5) {
      const rating = element("span", "chat-review-rating", "★".repeat(review.rating) + "☆".repeat(5 - review.rating));
      rating.setAttribute("role", "img");
      rating.setAttribute("aria-label", "Оценка " + review.rating + " из 5");
      card.append(rating);
    }
    if (review.comment) card.append(element("p", "", review.comment));
    if (review.reply) {
      const reply = element("div", "chat-review-reply");
      reply.append(element("span", "", "Ответ продавца"), element("p", "", review.reply));
      card.append(reply);
    }
    return card;
  }

  function displayMessages(c, stick, older = false) {
    const list = byId("timeline"), oldHeight = list.scrollHeight;
    const messages = [...c.messages.values()].sort((a,b) => Number(a.id) - Number(b.id));
    // A deal can appear in payment, completion, and review notices. Show
    // the current review once, on its latest loaded FunPay message.
    const latestNotice = new Map();
    for (const m of messages) if (m.deal) latestNotice.set(m.deal.id, m.id);
    const target = byId("messages");
    if (!messages.length) {
      target.replaceChildren(chatState("empty", "Сообщений пока нет", "Переписка появится после первого сообщения."));
      c.displayed = true;
      return;
    }
    target.replaceChildren(...messages.map(m => {
      const service = !m.mine && m.author === "FunPay" && !!m.deal;
      const bubble = element("div", "bubble" + (m.mine ? " mine" : service ? " service" : ""));
      const meta = element("small");
      meta.append(element("span","",m.mine ? "Вы" : m.author));
      if (m.time) {
        const time = element("time","",m.time);
        time.dateTime = m.time;
        time.title = "Время отправки · МСК";
        meta.append(time);
      }
      bubble.append(meta);
      if (m.text && m.text !== m.image) bubble.append(element("p","",m.text));
      if (m.deal) {
        const card = element("div", "chat-deal");
        card.append(element("span", "", "Сумма сделки · #" + m.deal.id),
          element("strong", "", money(m.deal.price, m.deal.currency)));
        const url = publicLink("orders", m.deal.id);
        if (url) {
          const link = element("a", "text-link", "На FunPay");
          link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer";
          card.append(link);
        }
        bubble.append(card);
        const review = c.reviews.get(m.deal.id);
        if (review && latestNotice.get(m.deal.id) === m.id) bubble.append(reviewCard(review));
      }
      if (m.image && (/^https:\/\//i.test(m.image) || (demo && m.image === "/miniapp/brand.svg"))) {
        const link = element("a","chat-image");
        link.href = m.image;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const photo = element("img");
        photo.alt = "Фото в чате";
        photo.loading = "lazy";
        photo.referrerPolicy = "no-referrer";
        const candidates = Array.isArray(m.image_alternates) ? m.image_alternates : [];
        const alternatives = candidates.filter(url => typeof url === "string" && /^https:\/\//i.test(url) && url !== m.image);
        photo.onerror = () => {
          const next = alternatives.shift();
          if (next) { photo.src = next; link.href = next; }
          else { link.href = m.image; link.replaceChildren(element("span","text-link","Фото недоступно · Открыть оригинал")); }
        };
        photo.src = m.image;
        link.append(photo);
        bubble.append(link);
      } else if (m.has_image) {
        bubble.append(element("p","attachment-missing","Фото недоступно"));
      } else if (!m.text) {
        bubble.append(element("p","attachment-missing","Сообщение без текста"));
      }
      return bubble;
    }));
    c.displayed = true;
    if (older) list.scrollTop += list.scrollHeight - oldHeight;
    else if (stick) list.scrollTop = list.scrollHeight;
  }

  async function historyPage(c, older = false) {
    if (!c || c.loading || c.sending) return;
    c.loading = true;
    const olderButton = byId("older");
    if (older) {
      olderButton.disabled = true;
      olderButton.textContent = "Загружаем…";
    }
    const before = older ? [...c.messages.keys()].sort((a,b)=>Number(a)-Number(b))[0] : undefined;
    try {
      const after = !older && c.messages.size
        ? [...c.messages.keys()].sort((a,b)=>Number(b)-Number(a))[0] : undefined;
      const result = demo ? {messages: demoMessages.get(c.chat.id)} : await api("history", {chat:c.chat.id, before, after});
      if (conversation !== c) return;
      const { messages } = result;
      if (result.avatar && c.chat.avatar !== result.avatar) {
        c.chat.avatar = result.avatar;
        const row = chats.find(chat => chat.id === c.chat.id);
        if (row) row.avatar = result.avatar;
        drawThreadPeer(c.chat);
        drawChats();
      }
      const list = byId("timeline");
      const stick = !c.messages.size || list.scrollHeight - list.scrollTop - list.clientHeight < 60;
      if (!c.messages.size || older) byId("older").hidden = demo || !messages.length;
      let changed = !c.displayed;
      for (const m of messages) {
        const previous = c.messages.get(m.id);
        if (!m.time) m.time = previous?.time;
        if (m.deal && Object.hasOwn(m.deal, "review")) {
          if (JSON.stringify(c.reviews.get(m.deal.id)) !== JSON.stringify(m.deal.review)) changed = true;
          c.reviews.set(m.deal.id, m.deal.review);
        }
        if (!m.deal) m.deal = previous?.deal;
        if (JSON.stringify(previous) !== JSON.stringify(m)) {
          c.messages.set(m.id,m);
          changed = true;
        }
      }
      if (changed) displayMessages(c,stick,older);
      if (!c.sendFailed) errorAt("chat-error");
    } catch (e) {
      if (conversation === c) {
        if (!c.messages.size) byId("messages").replaceChildren(
          chatState("error", "Не удалось открыть переписку", e.message, () => historyPage(c)));
        else errorAt("chat-error",e.message);
      }
    } finally {
      c.loading = false;
      if (older && conversation === c) {
        olderButton.disabled = false;
        olderButton.textContent = "Ранние сообщения";
      }
    }
  }

  async function sendReply(photo) {
    if (!can("reply")) return;
    const c = conversation, input = byId("reply"), text = input.value.trim();
    if (!c || c.sending || (!photo && !text)) return;
    c.sending = true;
    const fields = [...byId("compose").elements];
    fields.forEach(node => node.disabled = true);
    try {
      let sent;
      if (photo) {
        if (demo) throw Error("Фото можно отправить в Telegram-кабинете.");
        if (photo.size > 4194304 || !["image/jpeg","image/png"].includes(photo.type)) throw Error("Нужен JPEG или PNG до 4 МБ.");
        const image = await new Promise((resolve,reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.onerror = () => reject(Error("Не удалось прочитать файл."));
          reader.readAsDataURL(photo);
        });
        if (conversation !== c) return;
        sent = (await api("image",{chat:c.chat.id,image})).sent;
      } else if (demo) {
        sent = {id:String(Date.now()),text,mine:true,time:new Date().toLocaleTimeString("ru-RU",{hour:"2-digit",minute:"2-digit",timeZone:moscow})};
        demoMessages.get(c.chat.id).push(sent);
      } else sent = (await api("send",{chat:c.chat.id,text})).sent;
      if (conversation !== c) return;
      if (!photo) input.value = "";
      c.sendFailed = false;
      errorAt("chat-error");
      c.messages.set(sent.id,sent);
      const row = chats.find(chat => chat.id === c.chat.id) || c.chat;
      if (!row.last_message_id || !sent.id || BigInt(sent.id) >= BigInt(row.last_message_id)) {
        const preview = {text:photo ? "Изображение" : text, unread:false,
          time:demo ? sent.time : sent.inbox_time ?? null};
        if (/^[1-9]\d*$/.test(sent.id)) preview.last_message_id = sent.id;
        Object.assign(c.chat, preview);
        if (row !== c.chat) Object.assign(row, preview);
      }
      drawChats();
      displayMessages(c,true);
    } catch(e) {
      if (conversation === c) { c.sendFailed = true; errorAt("chat-error",e.message); }
    } finally {
      c.sending = false;
      fields.forEach(node => node.disabled = false);
    }
  }

  async function loadList(silent = false) {
    if (!["chats","plugins"].includes(visiblePage)) return;
    const isChat = visiblePage === "chats";
    const list = byId(isChat ? "chat-list" : "plugin-list");
    const version = ++listVersion;
    if (!data.account) {
      list.setAttribute("aria-busy", "false");
      const title = dataMessage([], "Подключите FunPay.");
      return list.replaceChildren(isChat ? chatState("empty", title) : element("p","empty",title));
    }
    if (!silent) {
      list.setAttribute("aria-busy", "true");
      list.replaceChildren(isChat ? chatState("loading", "Загружаем диалоги…") : element("p","empty","Загрузка…"));
    }
    try {
      const result = demo ? {chats,plugins} : await api(visiblePage);
      if (version !== listVersion) return;
      if (isChat) { chats = result.chats; drawChats(); }
      else { plugins = result.plugins; drawPlugins(); }
    } catch(e) {
      if (version === listVersion && !silent)
        list.replaceChildren(isChat ? chatState("error", "Диалоги недоступны", e.message, () => loadList())
          : element("p","empty",e.message));
    } finally {
      if (version === listVersion) list.setAttribute("aria-busy", "false");
    }
  }

  function setup() {
    if (demo) {
      chats = ["FrostFox","arcadia","wintercat","redfall"].map((name,i) => {
        const text = ["Добрый вечер! Товар в наличии?","Спасибо, всё получил!","Когда будет пополнение?","Заказ оплатил"][i];
        const messages = [{id:"1",text,author:name,time:"14:05"}];
        if (i === 0) {
          messages.unshift({id:"0",image:"/miniapp/brand.svg",author:name,time:"14:04"});
          messages.push({id:"2",author:"FunPay",text:"Покупатель оставил отзыв о заказе.",time:"14:18",
            deal:{id:"DEMO387",price:1090,currency:"RUB",
              review:{rating:5,comment:"Быстро ответили, заказ получил. Спасибо!",reply:"Спасибо за отзыв! Рады помочь."}}});
        }
        demoMessages.set(String(i), messages);
        return {id:String(i),name,text,unread:i%2===0,time:i === 0 ? "14:18" : "14:05"};
      });
      plugins = ["AI Assistant","AutoSmm","Status Plugin","AutoLotsPlugin"].map((name,i) => ({
        uuid:String(i),name,settings:true,installed:i<3,enabled:i<2,version:["1.0.1","1.3.0","1.0.0","1.0.0"][i],
        description:["Помощник покупателям выбранных лотов","Автоматические SMM-заказы","Ответ на команду #status","Массовое управление лотами"][i]
      }));
    }
    byId("access-invite").onclick = openInviteComposer;
    byId("access-active-tab").onclick = () => { accessTab = "active"; drawAccess(); };
    byId("access-invited-tab").onclick = () => { accessTab = "invited"; drawAccess(); };
    byId("team-member-names").onclick = () => { accessTab = "active"; };
    byId("invite-sheet-close").onclick = () => inviteSheet.close();
    inviteSheet.onclose = () => inviteBody.replaceChildren();
    byId("shared-raise").onclick = async () => {
      if (!guest || !can("raise_lots") || !confirm("Поднять лоты в аккаунте «" + data.account.name + "»?")) return;
      try { showNotice((await api("raise", {confirm:true})).message); } catch (e) { showNotice(e.message); }
    };
    document.querySelectorAll("[data-tool]").forEach(node => node.onclick = node.dataset.tool === "statistics" ? showStats : () => openPanel(node.textContent.trim(),{tool:node.dataset.tool}));
    document.querySelectorAll('a[href^="#"]').forEach(link => link.addEventListener("click", event => {
      if (link.hash.slice(1) === visiblePage) { event.preventDefault(); scrollTo(0,0); }
    }));
    byId("more-orders").onclick = () => {
      if (orderFilter === "confirmation" && !guest) {
        return confirmationList.cursor ? loadConfirmations(true) : loadConfirmations(false,true);
      }
      return loadMore().catch(e => showNotice(e.message));
    };
    byId("team-orders-refresh").onclick = () => void loadTeamOrders(true);
    bindFilter("team-orders-filters", value => { teamOrders.filter = value; drawOrders(); });
    byId("team-order-close").onclick = () => teamEditor.close();
    teamEditor.onclose = () => {
      teamEdit = null;
      byId("team-order-assignee").disabled = false;
    };
    byId("team-order-assignee").onchange = () => updateTeamEdit(true);
    byId("team-order-paid").onchange = () => updateTeamEdit();
    byId("team-order-form").onsubmit = saveTeamOrder;
    byId("confirmation-close").onclick = () => confirmationSheet.close();
    confirmationSheet.onclose = () => confirmationBody.replaceChildren();
    byId("panel-close").onclick = () => panel.close();
    panel.onclose = async () => {
      panelVersion++;
      byId("panel-content").replaceChildren();
      if (guest || demo || !data.account || visiblePage !== "bot") return;
      try {
        settingsVersion++;
        data.settings = (await api("settings")).settings;
        drawSettings("settings-list", automate);
        drawSettings("notifications-list", notifications);
      } catch(e) { showNotice(e.message); }
    };
    byId("open-own-profile").onclick = () => publicProfiles.open({name:data.account?.name});
    byId("thread-close").onclick = () => thread.close();
    thread.onclose = () => {
      if (quickSheet.open) quickSheet.close();
      conversation = null; byId("messages").replaceChildren();
    };
    byId("quick-open").onclick = openQuickReplies;
    byId("quick-close").onclick = () => quickSheet.close();
    quickSheet.onclose = () => { quickConversation=null; quickBody.replaceChildren(); };
    window.visualViewport?.addEventListener("resize", syncChatViewport);
    window.visualViewport?.addEventListener("scroll", syncChatViewport);
    window.addEventListener("resize", syncChatViewport);
    thread.addEventListener("close", () => {
      byId("older").disabled = false;
      byId("older").textContent = "Ранние сообщения";
    });
    byId("older").onclick = () => historyPage(conversation,true);
    byId("attach").onclick = () => byId("photo").click();
    byId("photo").onchange = e => {
      const file = e.target.files[0];
      if (file && confirm("Отправить фото в чат с " + conversation.chat.name + "?")) sendReply(file);
      e.target.value = "";
    };
    byId("compose").onsubmit = e => { e.preventDefault(); sendReply(); };
    byId("chat-search").oninput = drawChats;
    bindFilter("chat-filters", v => { chatFilter = v; drawChats(); });
    bindFilter("plugin-filters", v => { pluginFilter = v; drawPlugins(); });
    byId("plugin-search").oninput = drawPlugins;
    byId("accounts").onchange = async e => {
      const select = e.target;
      select.disabled = true;
      try {
        await api("switch",{target:select.value});
        resetPrivate();
        location.reload();
      } catch(err) { showNotice(err.message); select.value = data.account?.key || ""; }
      finally { select.disabled = false; }
    };
    setInterval(() => {
      if (document.hidden || pending || demo || !data.account) return;
      if (conversation) historyPage(conversation);
      else if (visiblePage === "chats") loadList(true);
      else if (guest) api("snapshot?fast=1").catch(e => showNotice(e.message));
    }, 12000);
  }

  function render() {
    const account = data.account;
    document.body.dataset.state = data.state;
    byId("access-control").hidden = guest || !account;
    if (visiblePage === "access") void loadAccess();
    if (guest) {
      byId("guest-label").hidden = false;
      byId("guest-label").textContent = "Общий доступ" + (account ? " · " + account.name : "");
      const allowedPages = {overview:true, orders:can("orders"), lots:can("lots"),
                            chats:can("chats"), plugins:false, bot:false, access:false};
      for (const anchor of document.querySelectorAll('a[href^="#"]')) {
        const page = anchor.getAttribute("href").slice(1);
        if (Object.hasOwn(allowedPages,page)) anchor.hidden = !allowedPages[page];
      }
      for (const node of document.querySelectorAll("[data-tool]")) {
        node.hidden = !((node.dataset.tool === "statistics" && can("orders"))
          || (node.dataset.tool === "fp_lot_create" && can("publish_lots")));
      }
      byId("metric-balance").closest("article").hidden = !can("balance");
      byId("metric-orders").closest("article").hidden = !can("orders");
      byId("metric-lots").closest("article").hidden = !can("lots");
      byId("activity-count").closest("article").hidden = !can("orders");
      const recent = byId("recent-orders").closest("article");
      if (recent) recent.hidden = !can("orders");
      byId("compose").hidden = !can("reply");
      byId("shared-raise").hidden = !can("raise_lots");
      navigate();
    }
    byId("demo-label").hidden = !demo;
    byId("side-status").textContent = statuses[data.state];
    byId("hero-account").textContent = account?.name || "FunPay";
    const heroCopy = account ? new Intl.DateTimeFormat("ru-RU", { timeZone: moscow, day:"numeric", month:"long", year:"numeric" }).format(new Date()) : statuses[data.state];
    byId("hero-copy").textContent = heroCopy;
    byId("avatar").textContent = Array.from(account?.name || data.user?.name || "F")[0].toUpperCase();
    byId("metric-balance").textContent = money(account?.balance, account?.currency);
    byId("metric-orders").textContent = account?.active_sales == null ? "—" : formatNumber.format(account.active_sales);
    byId("metric-lots").textContent = account && Array.isArray(data.lots) ? formatNumber.format(data.lots.length) : "—";
    byId("profile-name").textContent = account?.name || "FunPay";
    byId("profile-status").textContent = statuses[data.state];
    const profileLink = guest ? "" : publicLink("profile", account?.id);
    const profileLaunch = byId("open-own-profile");
    const profileReady = Boolean(!guest && account && (demo || data.state === "connected"));
    profileLaunch.hidden = guest;
    profileLaunch.disabled = !profileReady;
    byId("own-profile-caption").textContent = profileReady ? "Отзывы, рейтинг и предложения"
      : data.state === "loading" ? "Проверяем подключение…"
      : data.state === "unlinked" ? "Сначала привяжите FunPay в боте"
      : data.state === "disconnected" ? "Восстановите подключение в боте"
      : "Откройте кабинет через Telegram-бота";
    const websiteProfile = byId("profile-link");
    websiteProfile.hidden = !profileLink;
    if (profileLink) websiteProfile.href = profileLink;
    else websiteProfile.removeAttribute("href");
    byId("return-to-bot").hidden = !telegram?.initData || demo;

    const select = byId("accounts");
    select.hidden = !(data.accounts?.length > 1);
    select.replaceChildren(...(data.accounts || []).map(a => new Option(a.name, a.key, false, a.key === account?.key)));
    drawActivity();
    renderRows(byId("recent-orders"), (data.orders || []).slice(0, 4), orderRow, dataMessage(data.orders, "Пока нет заказов"));
    drawOrders();
    if (visiblePage === "orders" && teamEnabled() && teamOrders.key !== account?.key) void loadTeamOrders();
    drawLots();
    drawSettings("settings-list", automate);
    drawSettings("notifications-list", notifications);
  }

  function demoData() {
    const recent = (days, hour) => {
      const date = new Date();
      date.setUTCHours(hour, 12, 0, 0);
      date.setUTCDate(date.getUTCDate() - days);
      return date.toISOString();
    };
    const catalog = [
      ["Пополнение Steam · 1 000 ₽", "Steam", "Пополнение", 1090, 15, true],
      ["Подарочный код · 500 ₽", "Steam", "Подарочные карты", 560, 8, true],
      ["Discord Nitro · 1 месяц", "Discord", "Подписки", 890, 5, false],
      ["Xbox Game Pass · 1 месяц", "Xbox", "Подписки", 1290, 3, false],
      ["Подарочный код · 1 000 ₽", "PlayStation", "Подарочные карты", 1160, 7, true],
      ["Пополнение Steam · 2 000 ₽", "Steam", "Пополнение", 2180, 9, false],
    ];
    const purchases = [
      [0, "pixelwave", "paid"], [2, "northline", "closed"], [1, "mirafox", "closed"],
      [3, "duskfall", "paid"], [4, "orion", "closed"], [5, "polar", "paid"],
      [2, "stonekey", "closed"], [0, "arcadia", "paid"], [1, "bluefall", "refunded"],
      [2, "netfox", "closed"], [4, "northstar", "closed"], [0, "sunpeak", "closed"],
      [3, "mirafox", "closed"], [1, "redfall", "closed"], [5, "pixelwave", "closed"],
    ];
    const days = [0, 0, 0, 0, 1, 1, 2, 2, 2, 3, 4, 4, 5, 6, 6];
    return {
      state: "demo",
      account: { id: "200", key: "demo", name: "EmeraldShop", balance: 24860, currency: "RUB", active_sales: 4 },
      orders: purchases.map(([product, buyer, status], index) => ({
        id: "FP" + (94219 - index), title: catalog[product][0], buyer, status,
        category: catalog[product][1], price: catalog[product][3], currency: "RUB",
        date: recent(days[index], 9 - index % 4),
      })),
      lots: catalog.map(([title, category, section, price, amount, auto], index) => ({
        id: String(8000 + index), title, category, section, price, amount, auto, currency: "RUB", kind: "common",
      })),
      settings: {
        ...Object.fromEntries([...automate,...notifications].map(([key]) => [key,false])),
        auto_delivery_enabled: true, autoreply_enabled: true, auto_raise_enabled: false,
        keep_online_enabled: true, notify_new_orders: true, notify_messages: false, notify_delivery: true,
      },
    };
  }

  function showNotice(message) {
    byId("notice").hidden = !message;
    byId("notice").textContent = message;
  }

  async function refresh() {
    if (fetching) return;
    if (visiblePage === "orders" && !guest && orderFilter === "confirmation" && data.account) return loadConfirmations(false,true);
    if (visiblePage === "access" && data.account) return loadAccess(true);
    if (demo) {
      if (!data.account) data = demoData();
      render();
      loadList();
      byId("feedback").textContent = "Демо-данные обновлены.";
      return;
    }
    if (!telegram?.initData) {
      data = { state: "unavailable", account: null, orders: null, lots: null, settings: {} };
      render();
      showNotice("Откройте кабинет через меню Telegram-бота. Для просмотра в браузере добавьте ?demo=1.");
      return;
    }
    const refreshButton = byId("refresh");
    fetching = true;
    refreshButton.disabled = true;
    refreshButton.setAttribute("aria-busy", "true");
    showNotice("");
    try {
      if (!data.account) {
        data = await api("snapshot?fast=1");
        render();
        loadList();
      } else if (!guest && ["chats","plugins"].includes(visiblePage)) {
        await loadList();
        return;
      }
      if (!data.account) return;
      const version = settingsVersion;
      const accountKey = data.account.key;
      const results = await Promise.allSettled(["orders","lots"].filter(can).map(async part => {
        const snapshot = await api("snapshot?part=" + part);
        if (snapshot.account?.key !== accountKey || data.account?.key !== accountKey) {
          resetPrivate();
          data = { state:"unavailable", settings:{}, orders:null, lots:null };
          throw Error("Аккаунт изменился. Обновите кабинет.");
        }
        if (!Array.isArray(snapshot[part])) throw Error(part === "orders" ? "Продажи недоступны" : "Лоты недоступны");
        data.account = snapshot.account;
        if (version === settingsVersion) data.settings = snapshot.settings;
        data[part] = snapshot[part];
        if (part === "orders") {
          data.next_cursor = snapshot.next_cursor;
          data.has_more_orders = snapshot.has_more_orders;
          data.orders_skipped = snapshot.orders_skipped;
          if (panel.open && byId("panel-title").textContent === "Статистика продаж") showStats();
        }
        render();
      }));
      fetching = false;
      render();
      if (guest && visiblePage === "chats" && can("chats")) await loadList();
      const errors = results.filter(r => r.status === "rejected").map(r => r.reason.message);
      if (errors.length) showNotice([...new Set(errors)].join(" · ") + ". Повторите обновление.");
      else byId("feedback").textContent = "Данные обновлены.";
      if (panel.open && !data.orders && byId("panel-title").textContent === "Статистика продаж") showStats();
    } catch (e) {
      if (data.state === "loading") {
        data = { state: "unavailable", account: null, orders: null, lots: null, settings: {} };
        render();
      }
      showNotice(e.message);
    } finally {
      fetching = false;
      if (data.account && (data.orders === null || data.lots === null)) render();
      refreshButton.disabled = false;
      refreshButton.removeAttribute("aria-busy");
    }
  }

  function navigate() {
    const hash = location.hash.slice(1);
    const permitted = !guest || hash === "overview" || (["orders","lots","chats"].includes(hash) && can(hash));
    const page = Object.hasOwn(pageTitles, hash) && permitted ? hash : "overview";
    if (visiblePage === page) return;
    listVersion++;
    visiblePage = page;
    if (thread.open) thread.close();
    if (panel.open) panel.close();
    if (inviteSheet.open) inviteSheet.close();
    if (confirmationSheet.open) confirmationSheet.close();
    if (teamEditor.open) teamEditor.close();
    if (page === "orders") void loadTeamOrders(true);
    loadList();
    if (page === "access") void loadAccess(true);
    else if (!accessRename?.busy) accessRename = null;
    for (const id of Object.keys(pageTitles)) byId(id).hidden = id !== page;
    for (const link of document.querySelectorAll("[data-nav]")) {
      if (link.dataset.nav === (page === "access" ? "bot" : page)) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
    byId("crumb").textContent = pageTitles[page];
    document.title = "FunPay · " + pageTitles[page];
    scrollTo(0, 0);
  }

  function bindFilter(id, onChange) {
    const filters = byId(id);
    filters.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-filter]");
      if (!button) return;
      for (const item of filters.querySelectorAll("button")) item.setAttribute("aria-pressed", String(item === button));
      onChange(button.dataset.filter);
    });
  }

  window.addEventListener("hashchange", navigate);
  byId("order-search").addEventListener("input", drawOrders);
  byId("lot-search").addEventListener("input", drawLots);
  bindFilter("order-filters", (value) => {
    if (guest && value === "confirmation") return;
    orderFilter = value; drawOrders();
    if (value === "confirmation") void loadConfirmations(false,true);
  });
  bindFilter("lot-filters", (value) => { lotFilter = value; drawLots(); });
  byId("refresh").addEventListener("click", refresh);
  byId("return-to-bot").addEventListener("click", () => telegram?.close());
  if (telegram?.initData && !demo) {
    telegram.ready();
    telegram.expand();
    telegram.setHeaderColor("#0b1019");
    telegram.setBackgroundColor("#0b1019");
  }
  setup();
  navigate();
  render();
  refresh();
})();
