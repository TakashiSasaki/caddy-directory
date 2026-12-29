"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const normal = text => text.normalize("NFKC").toLowerCase();
  const groups = [...document.querySelectorAll("article")].map(article => ({
    article,
    entries: [...article.querySelectorAll("li")].map(row => {
      const path = row.querySelector("code").textContent;
      const url = "https://" + article.dataset.host + path.replace(/\*$/, "");
      const service = row.querySelector(".name").textContent;
      return {row, url, text: normal([url, service, row.dataset.kind, path].join(" "))};
    })
  }));
  let filter = "";
  const options = [...document.querySelectorAll("[data-filter]")];

  function apply() {
    const terms = normal($("q").value).trim().split(/\s+/).filter(Boolean);
    let hosts = 0, total = 0;
    for (const {article, entries} of groups) {
      let visible = 0;
      for (const {row, text} of entries) {
        row.hidden = ($("only-issues").checked && article.dataset.dns === "match") ||
          (filter !== "" && row.dataset.kind !== filter) ||
          !terms.every(word => text.includes(word));
        if (!row.hidden) visible++;
      }
      article.hidden = visible === 0;
      if (visible) hosts++;
      total += visible;
    }
    $("count").textContent = hosts + " ホスト · " + total + " 転送先";
    $("empty").hidden = total > 0;
    for (const button of options) button.setAttribute("aria-pressed", String(button.dataset.filter === filter));
  }
  $("tools").hidden = false;
  $("q").addEventListener("input", apply);
  $("only-issues").addEventListener("change", apply);
  for (const button of options) button.addEventListener("click", () => {
    filter = button.dataset.filter;
    apply();
  });
  $("reset").addEventListener("click", () => {
    $("q").value = filter = "";
    $("only-issues").checked = false;
    apply();
    $("q").focus();
  });
  window.addEventListener("pageshow", apply);

  let noticeTimer;
  for (const {entries} of groups) for (const {row, url} of entries) {
    const button = row.querySelector(".copy");
    button.hidden = false;
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(url);
        const use = button.querySelector("use");
        use.setAttribute("href", "#check");
        button.classList.add("done");
        clearTimeout(noticeTimer);
        $("notice").textContent = "URLをコピーしました";
        noticeTimer = setTimeout(() => { $("notice").textContent = ""; }, 2100);
        setTimeout(() => {
          use.setAttribute("href", "#copy");
          button.classList.remove("done");
        }, 1700);
      } catch {
        window.prompt("このURLをコピーしてください", url);
      }
    });
  }

  if (!$("preview-note")) return;
  const viewer = $("viewer");
  const thumbnails = [...document.querySelectorAll("a.thumb")];
  let records = {};
  function info(host) {
    const record = records[host.split(".")[0]];
    if (!record) return "保存済みの画像";
    const date = new Date(record.checked * 1000);
    const old = Date.now() - date.getTime() > 86400000;
    return (old ? "前回の画像 " : "撮影 ") + date.toISOString().slice(0,16).replace("T", " ") + " UTC";
  }
  function fallback(link) {
    link.hidden = true;
    if (!link.parentElement.querySelector(".unavailable")) {
      const badge = document.createElement("span");
      badge.className = "blank unavailable";
      badge.textContent = "画像なし";
      link.after(badge);
    }
  }
  let current;
  const available = () => thumbnails.filter(link => !link.hidden && !link.closest("article").hidden);
  function display(link) {
    const host = link.closest("article").dataset.host;
    current = link;
    const shown = available();
    $("pager").hidden = shown.length < 2;
    $("position").textContent = (shown.indexOf(link) + 1) + " / " + shown.length;
    $("open").href = "https://" + host + "/";
    $("large").src = link.querySelector("img").src;
    $("large").alt = host + " の画面";
    $("preview-title").textContent = host;
    $("taken").textContent = info(host);
    if (!viewer.open) viewer.showModal();
  }
  function step(amount) {
    const shown = available();
    if (shown.length > 1) display(shown[(shown.indexOf(current) + amount + shown.length) % shown.length]);
  }
  $("prev").addEventListener("click", () => step(-1));
  $("next").addEventListener("click", () => step(1));
  viewer.addEventListener("keydown", event => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    step(event.key === "ArrowLeft" ? -1 : 1);
  });
  for (const link of thumbnails) {
    const image = link.querySelector("img");
    image.addEventListener("error", () => fallback(link));
    image.addEventListener("load", () => {
      link.hidden = false;
      link.parentElement.querySelector(".unavailable")?.remove();
    });
    if (image.dataset.preview || (image.complete && !image.naturalWidth)) fallback(link);
    link.addEventListener("click", event => {
      if (event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || !viewer.showModal) return;
      event.preventDefault();
      display(link);
    });
  }
  $("close").addEventListener("click", () => viewer.close());
  viewer.addEventListener("click", event => {
    const r = viewer.getBoundingClientRect();
    if (event.target === viewer && (event.clientX < r.left || event.clientX > r.right ||
        event.clientY < r.top || event.clientY > r.bottom)) viewer.close();
  });
  // One lookup on navigation. Images and the directory also work without this request.
  fetch("/previews.json", {cache:"no-store", credentials:"omit"}).then(response => {
    if (!response.ok) throw new Error("Preview information unavailable");
    return response.json();
  }).then(data => {
    records = data.pages;
    const list = Object.values(records);
    const total = list.reduce((sum, page) => sum + page.size, 0);
    $("storage").textContent = "保存中の画像　" + list.length + " 枚 · " + (total / 1024).toFixed(1) + " KiB";
    for (const link of thumbnails) {
      const host = link.closest("article").dataset.host;
      const record = records[host.split(".")[0]];
      link.title = info(host);
      if (record && (link.hidden || data.updated?.includes(host.split(".")[0]))) {
        const image = link.querySelector("img");
        image.loading = "eager";
        image.src = link.href + "?v=" + record.version;
        if ($("preview-title").textContent === host) $("large").src = image.src;
      }
    }
    if (viewer.open) $("taken").textContent = info($("preview-title").textContent);
  }).catch(() => {
    $("preview-note").textContent = "撮影情報を取得できませんでした。保存済みの画像を表示します。";
  });
})();
