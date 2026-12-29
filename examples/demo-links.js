"use strict";
// Keep sample links in the demo, including the dynamically selected gallery item.
document.addEventListener("click", event => {
  const link = event.target.closest("a[href]");
  if (!link) return;
  const url = new URL(link.href);
  if (!url.hostname.endsWith(".example.test") && url.pathname !== "/history/") return;
  event.preventDefault();
  const panel = document.getElementById("demo-link");
  panel.querySelector("code").textContent = url.origin === location.origin ? url.pathname : url.href;
  panel.showModal();
});
