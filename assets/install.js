"use strict";
(() => {
  const install = document.getElementById("install");
  const help = document.getElementById("install-help");
  const badge = document.createElement("span");
  badge.id = "installed";
  badge.hidden = true;
  badge.textContent = "✓ インストール済み";
  install.after(badge);
  const standalone = matchMedia("(display-mode: standalone)");
  let prompt = null;
  let installed = Boolean(navigator.standalone);
  function update() {
    install.hidden = installed || standalone.matches;
    badge.hidden = !install.hidden;
    if (install.hidden && help.open) help.close();
    install.dataset.mode = prompt ? "native" : "guide";
  }
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    prompt = event;
    update();
  });
  function confirmed() {
    installed = true;
    prompt = null;
    update();
  }
  // Share a confirmed installation with open tabs on this origin. A fresh
  // page can ask an active standalone window, without storing a stale flag.
  let channel;
  function announce() { channel?.postMessage("installed"); }
  if ("BroadcastChannel" in window) {
    try {
      channel = new BroadcastChannel("caddy-directory-install");
      channel.onmessage = ({data}) => {
        if (data === "installed") confirmed();
        if (data === "check" && (standalone.matches || navigator.standalone)) announce();
      };
      if (standalone.matches || navigator.standalone) announce();
      else channel.postMessage("check");
    } catch { channel = null; }
  }
  window.addEventListener("appinstalled", () => { confirmed(); announce(); });
  if (navigator.getInstalledRelatedApps) {
    navigator.getInstalledRelatedApps().then(apps => {
      if (apps.some(app => app.platform === "webapp" &&
          app.url === location.origin + "/manifest.webmanifest")) confirmed();
    }).catch(() => {});
  }
  standalone.addEventListener("change",() => {
    if (standalone.matches) announce();
    update();
  });
  install.addEventListener("click",async () => {
    const next = prompt;
    if (!next) {help.showModal();return;}
    prompt = null;
    update();
    try {
      await next.prompt();
      await next.userChoice;
    } catch {
      help.showModal();
    }
    update();
  });
  help.addEventListener("click",event=>{
    if(event.target===help) {
      const r=help.getBoundingClientRect();
      if(event.clientX<r.left || event.clientX>r.right || event.clientY<r.top || event.clientY>r.bottom) help.close();
    }
  });
  update();
  function showHelp() {
    if(location.hash==="#install" && !install.hidden && !help.open) help.showModal();
  }
  window.addEventListener("hashchange",showHelp);
  showHelp();
  if ("serviceWorker" in navigator && window.isSecureContext) {
    navigator.serviceWorker.register("/sw.js", {scope: "/", updateViaCache:"none"}).catch(()=>{
      // The online directory and platform-specific install guide still work.
      install.title="インストール方法を確認（オフライン機能は利用できません）";
    });
  }
})();
