(() => {
  "use strict";

  const byId = (id) => document.getElementById(id);
  const telegram = window.Telegram?.WebApp;
  const demo = document.documentElement.dataset.mode === "demo"
    || new URLSearchParams(location.search).get("demo") === "1";
  const pageTitles = { overview: "Обзор", orders: "Заказы", lots: "Лоты", bot: "Бот" };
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
  ];
  const notifications = [
    ["notify_new_orders", "Новые заказы", "bag"],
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
  let orderFilter = "all";
  let lotFilter = "all";
  let visiblePage = "";
  let fetching = false;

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
      ["Оплата", money(item.price, item.currency)], ["Дата", dateLabel(item.date, formatDate)],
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
    detail.replaceChildren(tile(isOrder ? "bag" : "box", isOrder ? "violet" : "blue"), heading, description);
    const url = publicLink(kind, item.id, item.kind);
    if (url) {
      const link = element("a", "button button-primary", "Открыть на FunPay");
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.append(icon("up"));
      detail.append(link);
    }
    if (!byId("detail").open) byId("detail").showModal();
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
    button.append(tile("bag", order.status === "paid" ? "amber" : "violet"), main, side);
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
    byId("activity-caption").textContent = partial ? "7 дней · по загруженным заказам" : "Заказы за 7 дней";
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

  function drawOrders() {
    const orders = (data.orders || []).filter(orderMatches);
    renderRows(byId("orders-list"), orders, orderRow, dataMessage(data.orders, "Заказы не найдены"));
    byId("order-subtitle").textContent = data.has_more_orders ? "Последняя страница продаж FunPay" : "Последние продажи на FunPay";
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

  function drawSettings(id, fields) {
    const known = fields.filter(([key]) => Object.hasOwn(data.settings, key));
    renderRows(byId(id), known, ([key, title, symbol]) => {
      const enabled = data.settings[key];
      const row = element("div", "setting-row");
      row.append(tile(symbol, "blue"), element("strong", "row-title", title),
        element("span", "status " + (enabled ? "on" : ""), enabled ? "Включено" : "Выключено"));
      return row;
    }, dataMessage([], "Настройки появятся после подключения."));
  }

  function render() {
    const account = data.account;
    document.body.dataset.state = data.state;
    byId("demo-label").hidden = !demo;
    byId("side-status").textContent = statuses[data.state];
    byId("hero-account").textContent = account?.name || "FunPay";
    const heroCopy = account ? "Следите за оплатой и выполнением заказов." : statuses[data.state];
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
      data = demoData();
      render();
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
      const response = await fetch("/miniapp/api/snapshot", {
        method: "POST",
        headers: { Authorization: "tma " + telegram.initData },
        credentials: "omit",
        cache: "no-store",
      });
      if (response.status === 401 || response.status === 409) {
        if (byId("detail").open) byId("detail").close();
        data = { state: "unavailable", account: null, orders: null, lots: null, settings: {} };
        render();
        showNotice(response.status === 401
          ? "Сессия истекла. Закройте мини-апп и откройте его снова из меню бота."
          : "Аккаунт FunPay изменился. Обновите данные.");
        return;
      }
      if (!response.ok) throw new Error("Сервер недоступен");
      data = await response.json();
      render();
      byId("feedback").textContent = "Данные обновлены.";
    } catch {
      if (data.state === "loading") {
        data = { state: "unavailable", account: null, orders: null, lots: null, settings: {} };
        render();
      }
      showNotice("Не удалось обновить кабинет. Попробуйте ещё раз.");
    } finally {
      fetching = false;
      refreshButton.disabled = false;
      refreshButton.removeAttribute("aria-busy");
    }
  }

  function navigate() {
    const hash = location.hash.slice(1);
    const page = Object.hasOwn(pageTitles, hash) ? hash : "overview";
    if (visiblePage === page) return;
    visiblePage = page;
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
    telegram.setHeaderColor("#0c1018");
    telegram.setBackgroundColor("#0c1018");
  }
  navigate();
  render();
  refresh();
})();
