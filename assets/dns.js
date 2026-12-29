"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const panel = $("dns-panel"), modal = $("dns-info"), refresh = $("refresh-dns");
  const issues = $("only-issues"), articles = [...document.querySelectorAll("article[data-host]")];
  const statuses = {
    match: ["一致", "名前解決に成功し、登録済みの公開IPと一致しました。"],
    mixed: ["別IPを含む", "登録済みの公開IPと、それ以外のIPが返されました。"],
    different: ["別IP", "名前は解決できますが、登録済みの公開IPとは異なります。"],
    disagree: ["応答に差", "照会先またはレコードの種類によって応答に差があります。"],
    nxdomain: ["名前なし", "照会した名前または別名の参照先が見つかりません。"],
    nodata: ["IPなし", "名前は存在しますが、A・AAAA にアドレスがありません。"],
    partial: ["一部未確認", "一部の照会に失敗しました。応答が得られた項目だけを表示します。"],
    unknown: ["確認不能", "どちらの公開DNSからも有効な回答を得られませんでした。"]
  };
  const families = {A:"IPv4", AAAA:"IPv6"};
  const providers = {google:"Google", cloudflare:"Cloudflare"};
  const missing = {nxdomain:"名前なし (NXDOMAIN)", nodata:"レコードなし", servfail:"SERVFAIL",
    refused:"拒否", timeout:"時間切れ", error:"応答エラー"};
  const stamp = seconds => new Date(seconds * 1000).toISOString().slice(0,19).replace("T"," ")+" UTC";
  let requestedIssues = location.hash === "#issues";
  let current = null, offset = 0, expires, pending = false, active = "";
  function now() { return Math.floor((Date.now() + offset) / 1000); }

  function answer(cell) {
    if (cell.status !== "answer") return missing[cell.status] || "未確認";
    if (cell.matching === cell.count) return "一致";
    return cell.matching ? "別IPを含む" : "別のIP";
  }
  function details(host) {
    if (!current) return;
    const record = current.hosts[host];
    active = host;
    $("dns-title").textContent = host;
    $("dns-verdict").textContent = statuses[record.status][1];
    $("dns-rows").replaceChildren();
    const paths = new Set();
    for (const [key, label] of Object.entries(providers)) {
      const line = document.createElement("tr");
      const name = document.createElement("th");
      name.scope = "row";
      name.textContent = label;
      line.append(name);
      for (const family of Object.keys(families)) {
        const entry = record.answers[key][family], cell = document.createElement("td");
        cell.textContent = answer(entry);
        const alias = (entry.via || []).map(v => v || "一覧外の名前").join(" → ");
        if (alias) paths.add(alias);
        if (entry.status === "answer" && entry.count > 1) cell.textContent += " (" + entry.count + " 件)";
        line.append(cell);
      }
      $("dns-rows").append(line);
    }
    $("dns-alias").textContent = paths.size ? "CNAME → " + [...paths].join(" ／ ") : "";
    $("dns-time").textContent = "DNS確認　" + stamp(current.checked_at);
    $("dns-reference").textContent = "照合先は " + stamp(current.reference_time) +
      " に登録された公開 IP です。";
    if (!modal.open) modal.showModal();
  }
  function applyFilter() { issues.dispatchEvent(new Event("change")); }
  function unavailable(reason) {
    clearTimeout(expires);
    const previous = current;
    current = null;
    panel.dataset.ready = "no";
    panel.dataset.tone = "warn";
    issues.disabled = true;
    issues.checked = false;
    const offline = reason === "offline", old = reason === "stale";
    $("dns-total").textContent = offline ? "オフライン" : old ? "DNS情報の期限切れ" : "DNS情報を取得できません";
    $("dns-match").textContent = "";
    $("dns-checked").textContent = previous ? "前回 " + stamp(previous.checked_at) : "";
    $("issue-count").textContent = "";
    $("dns-note").textContent = offline ? "保存済みの一覧を表示しています。DNSの確認には通信が必要です。" :
      old ? "前回の照会から時間が経ちました。「再確認」で最新の状態を取得できます。" :
      "DNSの照会結果は不明です。しばらくしてから再確認してください。";
    for (const article of articles) {
      const button = article.querySelector(".dns-badge");
      article.dataset.dns = "unavailable";
      button.disabled = true;
      button.removeAttribute("aria-label");
      button.textContent = "DNS 未確認";
    }
    if (modal.open) modal.close();
    refresh.disabled = offline || pending;
    applyFilter();
  }
  function checkExpiry() {
    if (current && now() >= current.checked_at + current.lifetime) unavailable("stale");
  }
  function present(data, forced) {
    if (data.version === 1 && data.hosts && (Object.keys(data.hosts).length !== articles.length ||
        !articles.every(a => Object.hasOwn(data.hosts, a.dataset.host)))) {
      unavailable("changed");
      $("dns-total").textContent = "一覧とDNSの対象が異なります";
      const link = document.createElement("a");
      link.href = "/proxies/";
      link.textContent = "最新の一覧を開く";
      $("dns-note").replaceChildren("対象のホストが変わった可能性があります。", link);
      return;
    }
    if (data.version !== 1 || !Number.isInteger(data.checked_at) || !Number.isInteger(data.reference_time) ||
        !Number.isInteger(data.lifetime) || ![60,300].includes(data.lifetime) || data.min_refresh !== 60 ||
        data.checked_at > now() + 5 || Object.keys(data.hosts).length !== articles.length ||
        !articles.every(a => {
          const item = data.hosts[a.dataset.host];
          return item && Object.hasOwn(statuses,item.status) && Array.isArray(item.families) &&
            Object.keys(providers).every(k => item.answers?.[k]?.A && item.answers[k].AAAA);
        })) throw new Error("Unexpected directory");
    current = data;
    clearTimeout(expires);
    const seconds = data.checked_at + data.lifetime - now();
    if (seconds <= 0) return unavailable("stale");
    expires = setTimeout(checkExpiry, seconds * 1000 + 300);
    let match = 0, resolved = 0, uncertain = 0;
    for (const article of articles) {
      const host = article.dataset.host, item = data.hosts[host];
      article.dataset.dns = item.status;
      if (item.status === "match") match++;
      if (item.resolved === true) resolved++;
      if (item.resolved === null) uncertain++;
      const button = article.querySelector(".dns-badge");
      button.disabled = false;
      const family = item.families.map(t => families[t]).join(" / ");
      button.textContent = "DNS " + statuses[item.status][0] + (family ? " · " + family : "");
      button.setAttribute("aria-label",host + " の " + button.textContent + "、詳細を開く");
    }
    const count = articles.length, attention = count - match;
    panel.dataset.tone = attention ? "warn" : "good";
    panel.dataset.ready = "yes";
    $("dns-total").textContent = "名前解決 " + resolved + " / " + count;
    $("dns-match").textContent = "公開IP一致 " + match + " / " + count;
    $("dns-checked").textContent = stamp(data.checked_at);
    $("issue-count").textContent = " (" + attention + ")";
    issues.disabled = false;
    if (requestedIssues) {
      issues.checked = true;
      requestedIssues = false;
    }
    const remain = data.min_refresh - (now() - data.checked_at);
    const prefix = forced && remain > 0 && now()-data.checked_at > 2 ?
      "保存済みの結果です。次の照会は " + stamp(data.checked_at + data.min_refresh).slice(11) + " から。 " : "";
    $("dns-note").textContent = prefix + (uncertain ? "判定保留 " + uncertain + " 件。 " : "") +
      "Google と Cloudflare で全ホストを確認。ホスト名の下の DNS 表示から詳細を開けます。";
    if (modal.open) details(active);
    applyFilter();
  }
  async function load(forced) {
    if (pending) return;
    if (!navigator.onLine) return unavailable("offline");
    pending = true;
    refresh.disabled = true;
    refresh.setAttribute("aria-busy","true");
    refresh.querySelector("span").textContent = "確認中";
    const abort = new AbortController();
    const limit = setTimeout(() => abort.abort(), 16000);
    try {
      const response = await fetch(forced ? "/dns.json?refresh=1" : "/dns.json",
        {signal:abort.signal, cache:"no-store", credentials:"omit"});
      if (!response.ok) throw new Error("No response");
      const time = Date.parse(response.headers.get("date"));
      if (Number.isFinite(time)) offset = time - Date.now();
      const data = await response.json();
      document.documentElement.removeAttribute("data-offline-shell");
      if (navigator.onLine) present(data,forced);
      else unavailable("offline");
    } catch {
      unavailable(!navigator.onLine || document.documentElement.hasAttribute("data-offline-shell") ? "offline" : "error");
    } finally {
      clearTimeout(limit);
      pending = false;
      refresh.setAttribute("aria-busy","false");
      refresh.querySelector("span").textContent = "再確認";
      refresh.disabled = !navigator.onLine;
    }
  }
  panel.hidden = false;
  for (const article of articles) {
    const button = article.querySelector(".dns-badge");
    button.hidden = false;
    button.addEventListener("click", () => details(article.dataset.host));
  }
  refresh.addEventListener("click", () => load(true));
  $("close-dns").addEventListener("click",() => modal.close());
  modal.addEventListener("click",event=>{
    const r=modal.getBoundingClientRect();
    if (event.target === modal && (event.clientX<r.left || event.clientX>r.right ||
        event.clientY<r.top || event.clientY>r.bottom)) modal.close();
  });
  window.addEventListener("offline",() => unavailable("offline"));
  window.addEventListener("online",() => load(false));
  window.addEventListener("pageshow",checkExpiry);
  document.addEventListener("visibilitychange",checkExpiry);
  load(false);
})();
