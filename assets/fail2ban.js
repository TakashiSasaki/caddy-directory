"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const ui = $("fail2ban"), refresh = $("refresh-status");
  const integer = n => Number.isSafeInteger(n) && n >= 0 && n <= 1000000;
  const fmt = n => n.toLocaleString("ja-JP");
  const percent = new Intl.NumberFormat("ja-JP", {style:"percent", maximumFractionDigits:1});
  const write = (id, text) => { $(id).textContent = text; };
  const element = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  };

  function validate(data, serverTime) {
    const s = data?.summary;
    if (data?.version !== 1 || !Number.isSafeInteger(data.checked_at) ||
        !Number.isFinite(serverTime) || serverTime - data.checked_at > 30 ||
        data.checked_at > serverTime + 3 || !s || !integer(s.unique) ||
        !integer(s.other_bans) || !integer(s.other_jails) || s.other_jails > 256 ||
        s.other_bans > s.other_jails * s.unique ||
        !s.jails || Array.isArray(s.jails) || typeof s.jails !== "object") return null;
    const rows = Object.entries(s.jails);
    if (!rows.length || rows.length > 256 || !rows.every(([key,n]) =>
      /^[a-z][a-z0-9_-]{0,63}$/.test(key) && (n === null || (integer(n) && n <= s.unique))
    )) return null;
    if (s.unique > rows.reduce((a,[,n])=>a+(n||0),s.other_bans)) return null;
    return data;
  }

  function verdict(state, text, warning="") {
    $("verdict").dataset.state = $("warning").dataset.state = state;
    write("verdict",text);
    $("warning").hidden = !warning;
    write("warning",warning);
    ui.dataset.ready = "yes";
  }

  function unavailable(disconnected) {
    const msg = disconnected ? "接続が戻ると自動で更新します。" :
      "現在の稼働状況を確認できません。しばらくしてから再度お試しください。";
    verdict("none",disconnected ? "オフライン" : "確認できません",msg);
    for (const id of ["unique","active","occupied"]) write(id,"—");
    write("total","");
    write("timestamp","最新の集計なし");
    const cell = element("td","empty","現在の件数を取得できません。");
    cell.colSpan = 4;
    const row = element("tr");
    row.append(cell);
    $("jail-list").replaceChildren(row);
  }

  function render(data) {
    const {unique,jails,other_jails:others,other_bans:extra} = data.summary;
    const rows = Object.entries(jails).sort(([a,n],[b,m]) =>
      ((m ?? -1) - (n ?? -1)) || a.localeCompare(b,"en"));
    const missing = rows.filter(([,n]) => n === null).length;
    const active = rows.length - missing + others;
    const busy = rows.filter(([,n]) => n > 0).length;
    if (others) rows.push(["その他（"+fmt(others)+"）",extra]);
    const total = rows.reduce((sum,[,n])=>sum+(n||0),0);
    if (!active) verdict("bad","要確認","稼働中の jail がありません。");
    else if (missing) verdict("warn","要確認",fmt(missing)+" 件の jail の稼働を確認できません。");
    else verdict("ok","稼働中");
    const time = new Date(data.checked_at*1000);
    write("timestamp","最終確認 "+time.toISOString().slice(11,19)+" UTC");
    write("unique",active ? fmt(unique) : "—");
    write("active",fmt(active));
    write("occupied",others > 1 && extra > 0 ? "—" : fmt(busy + (extra ? 1 : 0)));
    $("total").replaceChildren("延べ ",element("b","",active ? fmt(total) : "—")," 件");
    const list = document.createDocumentFragment();
    for (const [name,n] of rows) {
      const row = element("tr");
      const title = element("th","",name);
      title.scope = "row";
      const status = element("td");
      status.append(element("span",n === null ? "state absent" : "state",n === null ? "未確認" : "稼働中"));
      const share = element("td","share");
      const ratio = element("div","proportion");
      const meter = element("progress");
      meter.max = Math.max(1,total);
      meter.value = n || 0;
      meter.setAttribute("aria-hidden","true");
      ratio.append(meter,element("span","",total && n !== null ? percent.format(n/total) : "—"));
      share.append(ratio);
      row.append(title,status,element("td","amount",n === null ? "—" : fmt(n)),share);
      list.append(row);
    }
    $("jail-list").replaceChildren(list);
  }

  let next, expiry, pending, expiresAt = 0;
  function stop() {
    clearTimeout(next);
    clearTimeout(expiry);
    pending?.abort();
    pending = null;
    refresh.disabled = false;
    refresh.removeAttribute("aria-busy");
  }
  function offline() {
    stop();
    expiresAt = 0;
    unavailable(true);
  }
  async function load() {
    if (!navigator.onLine) return offline();
    if (pending || document.hidden) return;
    clearTimeout(next);
    const request = pending = new AbortController();
    refresh.disabled = true;
    refresh.setAttribute("aria-busy","true");
    const timeout = setTimeout(()=>request.abort(),9000);
    let data, now;
    try {
      const response = await fetch("/status.json?view=fail2ban", {
        signal: request.signal, credentials:"omit", cache:"no-store", redirect:"error"
      });
      if (response.ok && response.headers.get("content-type")?.startsWith("application/json")) {
        now = Date.parse(response.headers.get("date")) / 1000;
        data = validate(await response.json(),now);
      }
    } catch { /* Communication or format failure clears the previous counts below. */ }
    clearTimeout(timeout);
    if (pending !== request) return;
    stop();
    if (data) {
      document.documentElement.removeAttribute("data-offline-shell");
      render(data);
      const ttl = Math.min(50, 50 - (now-data.checked_at))*1000;
      expiresAt = Date.now() + ttl;
      expiry = setTimeout(()=>unavailable(!navigator.onLine),ttl);
    } else {
      expiresAt = 0;
      unavailable(!navigator.onLine || document.documentElement.hasAttribute("data-offline-shell"));
    }
    if (!document.hidden && navigator.onLine) next = setTimeout(load,30000);
  }

  function resume() {
    if (document.hidden) { clearTimeout(next); return; }
    if (expiresAt && expiresAt <= Date.now()) unavailable(!navigator.onLine);
    load();
  }
  window.addEventListener("offline",offline);
  window.addEventListener("online",load);
  window.addEventListener("pagehide",stop);
  window.addEventListener("pageshow",e=>{if (e.persisted) resume();});
  document.addEventListener("visibilitychange",resume);
  refresh.hidden = false;
  refresh.addEventListener("click",load);
  load();
})();
