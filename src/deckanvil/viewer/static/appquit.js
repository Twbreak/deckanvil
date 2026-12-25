"use strict";

// 結束 DeckAnvil 的按鈕，和告訴伺服器這個網頁開著還是關掉了（viewer/appwindow.py）。

(() => {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, "0")).join("");

  // 關網頁時一般的請求會被中斷，sendBeacon 送得出去
  const tell = (open) => navigator.sendBeacon("/api/app/page", new Blob([JSON.stringify({ id, open })], { type: "application/json" }));
  const still = () => appQuitting || tell(true);
  tell(true);
  setInterval(still, 20_000); // 更新後換了一個程式，要重新告訴它這個網頁還開著
  document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && still());
  window.addEventListener("pageshow", (e) => e.persisted && tell(true)); // 按上一頁回來的
  window.addEventListener("pagehide", () => tell(false));

  async function quit() {
    const btn = $("#app-quit");
    btn.disabled = true;
    try {
      const { busy } = await api("/api/app");
      const lines = ["要結束 DeckAnvil 嗎？"];
      if (busy) lines.push(busy);
      else if (Play.playing()) lines.push("你還在牌桌上，結束會中斷這一局。");
      if (deckDirty() || pilotEdit.some((p) => p._dirty)) lines.push("還有沒儲存的改動，結束後會不見。");
      if (!confirm(lines.join("\n\n"))) return;
      await api("/api/app/quit", { method: "POST", body: {} });
      appQuitting = true;
      $("#app-ended").showModal();
      window.close(); // 獨立視窗會直接關掉；一般分頁瀏覽器不一定准，就留著上面那句話
    } catch (e) {
      alert("沒有結束：" + e.message);
    } finally {
      btn.disabled = false;
    }
  }

  $("#app-quit").addEventListener("click", quit);
  $("#app-ended").addEventListener("cancel", (e) => e.preventDefault()); // 伺服器已經停了，關掉這個框也不能用
  api("/api/app").then((s) => ($("#app-quit").hidden = !s.can_quit), () => {});
})();
