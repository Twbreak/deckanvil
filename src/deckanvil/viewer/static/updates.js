"use strict";

// 設定 → 更新：DeckAnvil（viewer/appupdate.py）和 Forge（viewer/forgesetup.py）各一區，先檢查、看到版本再更新。
// 要在 forgesetup.js 之前載入：那邊讀到 Forge 的狀態時會呼叫 renderForgeUpdate。

let updating = false; // Forge 正在更新：一時連不上也要繼續問
let upForgeSeen = false; // 這個網頁看著它更新的，完成後說一聲
let upTimer = null;

const upButton = (text, onclick, primary) => el("button", { type: "button", class: primary ? "primary" : null, text, onclick });
const upNote = (text, cls = "muted small") => el("p", { class: cls, role: cls.startsWith("err") ? "alert" : "status", text });
function upProgress(text, percent) {
  return [
    el("p", { role: "status", text: percent === null ? text : `${text} ${percent}%` }),
    el("div", { class: "progress" }, el("div", { style: `width:${percent === null ? 100 : percent}%` })),
  ];
}
const upFill = (box, items) => box.replaceChildren(...items.flat().filter(Boolean));

// 按鈕共用：按下去先停用，失敗時把原因寫在那一區
async function upRun(box, ev, busyText, work) {
  const btn = ev.target;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = busyText;
  box.querySelector(".err")?.remove();
  try {
    await work();
  } catch (e) {
    btn.disabled = false;
    btn.textContent = label;
    box.append(upNote(e.message, "err"));
  }
}

// ---------------------------------------------------------------- DeckAnvil

function renderAppUpdate(s) {
  const box = $("#up-app");
  const check = upButton("檢查更新", (ev) =>
    upRun(box, ev, "檢查中…", async () => renderAppUpdate(await api("/api/app/update/check", { method: "POST", body: {} }))),
  );
  const items = [el("p", { text: `目前版本：${s.current}` })];
  clearTimeout(upTimer);
  if (s.job.status === "running" || s.job.status === "restarting") {
    items.push(upProgress(s.job.line, s.job.percent), upNote("完成後會自動重新啟動，這一頁也會重新整理。黑色視窗會換成新的一個。"));
    upFill(box, items);
    upTimer = setTimeout(() => followAppUpdate(s.current), 700);
    return;
  }
  if (s.job.status === "error") items.push(upNote(`更新沒有完成：${s.job.error}`, "err"));
  if (s.latest && !s.newer) items.push(upNote("已經是最新版", "ok"));
  if (s.newer) {
    items.push(el("p", {}, el("b", { text: `有新版 ${s.latest}` }), "　", el("a", { href: s.page, target: "_blank", rel: "noopener", text: "看更新內容" })));
    if (s.kind !== "exe")
      items.push(
        s.command
          ? el("p", { class: "small" }, "這份 DeckAnvil 不是 exe，不能自動更新。先關掉 DeckAnvil，再執行 ", el("code", { text: s.command }))
          : upNote("這份 DeckAnvil 不能自動更新，請到 GitHub 下載。"),
      );
  }
  const go = upButton(`更新到 ${s.latest}`, (ev) =>
    upRun(box, ev, "準備中…", async () => renderAppUpdate(await api("/api/app/update", { method: "POST", body: { version: s.latest } }))), true);
  items.push(el("div", { class: "row-buttons" }, s.newer && s.kind === "exe" ? go : null, check));
  upFill(box, items);
}

// 更新中一直問；重新啟動時會有一段時間連不上，等新版回答了就重新整理
async function followAppUpdate(before) {
  try {
    const s = await api("/api/app/update");
    if (s.current !== before) return location.reload();
    renderAppUpdate(s);
  } catch {
    upFill($("#up-app"), upProgress("重新啟動中…", null));
    upTimer = setTimeout(() => followAppUpdate(before), 1000);
  }
}

// ---------------------------------------------------------------- Forge

// 裝好後佔多少、略過了多少（forgeupdate.size_note）；自己解壓縮的 Forge 不知道，不顯示。forgesetup.js 也用
const forgeSize = (s) => (s.size_note ? el("p", { class: "small", text: `${s.size_note}。` }) : null);

function renderForgeUpdate(s) {
  const box = $("#up-forge");
  const running = s.job.status === "running";
  updating = running && s.job.kind === "update";
  if (updating) upForgeSeen = true;
  if (!s.installed) return upFill(box, [upNote(running ? "正在安裝 Forge…" : "還沒有安裝 Forge，到「對打」頁可以安裝。")]);
  const items = [
    el("p", { text: `目前版本：${s.version}${s.channel === "snapshot" ? "（每日快照）" : ""}` }),
    el("p", { class: "small" }, "安裝位置：", el("code", { class: "fs-path", text: s.forge_dir })),
    forgeSize(s),
  ];
  if (updating) {
    const { percent, lines } = s.job;
    items.push(upProgress(percent === null ? lines.at(-1) || "準備中…" : "下載 Forge…", percent), upNote("約要幾分鐘，這段時間不能開始對打。檢查全部通過才會換成新版。"));
    return upFill(box, items);
  }
  if (s.job.kind === "update" && s.job.status === "error") items.push(upNote(`更新沒有完成，繼續用原本的版本：${s.job.error}`, "err"));
  if (s.job.kind === "update" && s.job.status === "done" && upForgeSeen) items.push(upNote(`Forge ${s.version} 更新完成`, "ok"));
  const c = s.checked;
  if (c) items.push(c.newer ? el("p", {}, el("b", { text: `有新版 ${c.version}` }), `（下載約 ${c.mb} MB）`) : upNote(c.message, "ok"));
  const post = (path, body) => async () => renderForgeSetup(await api(path, { method: "POST", body }));
  items.push(
    el(
      "div",
      { class: "row-buttons" },
      c?.newer ? upButton(`更新到 ${c.version}`, (ev) => upRun(box, ev, "準備中…", post("/api/forge/update", { channel: "release" })), true) : null,
      upButton("檢查更新", (ev) => upRun(box, ev, "檢查中…", post("/api/forge/check", {}))),
    ),
  );
  upFill(box, items);
}

async function loadUpdates() {
  loadForgeSetup();
  renderAppUpdate(await api("/api/app/update"));
}
