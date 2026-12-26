// 跟朋友打：開房間拿代碼、用代碼加入。Forge 只在房主的電腦上跑，兩邊的瀏覽器直接互連（WebRTC，vendor/trystero）。
//
// 房主的網頁是中間人：朋友要畫面或做動作時，用請求／回應問房主的網頁，房主的網頁再去問自己電腦上的伺服器
// （/api/jobs/{id}/play?seat=1）。朋友看不到房主的手牌，因為那一份畫面在 Java 就過濾好了。
// 請求（朋友 → 房主）：{t:"join", v, deck:{name,text}}、{t:"view", since, frame}、{t:"act", m}、{t:"bye"}
// 回應：{ok:true, data} 或 {error, fatal}。每次只收白名單裡的這幾種，其他一律拒絕。
"use strict";

const Room = (() => {
  const PROTOCOL = 1; // 上面的格式改了就加一：兩邊版本不同時說清楚，不要打到一半才壞
  const APP = "github.com/Twbreak/deckanvil";
  const LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"; // 沒有容易看錯的 I、L、O、0、1
  const LENGTH = 10;
  const HOST_KEY = "deckanvil.room"; // 房主重新整理後接回：{job, code, user}，跟其他設定一起存
  const GUEST_KEY = "deckanvil.roomGuest"; // 朋友重新整理後接回：{code, deck}，關掉分頁就沒了
  const MAX_TEXT = 50_000;

  // 現在的房間：{code, host, room, rpc, peer, closed, …}；房主另有 deck、job、user，朋友另有 deck、joined
  let now = null;

  const wait = (ms) => new Promise((ok) => setTimeout(ok, ms));
  const show = (code) => `${code.slice(0, 5)}-${code.slice(5)}`;
  const clean = (text) => text.toUpperCase().replace(/[^A-Z0-9]/g, "");
  const fatal = (message) => Object.assign(new Error(message), { fatal: true });

  function newCode() {
    let out = "";
    while (out.length < LENGTH) {
      for (const b of crypto.getRandomValues(new Uint8Array(16))) {
        if (b < 248 && out.length < LENGTH) out += LETTERS[b % LETTERS.length]; // 248 = 31×8：每個字機會一樣
      }
    }
    return out;
  }

  function status(text, bad = false) {
    $("#room-status").textContent = text;
    $("#room-status").classList.toggle("bad", bad);
  }

  function draw() {
    $("#rm-start").hidden = !!now;
    $("#rm-wait").hidden = !now;
    $("#rm-mine").textContent = now ? show(now.code) : "";
    $("#room-copy").hidden = !now?.host;
    $("#rm-deck").disabled = !!now; // 房間用的是開的時候那副，要換先取消
  }

  function hosting(value) {
    if (value !== undefined) return store(HOST_KEY, value && JSON.stringify(value));
    try {
      return JSON.parse(store(HOST_KEY));
    } catch {
      return null;
    }
  }

  // 朋友這邊只屬於這個分頁。瀏覽器擋住網站資料時，連讀 window.sessionStorage 都會丟錯，
  // 就改記在分頁的名字（window.name）：重新整理還在，關掉分頁就沒了
  function visiting(value) {
    const text = value === undefined ? undefined : value === null ? "" : JSON.stringify(value);
    try {
      if (text === undefined) return JSON.parse(sessionStorage.getItem(GUEST_KEY) || "null");
      sessionStorage.setItem(GUEST_KEY, text);
    } catch {
      if (text !== undefined) window.name = text && GUEST_KEY + text;
      else if (window.name.startsWith(GUEST_KEY)) return JSON.parse(window.name.slice(GUEST_KEY.length));
    }
    return null;
  }

  // ---------------------------------------------------------------- 連線

  async function connect(me) {
    if (!window.isSecureContext || !window.RTCPeerConnection) throw new Error("這個瀏覽器或網址不能直接連線。請在自己的電腦上用 http://127.0.0.1 打開 DeckAnvil");
    now = me;
    draw();
    const [config, { joinRoom }] = await Promise.all([api("/api/rooms"), import("/static/vendor/trystero/nostr/index.js")]);
    if (now !== me) return;
    // 中繼站只看得到前四個字的雜湊；連線資料用整組代碼加密，看不到雙方的 IP
    me.room = joinRoom({ appId: APP, password: me.code, maxUsers: 2, relayConfig: { urls: config.relays, warnOnRelayFailure: false },
      rtcConfig: { iceServers: config.stun.map((urls) => ({ urls })) } }, me.code.slice(0, 4));
    me.rpc = me.room.makeAction("rpc", { kind: "request" });
    me.room.onError((e) => now === me && problem(me, e));
    me.room.onPeerLeave(({ peerId }) => {
      if (now !== me || me.peer !== peerId) return;
      me.peer = null;
      if (me.left) return; // 說過再見才走的，不是斷線
      if (me.host ? me.job : me.joined) Play.peer(me.host ? `朋友斷線了，等他回來。他可以用同一組代碼再加入：${show(me.code)}` : "跟房主斷線了，等他回來…");
    });
    me.rpc.onRequest((data, { peerId, userId }) => (me.host ? serve(me, data, peerId, userId) : { error: "這裡不是房主" }));
    if (!me.host) me.room.onPeerJoin(({ peerId }) => now === me && greet(me, peerId));
  }

  function problem(me, e) {
    const text = {
      "peer-connect-failed": "找到對方了，但兩邊的網路擋住了直接連線（常見於公司網路、VPN、行動網路）。換一個網路，或其中一方改用手機分享的網路再試",
      "handshake-failed": "找到對方了，但連線沒有完成，會自動再試",
      "relay-failed": "連不上用來找對方的中繼站，請檢查網路",
      "room-full": "這個房間已經有兩個人了",
      "decrypt-failed": "",
    }[e.code];
    if (!text) return console.info("[room]", e.code, e.message);
    if (me.host ? me.job : me.joined) Play.peer(text);
    else status(text, true);
  }

  function close(me = now) {
    if (!me) return;
    if (now === me) now = null;
    me.closed = true;
    me.room?.leave().catch(() => {});
    draw();
  }

  // ---------------------------------------------------------------- 房主

  async function myDeck() {
    if (!$("#room-deck").value) await deckListing.catch(() => {});
    const path = $("#room-deck").value;
    if (!path) throw new Error("先在上面選你的牌組");
    store(BT_SIDES.room.key, path);
    return path;
  }

  // 「對打」頁正在自己打：牌桌只有一張
  function atTable() {
    if (Play.active()) status("「對打」頁還有一局在打，打完或中止之後再來", true);
    return Play.active();
  }

  async function open() {
    if (now || atTable()) return;
    status("開房間中…");
    try {
      const deck = await myDeck();
      if (now) return;
      await connect({ code: newCode(), host: true, deck, job: null, user: null });
      status("把代碼傳給朋友，等他加入。這一頁要開著。");
    } catch (e) {
      close();
      status("開不了房間：" + e.message, true);
    }
  }

  async function serve(me, data, peerId, userId) {
    if (me.closed) return { error: "房間已經關了", fatal: true };
    try {
      if (me.user && me.user !== userId) return { error: "這個房間已經有人了", fatal: true };
      if (data?.t === "join") return await welcome(me, data, peerId, userId);
      if (!me.job || me.user !== userId) return { error: "還沒加入" };
      const url = `/api/jobs/${me.job}/play?seat=1`;
      if (data?.t === "view") return { ok: true, data: await api(`${url}&since=${Number(data.since) | 0}&frame=${Number(data.frame) | 0}`) };
      if (data?.t === "act") return { ok: true, data: await api(url, { method: "POST", body: data.m }) };
      if (data?.t === "bye") {
        me.left = true;
        Play.peer("朋友離開了房間");
        return { ok: true };
      }
      return { error: "看不懂的要求" };
    } catch (e) {
      return { error: e.message };
    }
  }

  async function welcome(me, data, peerId, userId) {
    if (data.v !== PROTOCOL) return { error: "兩邊的 DeckAnvil 版本不同，請都更新到最新版", fatal: true };
    if (!me.job) {
      const { name, text } = data.deck || {};
      if (typeof name !== "string" || typeof text !== "string" || text.length > MAX_TEXT) return { error: "牌組的格式不對", fatal: true };
      me.user = userId; // 先佔住：開局要幾秒，這中間不能再放別人進來
      status(`朋友加入了，用「${name.slice(0, 60)}」。準備開局…`);
      try {
        me.starting ??= api("/api/battles", { method: "POST", body: { mine: me.deck, mine_pilot: "human", opp_pilot: "friend", friend_deck: { name: name.slice(0, 200), text }, games: 1 } });
        const job = await me.starting;
        if (me.closed) { // 等的時候房主按了取消
          api(`/api/jobs/${job.id}/cancel`, { method: "POST" }).catch(() => {});
          return { error: "房主取消了", fatal: true };
        }
        if (!me.job) {
          me.job = job.id;
          hosting({ job: job.id, code: me.code, user: userId });
          status("");
          Play.start(job, { ...Play.local(job.id), leave: () => ended(me) });
        }
      } catch (e) {
        if (now === me) status(`沒有開成：${e.message}。房間還開著，修正後請朋友再加入一次。`, true);
        me.user = null;
        return { error: e.message, fatal: true };
      } finally {
        me.starting = null;
      }
    }
    me.peer = peerId;
    me.left = false;
    Play.peer("朋友已連線", true);
    return { ok: true };
  }

  // 房主回到對打設定：房間再留一下，讓朋友看得到最後的結果
  async function ended(me) {
    hosting(null);
    status("");
    if (now === me) now = null; // 可以馬上再開新的房間；舊的還會回答 serve
    draw();
    await wait(5000);
    close(me);
  }

  // 重新整理之後，伺服器上還有跟朋友打的那一局：接回牌桌，也把房間接回來
  function resume(job) {
    const old = hosting();
    if (now || old?.job !== job.id) return Play.start(job);
    const me = { code: old.code, host: true, job: old.job, user: old.user };
    Play.start(job, { ...Play.local(job.id), leave: () => ended(me) });
    connect(me).then(() => me.peer || Play.peer(`等朋友連回來（代碼 ${show(old.code)}）`), (e) => Play.peer("接不回房間：" + e.message));
  }

  // ---------------------------------------------------------------- 朋友

  async function join(code, deck) {
    if (now || atTable()) return;
    code = clean(code);
    if (code.length !== LENGTH || [...code].some((c) => !LETTERS.includes(c))) return status(`代碼是 ${LENGTH} 個英文字母和數字，請再看一次`, true);
    status("連線中…");
    try {
      if (!deck) {
        const path = await myDeck();
        const { text } = await api(`/api/decks/${path.split("/").map(encodeURIComponent).join("/")}`);
        deck = { name: decks.find((d) => d.path === path)?.name || path, text };
      }
      if (now) return;
      const me = { code, host: false, deck, joined: false };
      await connect(me);
      if (now === me) status("找房主中…通常幾秒，最久一分鐘。房主的網頁要開著。");
      setTimeout(() => now === me && !me.joined && !me.peer && status("還沒找到房主。確認代碼沒有打錯、房主的網頁還開著；會繼續找。", true), 45_000);
    } catch (e) {
      close();
      status("加入不了：" + e.message, true);
    }
  }

  async function ask(me, peer, data) {
    const r = await me.rpc.request(data, { target: peer, timeoutMs: 40_000 }); // 畫面是長輪詢，伺服器最多等 20 秒
    if (r?.ok) return r.data;
    throw r?.fatal ? fatal(r.error) : new Error(r?.error || "房主沒有回應");
  }

  async function greet(me, peerId) {
    if (!me.joined) status("找到房主了，準備開局…");
    try {
      await ask(me, peerId, { t: "join", v: PROTOCOL, deck: me.deck });
    } catch (e) {
      if (now !== me) return;
      if (me.joined) return Play.peer("接不回去：" + e.message);
      close(me);
      visiting(null);
      return status("加入不了：" + e.message, true);
    }
    if (now !== me) return;
    me.peer = peerId;
    if (me.joined) return Play.peer("已連線", true);
    me.joined = true;
    visiting({ code: me.code, deck: me.deck });
    status("");
    Play.start({ id: "room" }, link(me));
    Play.peer("已連線", true);
  }

  const link = (me) => ({
    guest: true,
    // 斷線時一直等到連回來；玩家按「離開」才放棄
    async view(since, frame) {
      while (!me.closed) {
        const peer = me.peer;
        if (peer) {
          try {
            return await ask(me, peer, { t: "view", since, frame });
          } catch (e) {
            if (e.fatal) throw e;
          }
        }
        await wait(500);
      }
      throw fatal("已經離開房間");
    },
    act(m) {
      if (!me.peer) return Promise.reject(new Error("跟房主斷線了，等連回來再試"));
      return ask(me, me.peer, { t: "act", m });
    },
    leave() {
      visiting(null);
      if (me.peer) ask(me, me.peer, { t: "bye" }).catch(() => {}).finally(() => close(me));
      else close(me);
    },
  });

  // 朋友重新整理之後，用同一組代碼接回去。有的話回傳 true
  async function rejoin() {
    if (now) return true;
    const old = visiting();
    if (!old) return false;
    await join(old.code, old.deck);
    return true;
  }

  $("#room-open").addEventListener("click", open);
  $("#room-join").addEventListener("click", () => join($("#room-code").value));
  $("#room-code").addEventListener("keydown", (e) => e.key === "Enter" && join(e.target.value));
  $("#room-copy").addEventListener("click", (e) => now && copyText(show(now.code), e.currentTarget));
  $("#room-close").addEventListener("click", () => {
    visiting(null);
    close();
    status("");
  });

  return { resume, rejoin, active: () => !!now };
})();
