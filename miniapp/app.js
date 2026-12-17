(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const telegram = window.Telegram?.WebApp;
  const params = new URLSearchParams(location.search);
  const guest = params.has("guest");
  const guestId = params.get("guest");
  const demo = !guest && (document.documentElement.dataset.mode === "demo" || params.get("demo") === "1");
  const pageTitles = { overview: "Обзор", orders: "Заказы", lots: "Лоты", chats: "Чаты", plugins: "Плагины", bot: "Бот" };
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

  function drawActivity() {
    const chart = byId("chart");
    const orders = data.orders;
    if (!Array.isArray(orders) || !data.account) {
      chart.replaceChildren(element("p", "chart-placeholder", data.state === "loading" ? "Загрузка…" : "Данные недоступны"));
      byId("activity-count").textContent = "—";
      return;
    }
    const now = Date.now();
    const days = Array.from({ length: 7 }, (_, index) => {
      const date = new Date(now - (6 - index) * 86400000);
      return { label: dateLabel(date), key: dayKey.format(date), count: 0 };
    });
    let partial = Boolean(data.has_more_orders);
    for (const order of orders) {
      const date = new Date(order.date);
      if (!Number.isFinite(date.getTime())) continue;
      const key = dayKey.format(date);
      if (key < days[0].key) partial = false;
      const day = days.find((item) => item.key === key);
      if (day && order.status !== "unpaid") day.count++;
    }
    const max = Math.max(1, ...days.map((day) => day.count));
    const total = days.reduce((sum, day) => sum + day.count, 0);
    byId("activity-count").textContent = formatNumber.format(total);
    byId("activity-caption").textContent = partial || data.orders_skipped ? "7 дней · по загруженным заказам" : "Заказы за 7 дней";
    chart.replaceChildren(...days.map((day) => {
      const column = element("div", "chart-day");
      column.setAttribute("role", "img");
      column.setAttribute("aria-label", day.label + " — заказов: " + day.count);
      column.title = day.label + " · " + day.count;
      const bar = element("span", "chart-bar");
      bar.style.setProperty("--bar-height", (day.count / max) * 100 + "%");
      column.append(bar, element("span", "", day.label.replace(/[.]/g, "")));
      return column;
    }));
  }

  function dataMessage(items, empty) {
    if (data.state === "loading") return "Загрузка…";
    if (items === null && fetching && data.account) return "Загрузка данных FunPay…";
    if (items === null || data.state === "unavailable") return "Данные недоступны. Попробуйте обновить.";
    if (data.state === "unlinked") return "Подключите FunPay в чате с ботом.";
    if (data.state === "disconnected") return "Переподключите FunPay в настройках аккаунта бота.";
    return empty;
  }

  function orderMatches(order) {
    const matchesStatus = orderFilter === "all" || order.status === orderFilter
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

  function drawOrders() {
    const orders = (data.orders || []).filter(orderMatches);
    renderRows(byId("orders-list"), orders, orderRow, dataMessage(data.orders, "Заказы не найдены"));
    byId("more-orders").hidden = !data.next_cursor;
    byId("more-orders").disabled = !!paging;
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
    for (const modal of [panel, thread, byId("detail")]) if (modal.open) modal.close();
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

  function showAccess() {
    if (guest || demo || !data.account) return;
    byId("panel-title").textContent = "Доступ · " + data.account.name;
    const version = ++panelVersion, content = byId("panel-content");
    if (!panel.open) panel.showModal();
    errorAt("panel-error");
    content.replaceChildren(element("p","loading","Загрузка…"));
    const picked = new Set(["orders","lots"]);
    let link = "", target = "";
    async function update(operation, args = {}) {
      errorAt("panel-error");
      const state = await api("access", {operation, ...args});
      if (!panel.open || version !== panelVersion) return;
      if (state.link) link = state.link;
      if (operation === "revoke" && link) link = "";
      draw(state);
    }
    function draw(state) {
      const form = element("div","access-card");
      form.append(element("p","menu-text","Ссылка одноразовая, действует 24 часа. Доступ закрепляется за первым Telegram-аккаунтом, который её примет, и действует, пока вы его не отзовёте."));
      const grid = element("fieldset","access-fields");
      grid.append(element("legend","","Права приглашённого"));
      const all = element("input");
      all.type = "checkbox"; all.checked = picked.size === Object.keys(state.permissions).length;
      const allLabel = element("label","access-all");
      allLabel.append(all, element("span","","Полный доступ к этому аккаунту"));
      grid.append(allLabel);
      all.onchange = () => {
        picked.clear();
        if (all.checked) for (const key of Object.keys(state.permissions)) picked.add(key);
        draw(state);
      };
      for (const [key,label] of Object.entries(state.permissions)) {
        const input = element("input");
        input.type = "checkbox"; input.checked = picked.has(key);
        const row = element("label");
        row.append(input,element("span","",label));
        grid.append(row);
        input.onchange = () => {
          if (input.checked) {
            picked.add(key);
            if (state.requires[key]) picked.add(state.requires[key]);
          } else {
            picked.delete(key);
            for (const [child,parent] of Object.entries(state.requires)) if (parent === key) picked.delete(child);
          }
          draw(state);
          grid.querySelectorAll("input")[Object.keys(state.permissions).indexOf(key) + 1]?.focus();
        };
      }
      form.append(grid, element("p","row-meta","Смена аккаунтов, ключи, плагины, общие настройки бота и выдача доступов остаются у владельца."));
      const idLabel = element("label","access-target");
      idLabel.append(element("span","","Telegram ID получателя (необязательно)"));
      const targetInput = element("input");
      targetInput.type = "text"; targetInput.inputMode = "numeric"; targetInput.maxLength = 19;
      targetInput.placeholder = "Без ID ссылку примет первый, кто её откроет";
      targetInput.value = target; targetInput.autocomplete = "off";
      targetInput.oninput = () => { target = targetInput.value.trim(); };
      idLabel.append(targetInput);
      form.append(idLabel);
      const create = button("Создать ссылку", async () => {
        if (!picked.size) return errorAt("panel-error","Отметьте хотя бы одно право доступа.");
        if (target && !/^[1-9]\d{0,18}$/.test(target)) return errorAt("panel-error","Введите числовой Telegram ID.");
        const summary = [...picked].map(p => state.permissions[p]).join(", ");
        if (!confirm("Создать приглашение к аккаунту «" + data.account.name + "»? Права: " + summary + ".")) return;
        try { await update("create",{permissions:[...picked],target}); }
        catch(e) { errorAt("panel-error",e.message); }
      },"button button-primary");
      form.append(create);
      if (link) {
        const field = element("input","");
        field.type = "url"; field.readOnly = true; field.value = link;
        field.setAttribute("aria-label","Одноразовая ссылка");
        form.append(field, button("Скопировать ссылку",async () => {
          try { await navigator.clipboard.writeText(link); }
          catch { field.focus(); field.select(); return; }
          byId("feedback").textContent = "Ссылка скопирована.";
        }));
      }
      const list = element("div","access-card");
      list.append(element("strong","","Действующие доступы"));
      if (!state.access.length) list.append(element("p","row-meta","Ещё никого не пригласили."));
      for (const entry of state.access) {
        const row = element("div","access-row");
        row.append(element("strong","",entry.guest ? "Telegram ID " + entry.guest : "Ожидает принятия" + (entry.target ? " · ID " + entry.target : "") + " · до " + dateLabel(entry.expires, formatDate)),
                   element("p","row-meta",entry.permissions.map(p => state.permissions[p]).join(", ")),
                   button("Отозвать",async () => {
                     if (!confirm("Отозвать это приглашение или доступ?")) return;
                     try { await update("revoke",{id:entry.id}); } catch(e) { errorAt("panel-error",e.message); }
                   },"remove"));
        list.append(row);
      }
      content.replaceChildren(form,list);
    }
    update("list").catch(e => {
      if (version === panelVersion) { content.replaceChildren(); errorAt("panel-error",e.message); }
    });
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
            for (const item of row) group.append(button(item.label, () => step({step:result.step, button:item.id})));
            content.append(group);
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
          const input = element(secret || result.input_kind === "lot_search" ? "input" : "textarea");
          if (result.input_kind === "lot_search") input.type = "search";
          if (secret) input.type = "password";
          if (stock) input.classList.add("private-plugin-input");
          input.maxLength = 12000;
          input.autocomplete = secret ? "new-password" : "off";
          input.autocapitalize = "none";
          input.spellcheck = false;
          input.required = true;
          input.placeholder = result.input_kind === "lot_search" ? "Найти игру или сервис"
            : secret ? "Введите секретное значение" : stock ? "Добавьте позиции, по одной на строку" : "Введите значение";
          input.setAttribute("aria-label", input.placeholder);
          const submit = element("button","button button-primary",result.input_kind === "lot_search" ? "Найти" : "Продолжить");
          form.append(input, submit);
          form.onsubmit = e => { e.preventDefault(); if (input.value.trim()) step({step:result.step,text:input.value}); };
          if (result.input_kind === "lot_search") content.prepend(form);
          else content.append(form);
        }
        if (!content.childElementCount) content.append(element("p","menu-text","Ответ не получен. Проверьте состояние в боте."));
        if (start.tool === "plugin") {
          const nav = element("div","plugin-settings-nav");
          nav.append(element("strong","","Настройки плагина"), button("В начало", () => {
            if (!panel.hasAttribute("aria-busy")) openPanel(title, start);
          }));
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

  function drawChats() {
    const q = byId("chat-search").value.toLowerCase().trim();
    const filtered = chats.filter(c => (chatFilter === "all" || c.unread) && (c.name + " " + c.text).toLowerCase().includes(q));
    byId("chat-count").textContent = "Диалогов " + chats.length + " · Непрочитанных " + chats.filter(c => c.unread).length;
    renderRows(byId("chat-list"), filtered, chat => {
      const node = button("", () => openChat(chat), "order-row chat-row");
      const summary = element("span");
      summary.append(element("strong","row-title",chat.name),element("span","row-meta",chat.text));
      node.append(avatar(chat.name, chat.avatar),summary);
      if (chat.unread) node.append(element("span","status on","Новое"));
      else node.append(icon("arrow"));
      return node;
    }, dataMessage([], "Нет подходящих диалогов."));
  }

  function openChat(chat) {
    const c = conversation = { chat, messages:new Map(), loading:false, sending:false };
    byId("thread-name").replaceChildren(avatar(chat.name, chat.avatar), element("span", "", chat.name));
    byId("reply").value = "";
    byId("photo").value = "";
    byId("older").hidden = true;
    byId("messages").replaceChildren(element("p","empty","Загрузка…"));
    errorAt("chat-error");
    thread.showModal();
    return historyPage(c);
  }

  function displayMessages(c, stick, older = false) {
    const list = byId("timeline"), oldHeight = list.scrollHeight;
    const messages = [...c.messages.values()].sort((a,b) => Number(a.id) - Number(b.id));
    renderRows(byId("messages"),messages,m => {
      const bubble = element("div","bubble" + (m.mine ? " mine" : ""));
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
    }, "Сообщений пока нет.");
    if (older) list.scrollTop += list.scrollHeight - oldHeight;
    else if (stick) list.scrollTop = list.scrollHeight;
  }

  async function historyPage(c, older = false) {
    if (!c || c.loading || c.sending) return;
    c.loading = true;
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
        byId("thread-name").replaceChildren(avatar(c.chat.name, result.avatar), element("span", "", c.chat.name));
        drawChats();
      }
      const list = byId("timeline");
      const stick = !c.messages.size || list.scrollHeight - list.scrollTop - list.clientHeight < 60;
      if (!c.messages.size || older) byId("older").hidden = demo || !messages.length;
      messages.forEach(m => {
        if (!m.time) m.time = c.messages.get(m.id)?.time;
        if (!m.deal) m.deal = c.messages.get(m.id)?.deal;
        c.messages.set(m.id,m);
      });
      displayMessages(c,stick,older);
      if (!c.sendFailed) errorAt("chat-error");
    } catch (e) {
      if (conversation === c) {
        if (!c.messages.size) byId("messages").replaceChildren();
        errorAt("chat-error",e.message);
      }
    } finally { c.loading = false; }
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
      c.chat.text = photo ? "Изображение" : text;
      c.chat.unread = false;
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
    if (!data.account) return list.replaceChildren(element("p","empty",dataMessage([],"Подключите FunPay.")));
    if (!silent) list.replaceChildren(element("p","empty","Загрузка…"));
    try {
      const result = demo ? {chats,plugins} : await api(visiblePage);
      if (version !== listVersion) return;
      if (isChat) { chats = result.chats; drawChats(); }
      else { plugins = result.plugins; drawPlugins(); }
    } catch(e) {
      if (version === listVersion && !silent) list.replaceChildren(element("p","empty",e.message));
    }
  }

  function setup() {
    if (demo) {
      chats = ["FrostFox","arcadia","wintercat","redfall"].map((name,i) => {
        const text = ["Добрый вечер! Товар в наличии?","Спасибо, всё получил!","Когда будет пополнение?","Заказ оплатил"][i];
        const messages = [{id:"1",text,author:name,time:"14:05"}];
        if (i === 0) messages.unshift({id:"0",image:"/miniapp/brand.svg",author:name,time:"14:04"});
        demoMessages.set(String(i), messages);
        return {id:String(i),name,text,unread:i%2===0};
      });
      plugins = ["AI Assistant","AutoSmm","Status Plugin","AutoLotsPlugin"].map((name,i) => ({
        uuid:String(i),name,settings:true,installed:i<3,enabled:i<2,version:["1.0.1","1.3.0","1.0.0","1.0.0"][i],
        description:["Помощник покупателям выбранных лотов","Автоматические SMM-заказы","Ответ на команду #status","Массовое управление лотами"][i]
      }));
    }
    byId("access-control").onclick = showAccess;
    byId("shared-raise").onclick = async () => {
      if (!guest || !can("raise_lots") || !confirm("Поднять лоты в аккаунте «" + data.account.name + "»?")) return;
      try { showNotice((await api("raise", {confirm:true})).message); } catch (e) { showNotice(e.message); }
    };
    document.querySelectorAll("[data-tool]").forEach(node => node.onclick = node.dataset.tool === "statistics" ? showStats : () => openPanel(node.textContent.trim(),{tool:node.dataset.tool}));
    document.querySelectorAll('a[href^="#"]').forEach(link => link.addEventListener("click", event => {
      if (link.hash.slice(1) === visiblePage) { event.preventDefault(); scrollTo(0,0); }
    }));
    byId("more-orders").onclick = () => loadMore().catch(e => showNotice(e.message));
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
    byId("thread-close").onclick = () => thread.close();
    thread.onclose = () => { conversation = null; byId("messages").replaceChildren(); };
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
    byId("access-control").hidden = guest || demo || !account;
    if (guest) {
      byId("guest-label").hidden = false;
      byId("guest-label").textContent = "Общий доступ" + (account ? " · " + account.name : "");
      const allowedPages = {overview:true, orders:can("orders"), lots:can("lots"),
                            chats:can("chats"), plugins:false, bot:false};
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
    const profileLink = publicLink("profile", account?.id);
    byId("profile-link").hidden = !profileLink;
    if (profileLink) byId("profile-link").href = profileLink;
    byId("return-to-bot").hidden = !telegram?.initData || demo;

    const select = byId("accounts");
    select.hidden = !(data.accounts?.length > 1);
    select.replaceChildren(...(data.accounts || []).map(a => new Option(a.name, a.key, false, a.key === account?.key)));
    drawActivity();
    renderRows(byId("recent-orders"), (data.orders || []).slice(0, 4), orderRow, dataMessage(data.orders, "Пока нет заказов"));
    drawOrders();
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
      account: { id: "200", name: "EmeraldShop", balance: 24860, currency: "RUB", active_sales: 4 },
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
    loadList();
    for (const id of Object.keys(pageTitles)) byId(id).hidden = id !== page;
    for (const link of document.querySelectorAll("[data-nav]")) {
      if (link.dataset.nav === page) link.setAttribute("aria-current", "page");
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
  bindFilter("order-filters", (value) => { orderFilter = value; drawOrders(); });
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
