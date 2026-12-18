(() => {
  "use strict";

  function mount({byId, element, avatar, icon, api, demo}) {
    const view = byId("public-profile");
    const content = byId("public-profile-content");
    const title = byId("public-profile-title");
    let active = null;
    const label = n => new Intl.NumberFormat("ru-RU").format(n);

    function link(url, name, css, kind) {
      if (typeof url !== "string") return null;
      const pattern = kind === "profile" ? /^https:\/\/funpay\.com\/users\/[1-9]\d{0,18}\/$/
        : /^https:\/\/funpay\.com\/(?:lots|chips)\/(?:offer\?id=[1-9]\d{0,18}|[1-9]\d{0,18}\/)$/;
      if (!pattern.test(url)) return null;
      const node = element("a", css, name);
      node.href = url;
      node.target = "_blank";
      node.rel = "noopener noreferrer";
      return node;
    }

    function button(name, css, fn) {
      const node = element("button", css, name);
      node.type = "button";
      node.addEventListener("click", fn);
      return node;
    }

    function sample(name, photo, chat) {
      return {
        id:"", name, avatar:photo, status:"Онлайн", registration:"На FunPay с 2022 года",
        rating:4.9, review_count:2, breakdown:{5:100}, badges:[],
        lot_count:2, lots:[
          {title:"Пополнение Steam · 1 000 ₽", category:"Steam", price:"1 090 ₽", amount:"15"},
          {title:"Discord Nitro · 1 месяц", category:"Подписки", price:"490 ₽", amount:"8"}
        ],
        reviews:[
          {rating:5,date:"Сегодня",details:"Steam, 1 090 ₽",text:"Всё быстро, спасибо!",reply:"Спасибо за заказ!"},
          {rating:5,date:"В этом месяце",details:"Подписки, 490 ₽",text:"Получил, всё работает."}
        ]
      };
    }

    function fallback(state, text, retry) {
      const empty = element("div", "public-profile-state");
      empty.append(element("p", "", text));
      if (retry) empty.append(button("Повторить", "button button-secondary", () => void load(state)));
      content.replaceChildren(empty);
    }

    function reviewCard(review) {
      const item = element("article", "public-review");
      const head = element("div", "public-review-head");
      if (Number.isInteger(review.rating) && review.rating >= 1 && review.rating <= 5) {
        const stars = element("span", "public-review-stars", "★".repeat(review.rating) + "☆".repeat(5 - review.rating));
        stars.setAttribute("role", "img");
        stars.setAttribute("aria-label", `Оценка ${review.rating} из 5`);
        head.append(stars);
      }
      if (review.date) head.append(element("span", "public-profile-muted", review.date));
      item.append(head);
      if (review.details) item.append(element("p", "public-profile-muted", review.details));
      if (review.text) item.append(element("p", "public-review-text", review.text));
      if (review.reply) {
        const reply = element("div", "public-review-reply");
        reply.append(element("strong", "", "Ответ продавца"), element("p", "", review.reply));
        item.append(reply);
      }
      return item;
    }

    function render(state) {
      if (state !== active || !view.open) return;
      const p = state.profile;
      const profileUrl = `https://funpay.com/users/${p.id}/`;
      const hero = element("header", "public-profile-hero");
      const header = element("div", "public-profile-identity");
      const name = element("div", "public-profile-name");
      name.append(element("h3", "", p.name));
      if (p.status) name.append(element("p", "public-profile-muted", p.status));
      if (p.badges.length) {
        const badges = element("div", "public-profile-badges");
        for (const badge of p.badges) badges.append(element("span", "", badge));
        name.append(badges);
      }
      header.append(avatar(p.name, p.avatar, "public-profile-avatar"), name);
      const stats = element("div", "public-profile-stats");
      for (const [value, heading] of [
        [p.rating == null ? "—" : `${label(p.rating)} / 5`, "Рейтинг"],
        [Number.isInteger(p.review_count) ? label(p.review_count) : "—", "Отзывы"],
        [label(p.lot_count), "Предложения"]
      ]) {
        const cell = element("div");
        cell.append(element("strong", "", value), element("span", "public-profile-muted", heading));
        stats.append(cell);
      }
      hero.append(header, stats);
      if (p.registration) {
        const registered = element("div", "public-profile-since");
        registered.append(icon("trend"), element("span", "", p.registration));
        hero.append(registered);
      }
      const site = link(profileUrl, "Открыть на FunPay ↗", "button button-secondary public-profile-site", "profile");
      if (site) hero.append(site);

      const controls = element("div", "public-profile-picker");
      controls.setAttribute("role", "group");
      controls.setAttribute("aria-label", "Раздел профиля");
      for (const [tab, text] of [["lots", "Предложения"], ["reviews", "Отзывы"]]) {
        const tabButton = button(text, "", () => {
          state.tab = tab;
          render(state);
          content.querySelector(".public-profile-picker [aria-pressed=true]")?.focus({preventScroll:true});
        });
        tabButton.setAttribute("aria-pressed", String(state.tab === tab));
        controls.append(tabButton);
      }

      const rows = element("section", "public-profile-rows");
      rows.setAttribute("aria-label", state.tab === "lots" ? "Предложения" : "Отзывы");
      if (state.tab === "lots") {
        if (!p.lots.length) rows.append(element("p", "public-profile-state", "Нет публичных предложений"));
        let previous = "";
        for (const lot of p.lots) {
          if (previous !== lot.category && lot.category) rows.append(element("h4", "", lot.category));
          previous = lot.category;
          const item = link(lot.url, "", "public-offer", "offer") || element("div", "public-offer");
          const text = element("div");
          text.append(element("strong", "", lot.title));
          if (lot.amount) text.append(element("span", "public-profile-muted", "В наличии: " + lot.amount));
          item.append(text, element("span", "public-offer-price", lot.price || "—"));
          rows.append(item);
        }
        if (p.lot_count > p.lots.length && site) {
          rows.append(link(profileUrl, "Все предложения на FunPay ↗", "button button-secondary", "profile"));
        }
      } else {
        if (Object.keys(p.breakdown).length) {
          const rating = element("div", "public-profile-breakdown");
          rating.setAttribute("aria-label", "Распределение оценок");
          for (let stars=5; stars>0; stars--) {
            const row = element("div");
            const progress = element("progress");
            progress.max = 100;
            progress.value = Number.isFinite(p.breakdown[stars]) ? p.breakdown[stars] : 0;
            progress.setAttribute("aria-label", `${stars} звёзд`);
            row.append(element("span", "", `${stars} ★`), progress);
            rating.append(row);
          }
          rows.append(rating);
        }
        if (!p.reviews.length) rows.append(element("p", "public-profile-state", "Нет публичных отзывов"));
        for (const review of p.reviews) rows.append(reviewCard(review));
        if (state.pageError) {
          const error = element("p", "public-profile-state", state.pageError);
          error.setAttribute("role", "alert");
          rows.append(error);
        }
        if (p.next_cursor) {
          const more = button(state.paging ? "Загрузка…" : "Ещё отзывы", "button button-secondary public-reviews-more", async () => {
            if (state.paging) return;
            state.paging = true;
            more.disabled = true;
            more.textContent = "Загрузка…";
            state.pageError = "";
            try {
              const page = await api("profile", {...state.payload, cursor:p.next_cursor});
              if (active !== state) return;
              p.reviews.push(...page.reviews);
              p.next_cursor = page.next_cursor;
            } catch (e) {
              state.pageError = e.message;
            } finally {
              state.paging = false;
              render(state);
            }
          });
          more.disabled = state.paging;
          rows.append(more);
        }
      }
      content.replaceChildren(hero, controls, rows);
    }

    async function load(state) {
      fallback(state, "Загружаем профиль FunPay…");
      content.setAttribute("aria-busy", "true");
      try {
        const result = demo ? {profile:sample(state.name, state.photo, state.payload.chat)}
          : await api("profile", state.payload);
        if (active !== state || !view.open) return;
        state.profile = result.profile;
        render(state);
      } catch (e) {
        if (active === state && view.open) fallback(state, e.message, true);
      } finally {
        if (active === state) content.removeAttribute("aria-busy");
      }
    }

    byId("public-profile-close").addEventListener("click", () => view.close());
    view.addEventListener("close", () => {
      if (view.open) return;
      active = null;
      content.removeAttribute("aria-busy");
      content.replaceChildren();
    });
    return {
      open({name, photo, chat} = {}) {
        if (view.open) return;
        const state = active = {name, photo, tab:chat ? "reviews" : "lots",
          payload:chat ? {chat} : {}, paging:false};
        title.textContent = chat ? "Профиль покупателя" : "Мой профиль FunPay";
        view.showModal();
        view.scrollTop = 0;
        void load(state);
      },
      close() {
        active = null;
        content.replaceChildren();
        if (view.open) view.close();
      }
    };
  }

  window.FunPayProfiles = {mount};
})();
