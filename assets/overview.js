"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const root = $("overview"), refresh = $("refresh-status");
  let hostCount = 0;
  const fmt = value => value.toLocaleString("ja-JP");
  const fixed = (value, digits) => Number(value.toFixed(digits)).toString();
  const stamp = (s, length = 16) => new Date(s * 1000).toISOString().slice(0, length).replace("T", " ");
  const hhmm = s => stamp(s).slice(11);
  const short = s => stamp(s).slice(5).replace("-", "/");
  const whole = n => Number.isSafeInteger(n) && n >= 0;
  const names = ["s2", "s3", "s4", "s5", "s0"];
  const sum = values => values.reduce((n, count) => n + count, 0);
  let data = null, dns = null, range = "hour", pending = false, offline = false;
  let offset = 0, lastAttempt = 0, serial = 0, timer, expiry, controller;
  const now = () => Math.floor((Date.now() + offset) / 1000);

  function put(id, text, tone = "") {
    const el = $(id);
    if (el.textContent !== text) el.textContent = text;
    if (tone) el.dataset.tone = tone;
    else delete el.dataset.tone;
  }
  function number(id, ...values) {
    const el = $(id);
    el.replaceChildren();
    for (let i = 0; i < values.length; i += 2) {
      el.append(String(values[i]));
      if (values[i+1]) {
        const unit = document.createElement("small");
        unit.textContent = values[i+1];
        el.append(unit);
      }
    }
  }
  function fraction(id, a, b) {
    const bar = document.createElement("span");
    bar.className = "slash";
    bar.textContent = " / ";
    $(id).replaceChildren(String(a), bar, String(b));
  }
  function volume(bytes) {
    const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
    let u = 0;
    while (bytes >= 1024 && u + 1 < units.length) { bytes /= 1024; u++; }
    return [fixed(bytes, bytes >= 100 ? 0 : 1), units[u]];
  }
  function svg(type, attrs) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", type);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
  }

  // A record can be missing when its individual source timed out. A malformed
  // value must never be converted to zero for a healthy-looking headline.
  function checkData(v) {
    if (!v || v.version !== 1 || !whole(v.checked_at) || v.checked_at < now()-110 || v.checked_at > now()+5) return null;
    const d = v.directory;
    if (!d || ![d.hosts,d.targets,d.automatic,d.expected,d.logs,d.checked_at].every(whole) ||
        !d.hosts || d.hosts > 64 || d.automatic > d.hosts ||
        ("logs_excluded" in d && (!whole(d.logs_excluded) || d.logs_excluded > d.automatic)) ||
        d.logs + (d.logs_excluded ?? 0) >= d.hosts ||
        typeof d.available !== "boolean" ||
        ("configuration_matches" in d && ![null,true,false].includes(d.configuration_matches)) ||
        !d.kinds || !["MCP","Web","API"].every(k=>whole(d.kinds[k])) ||
        d.kinds.MCP+d.kinds.Web+d.kinds.API !== d.targets) return null;
    hostCount = d.hosts;
    const p = v.process, t = v.certificates;
    if (!p || ![p.started_at,p.rss_bytes,p.open_files,p.file_limit,p.goroutines].every(whole) ||
        !p.started_at || p.started_at > v.checked_at || !p.rss_bytes || !p.file_limit) v.process = null;
    for (const [key, code] of [["https",200],["redirect",308]]) {
      const r = v[key];
      if (!r || !whole(r.code) || typeof r.ok !== "boolean" || (r.ok && r.code !== code)) v[key] = null;
    }
    if (!t || t.expected !== hostCount || !whole(t.valid) || t.valid > hostCount ||
        !whole(t.checked_at) || t.checked_at > v.checked_at || t.checked_at < v.checked_at-300 ||
        (t.valid && (!whole(t.expires_first) || t.expires_first <= t.checked_at || t.expires_first > 253402300799))) v.certificates = null;
    if (!v.upstreams || !whole(v.upstreams.count) || typeof v.upstreams.matches !== "boolean") v.upstreams = null;
    for (const [key, width, n] of [["hour",300,12],["day",3600,24]]) {
      const w = v.traffic?.[key];
      if (!w || !whole(w.from) || !whole(w.until) || w.until !== v.checked_at - v.checked_at%60 ||
          w.seconds !== width || w.until-w.from !== width*n || !whole(w.bytes) ||
          !whole(w.logs_expected) || w.logs_expected !== d.logs || !whole(w.logs_complete) ||
          w.logs_complete > w.logs_expected || !Array.isArray(w.buckets) || w.buckets.length !== n ||
          !w.buckets.every(r => Array.isArray(r) && r.length === 5 && r.every(whole)) ||
          (w.p95_ms !== null && !(Number.isFinite(w.p95_ms) && w.p95_ms >= 0))) {
        v.traffic = null;
        break;
      }
    }
    return v;
  }

  function checkDNS(v) {
    if (!v || v.version !== 1 || !whole(v.checked_at) || ![60,300].includes(v.lifetime) ||
        v.checked_at > now()+5 || now() >= v.checked_at+v.lifetime || !v.hosts) return null;
    const rows = Object.values(v.hosts);
    if (!rows.length || rows.length > 64 || !rows.every(row => row &&
       ["match","mixed","different","disagree","nxdomain","nodata","partial","unknown"].includes(row.status) &&
       [true,false,null].includes(row.resolved) && (row.status !== "match" || row.resolved === true))) return null;
    return {time:v.checked_at, count:rows.length, expires:v.checked_at+v.lifetime, matched:rows.filter(r => r.status==="match").length,
      resolved:rows.filter(r => r.resolved === true).length, unknown:rows.filter(r => r.resolved === null).length};
  }

  function graph(w) {
    const bars = $("bars"), scale = $("scale"), ticks = $("ticks");
    const previous = bars.contains(document.activeElement) ? Array.from(bars.children).indexOf(document.activeElement) : -1;
    bars.replaceChildren();
    scale.replaceChildren();
    ticks.replaceChildren();
    const totals = w.buckets.map(sum);
    const step = Math.max(1, Math.max(...totals) / 4);
    const power = 10 ** Math.floor(Math.log10(step));
    const interval = [1,2,3,4,5,6,8,10].find(unit => unit * power >= step) * power;
    const max = interval * 4;
    for (let i=4; i>=0; i--) {
      const line = document.createElement("span"), label = document.createElement("b");
      const value = i * interval;
      label.textContent = value >= 1000 ? fixed(value / 1000,1) + "k" : String(value);
      line.append(label);
      scale.append(line);
      const mark = document.createElement("span");
      mark.textContent = hhmm(w.from + (4-i)*(w.until-w.from)/4);
      ticks.append(mark);
    }
    let selected = previous < 0 ? totals.length-1 : Math.min(previous, totals.length-1);
    function read(i, choose) {
      if (choose) selected = i;
      const from = w.from + i * w.seconds;
      const count = totals[i], failures = w.buckets[i][3];
      put("readout",hhmm(from)+"–"+hhmm(from+w.seconds)+" UTC　"+fmt(count)+" 件　5xx "+fmt(failures)+" 件", failures ? "bad" : "");
      Array.from(bars.children).forEach((node, j) => {
        node.setAttribute("aria-pressed", String(j===selected));
        node.tabIndex = j===selected ? 0 : -1;
      });
    }
    w.buckets.forEach((bucket,i) => {
      const button = document.createElement("button");
      button.type = "button";
      const from = w.from + i*w.seconds;
      const desc = short(from)+"–"+hhmm(from+w.seconds)+" UTC　"+fmt(totals[i])+" 件　"+
        bucket.map((value,j) => ["2xx","3xx","4xx","5xx","その他"][j]+" "+fmt(value)+" 件").join(" / ");
      button.setAttribute("aria-label",desc);
      button.title = desc;
      const bar = svg("svg",{viewBox:"0 0 20 150", preserveAspectRatio:"none","aria-hidden":true});
      let y = 150;
      bucket.forEach((value,j) => {
        if (!value) return;
        const height = value / max * 150;
        y -= height;
        bar.append(svg("rect",{x:0,y,width:20,height,class:names[j]}));
      });
      button.append(bar);
      button.addEventListener("pointerenter",() => read(i,false));
      button.addEventListener("pointerleave",() => read(selected,true));
      button.addEventListener("focus",() => read(i,true));
      button.addEventListener("click",() => read(i,true));
      button.addEventListener("keydown",event => {
        const dest = {ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:totals.length-1}[event.key];
        if (Number.isInteger(dest)) {
          event.preventDefault();
          bars.children[Math.max(0,Math.min(totals.length-1,dest))].focus();
        }
      });
      bars.append(button);
    });
    read(selected,true);
    if (previous>=0) bars.children[selected].focus({preventScroll:true});
  }

  function breakdown(values,total) {
    const ring = $("slices");
    ring.replaceChildren();
    let offset = 0;
    Array.from($("codes").rows).forEach((row,i) => {
      const count = values?.[i];
      row.hidden = i===4 && !count;
      row.cells[1].textContent = values ? fmt(count) : "—";
      row.cells[2].textContent = total ? (count/total*100).toFixed(1)+"%" : "—";
      if (!total || !count) return;
      const share = count/total*100;
      ring.append(svg("circle",{cx:60,cy:60,r:51,pathLength:100,class:names[i],
        "stroke-dasharray":share+" "+(100-share),"stroke-dashoffset":-offset}));
      offset += share;
    });
    put("error-rate",total ? (100*values[3]/total).toFixed(2)+"%" : "—",values?.[3] ? "bad" : "");
  }

  function renderTraffic() {
    let w = data?.traffic?.[range];
    if (w && !w.logs_complete && !w.buckets.some(row => row.some(Boolean))) w = null;
    $("traffic-plot").hidden = !w;
    $("plot-fallback").hidden = Boolean(w);
    if (!w) {
      for (const id of ["total","latency","bytes"]) put(id,"—");
      put("plot-fallback",offline ? "オフライン" : pending ? "ログを集計中" : "集計を取得できません");
      put("coverage","");
      breakdown(null,0);
      return;
    }
    const counts = names.map((_,i)=>sum(w.buckets.map(row=>row[i])));
    const total = sum(counts);
    number("total",fmt(total),"件");
    if (w.p95_ms === null) put("latency","—");
    else if (w.p95_ms >= 1000) number("latency",fixed(w.p95_ms/1000,2),"秒");
    else number("latency",fixed(w.p95_ms,w.p95_ms<1?2:1),"ms");
    number("bytes",...volume(w.bytes));
    graph(w);
    breakdown(counts,total);
    const full = w.logs_complete === w.logs_expected;
    const span = document.createElement("span");
    span.textContent = full ? w.logs_expected+"ホストのアクセスログ" : "一部欠測 · 全期間を確認できたログ "+w.logs_complete+" / "+w.logs_expected;
    if (data.directory.logs_excluded) span.textContent += " · 記録対象外 "+data.directory.logs_excluded+" ホスト";
    if (whole(w.logs_added) && w.logs_added) span.textContent += "（期間内に "+w.logs_added+" 件の配信開始）";
    const end = short(w.from).slice(0,5) === short(w.until).slice(0,5) ? hhmm(w.until) : short(w.until);
    put("coverage",short(w.from)+" – "+end+" UTC　"+(w.seconds===300 ? "5分" : "1時間")+"ごと",full ? "" : "warn");
    $("coverage").append(span);
  }

  function render() {
    const failures = [], warnings = [], unknown = [];
    const p = data?.process, t = data?.certificates;
    const directory = data?.directory;
    put("host-total",directory?.hosts ?? "—");
    put("target-total",directory?.targets ?? "—");
    for (const kind of ["MCP","Web","API"]) put("kind-"+kind,kind+" "+(directory?.kinds[kind] ?? "—"));
    put("automatic",!directory ? "" : directory.available ?
      "自動検出 "+directory.automatic+" ホスト · "+hhmm(directory.checked_at)+" UTC 確認" :
      "自動検出は未確認 · 登録済みホストのみ");
    if (directory && directory.logs + (directory.logs_excluded ?? 0) !== hostCount-1) unknown.push("一部のホストのログ設定");
    if (p) {
      const secs = data.checked_at - p.started_at;
      const days = Math.floor(secs/86400), hours = Math.floor(secs/3600)%24, minutes = Math.floor(secs/60)%60;
      if (days) number("uptime",days,"日",hours,"時間");
      else if (hours) number("uptime",hours,"時間",minutes,"分");
      else number("uptime",minutes,"分",secs%60,"秒");
      put("started", short(p.started_at)+" UTC 起動");
      number("memory",...volume(p.rss_bytes));
      put("routines",fmt(p.goroutines));
      const high = p.open_files >= p.file_limit * 0.8;
      put("fds",fmt(p.open_files)+" / "+fmt(p.file_limit),high ? "warn" : "");
      if (high) warnings.push("ファイル記述子の使用率が80%以上です。");
    } else {
      for (const id of ["uptime","memory","routines","fds"]) put(id,"—");
      put("started","起動時刻は未確認");
      unknown.push("プロセスの指標");
    }
    if (t) {
      fraction("cert-value", t.valid, hostCount);
      const left = t.valid ? Math.floor((t.expires_first-now())/86400) : 0;
      const soon = t.valid && t.expires_first - now() <= 14*86400;
      const missing = t.valid !== hostCount;
      put("cert-note",missing ? "未確認 "+(hostCount-t.valid)+" 件" : "有効期限まで最短 "+Math.max(0,left)+" 日", missing ? "bad" : soon ? "warn" : "");
      put("earliest",t.valid ? stamp(t.expires_first,10) + " UTC" : "—", soon ? "warn" : "");
      if (missing) failures.push("TLS を確認できないホストが "+(hostCount-t.valid)+" 件あります。");
      if (soon) warnings.push("有効期限まで14日以内の証明書があります。");
    } else {
      put("cert-value","—");
      put("earliest","—");
      put("cert-note","証明書は未確認");
      unknown.push("TLS 証明書");
    }
    if (dns && (!directory || dns.count === hostCount)) {
      const hostCount = dns.count;
      fraction("dns-value",dns.resolved,hostCount);
      const all = dns.matched === hostCount;
      put("dns-caption",all ? "全ホストで公開 IP と一致" : "要確認 "+(hostCount-dns.matched)+" 件 · 詳細へ",all ? "" : "warn");
      $("dns-card").href = all ? "/proxies/" : "/proxies/#issues";
      put("dns-match",dns.matched+" / "+hostCount+" ホスト",all?"ok":"warn");
      if (!all) warnings.push("DNS に不一致または未確認のホストがあります。");
    } else {
      put("dns-value","—");
      put("dns-caption",pending && !offline ? "名前解決を確認中" : "DNS は未確認");
      put("dns-match","—");
      $("dns-card").href = "/proxies/";
      unknown.push("公開 DNS");
    }
    for (const [key, label, success] of [["https","HTTPS 応答","200 OK"],["redirect","HTTPS 転送","308 転送"]]) {
      const result = data?.[key];
      if (!result) unknown.push(label);
      else if (!result.ok) failures.push(label+"が想定と異なります。");
      put(key,!result ? "—" : result.ok ? success : result.code+" 要確認",!result ? "" : result.ok ? "ok" : "bad");
    }
    const catalog = data?.upstreams;
    const source = directory?.configuration_matches;
    if (source === false) {
      warnings.push("保存した Caddyfile と稼働中の HTTP 設定に差があります。");
      put("catalog-status","保存設定と稼働設定に差異あり","warn");
    } else if (!catalog || !directory?.available || source === null) {
      unknown.push("転送先の照合");
      put("catalog-status","転送先の照合は未確認");
    } else if (!catalog.matches || catalog.count !== directory.expected) {
      warnings.push("設定と稼働中の接続先、または掲載したパスに差があります。");
      put("catalog-status","接続先または掲載パスに差異あり","warn");
    } else {
      put("catalog-status",source === true ?
        "保存設定と稼働設定が一致 · "+catalog.count+" 接続先" : "稼働中の転送先と一致","ok");
    }

    const hour = data?.traffic?.hour;
    if (data?.traffic && data.traffic.day.logs_complete < data.traffic.day.logs_expected &&
        hour.logs_complete === hour.logs_expected) unknown.push("24時間集計の一部のログ");
    if (!hour) unknown.push("アクセス状況");
    else {
      const count = hour.buckets.at(-1)[3];
      if (count) warnings.push("直近5分に5xxが "+fmt(count)+" 件ありました。");
      if (hour.logs_complete < hour.logs_expected) unknown.push("直近1時間の一部のログ");
    }
    renderTraffic();
    put("timestamp",data ? "最終確認 "+stamp(data.checked_at,19).slice(5).replace("-","/")+" UTC" :
      (offline ? "通信を確認してください" : pending ? "取得中…" : "最終確認時刻なし"));
    put("source-times","TLS 確認 "+(t ? stamp(t.checked_at,19)+" UTC" : "未確認")+"　DNS 確認 "+(dns ? stamp(dns.time,19)+" UTC" : "未確認"));
    let state, text, message;
    if (offline) {
      state = "none";
      text = "オフライン";
      message = "現在の稼働状況を確認できません。保存済みの転送先一覧は引き続き利用できます。";
    } else if (!data && !dns && !pending) {
      state = "none";
      text = "確認不能";
      message = "最新の情報を取得できません。通信を確認して更新してください。";
    } else if (pending && (!data || !dns)) {
      state = "none";
      text = "確認中";
    } else {
      state = failures.length ? "bad" : warnings.length || unknown.length ? "warn" : "ok";
      text = failures.length || warnings.length ? "要確認" : unknown.length ? "一部未確認" : "正常稼働";
      message = [...failures,...warnings].join(" ");
      if (unknown.length) message += (message ? " " : "")+"未確認の項目　"+unknown.join("、");
    }
    put("verdict",text);
    $("verdict").dataset.state = $("warning").dataset.state = state;
    $("warning").hidden = !message;
    put("warning",message || "");
    root.dataset.ready = data && dns ? "yes" : "no";
    refresh.disabled = pending || !navigator.onLine;
    refresh.setAttribute("aria-busy",String(pending));
  }

  function schedule() {
    clearTimeout(timer);
    clearTimeout(expiry);
    if (document.hidden || !navigator.onLine || pending) return;
    timer = setTimeout(() => load(false),60000);
    const limit = Math.min(data ? data.checked_at+110 : Infinity,dns ? dns.expires : Infinity);
    if (Number.isFinite(limit)) expiry = setTimeout(expire,Math.max(1,limit-now())*1000+200);
  }
  function expire() {
    if (data && data.checked_at+110 <= now()) data = null;
    if (dns && dns.expires <= now()) dns = null;
    render();
  }
  function disconnect() {
    ++serial;
    controller?.abort();
    offline = true;
    pending = false;
    data = dns = null;
    schedule();
    render();
  }
  async function fetchSource(path, force, signal, id, validate) {
    try {
      const response = await fetch(path+(force?"?refresh=1":""),{cache:"no-store",credentials:"omit",signal});
      if (!response.ok) return null;
      const body = await response.json();
      if (id !== serial) return null;
      const date = Date.parse(response.headers.get("date"));
      if (Number.isFinite(date)) offset = date-Date.now();
      return validate(body);
    } catch {
      return null;
    }
  }
  async function load(force) {
    if (pending) return;
    if (!navigator.onLine) return disconnect();
    clearTimeout(timer);
    const id = ++serial;
    const call = new AbortController();
    controller = call;
    pending = true;
    offline = false;
    lastAttempt = Date.now();
    refresh.disabled = true;
    refresh.setAttribute("aria-busy","true");
    const deadline = setTimeout(() => call.abort(),16000);
    const statusRequest = fetchSource("/status.json",force,call.signal,id,checkData);
    const dnsRequest = fetchSource("/dns.json",force,call.signal,id,checkDNS);
    const status = await statusRequest;
    if (id === serial && status && !data && !dns) {
      data = status;
      render();
    }
    const dnsResult = await dnsRequest;
    clearTimeout(deadline);
    if (id !== serial) return;
    pending = false;
    data = status;
    dns = status && dnsResult?.count !== status.directory.hosts ? null : dnsResult;
    if (data || dns) document.documentElement.removeAttribute("data-offline-shell");
    offline = !navigator.onLine || document.documentElement.hasAttribute("data-offline-shell");
    expire();
    schedule();
  }
  for (const button of document.querySelectorAll("[data-range]")) {
    button.addEventListener("click",() => {
      range = button.dataset.range;
      for (const option of document.querySelectorAll("[data-range]")) option.setAttribute("aria-pressed",String(option.dataset.range===range));
      renderTraffic();
    });
  }
  function resume() {
    if (document.hidden) { clearTimeout(timer); return; }
    expire();
    if (Date.now()-lastAttempt >= 60000 || offline || (!pending && (!data || !dns))) load(false);
    else schedule();
  }
  refresh.hidden = false;
  refresh.addEventListener("click",() => load(true));
  window.addEventListener("offline",disconnect);
  window.addEventListener("online",() => load(false));
  window.addEventListener("pageshow",e=>{ if (e.persisted) resume(); });
  document.addEventListener("visibilitychange",resume);
  load(false);
})();
