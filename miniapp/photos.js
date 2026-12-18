/* Chat attachment viewer. No credentials, persistent storage, proxy or uploads. */
(() => {
  "use strict";
  function remote(value) {
    if(typeof value!=="string" || !/^https:\/\//i.test(value) || /[\s\\\u0000-\u001f]/.test(value))return null;
    try {
      const u=new URL(value);
      if(u.protocol!=="https:" || u.username || u.password || (u.port && u.port!=="443") || !u.pathname.replaceAll("/",""))return null;
      if(u.hostname==="sfunpay.com")
        return /^\/s\/chat\/(?:[a-z0-9_-]+\/)*[a-z0-9_-]+\.(?:png|jpe?g|gif|webp|avif)$/i.test(u.pathname)?u.href:null;
      return ["funpay.com","funpaycdn.com","funpay.ru"].some(d=>u.hostname===d || u.hostname.endsWith("."+d))?u.href:null;
    } catch {return null;}
  }
  function mount({byId,demo}) {
    const view=byId("photo-view"), stage=byId("photo-stage"), img=byId("photo-large"),
      cap=byId("photo-caption"), hint=byId("photo-status"), original=byId("photo-original"),
      zoom=byId("photo-zoom"), title=byId("photo-view-title");
    let session=null;
    const clean = v => remote(v) || (demo && typeof v==="string" &&
      (v==="/miniapp/demo-purchase.svg" || /^data:image\/(?:jpeg|png);base64,[A-Za-z0-9+/=]+$/i.test(v)) ? v : null);
    function size(on) {
      stage.classList.toggle("zoomed",on);
      zoom.setAttribute("aria-pressed",String(on));
      zoom.textContent=on?"Вписать в экран":"Увеличить ×2";
      if(on)stage.scrollTo((stage.scrollWidth-stage.clientWidth)/2,(stage.scrollHeight-stage.clientHeight)/2);
      else stage.scrollTo(0,0);
    }
    function clear() {
      if(view.open)return;
      session=null;img.onload=img.onerror=null;img.removeAttribute("src");img.alt="";
      cap.textContent=hint.textContent="";cap.hidden=true;hint.hidden=true;
      original.removeAttribute("href");original.hidden=true;title.textContent="Фото в чате";
      zoom.disabled=true;size(false);
    }
    view.addEventListener("close",clear);
    byId("photo-view-close").onclick=()=>view.close();
    zoom.onclick=()=>{if(session && !zoom.disabled)size(!stage.classList.contains("zoomed"));};
    return {
      open({src,alternates=[],originalUrl,caption,sender}) {
        const urls=[...new Set([src,...alternates,originalUrl].map(clean).filter(Boolean))];
        if(!urls.length || view.open)return false;
        const s=session={urls}; const link=remote(originalUrl) || remote(src);
        original.hidden=!link;if(link) original.href=link;else original.removeAttribute("href");
        title.textContent=sender?"Фото · "+String(sender).slice(0,120):"Фото в чате";
        img.alt=title.textContent;
        cap.textContent=typeof caption==="string"?caption:"";cap.hidden=!cap.textContent;
        hint.textContent="Загружаем фото…";hint.hidden=false;zoom.disabled=true;size(false);
        img.hidden=false;
        function next(){
          if(session!==s || !view.open)return;
          if(s.urls.length)img.src=s.urls.shift();
          else{img.hidden=true;hint.hidden=false;hint.textContent=link?"Фото не загрузилось. Можно открыть оригинал.":"Фото не загрузилось."; }
        }
        img.onload=()=>{
          if(session!==s || !view.open)return;
          zoom.disabled=false;hint.hidden=false;hint.textContent=img.naturalWidth+" × "+img.naturalHeight+" пикс.";
        };
        img.onerror=next;
        view.showModal();next();return true;
      },
      close(){if(view.open)view.close();clear();}
    };
  }
  window.FunPayPhotos={mount,remote};
})();
