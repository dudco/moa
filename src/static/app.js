/* MOA 화면 공통 JS: fetch 래퍼, 형식, 토스트, 전표 입력 창. 프레임워크 없이 바닐라 JS. */
"use strict";

const MOA = (() => {
  const body = document.body;
  const ledgerId = body.dataset.ledgerId ? Number(body.dataset.ledgerId) : null;
  const role = body.dataset.role || null;

  // --- 형식 ------------------------------------------------------------------
  const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const won = (n) => (n == null ? "-" : Number(n).toLocaleString("ko-KR"));
  const KIND = { EXPENSE: "지출", INCOME: "수입", TRANSFER: "이체", OPENING: "기초 잔액", REVERSAL: "취소" };
  const ROLE = { OWNER: "소유자", EDITOR: "편집자", VIEWER: "조회자" };
  const WALLET = { CASH: "현금", BANK: "통장", SAVINGS: "적금", CARD: "카드" };
  const today = () => {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  const monthOf = (iso) => iso.slice(0, 7);
  const addMonth = (ym, n) => {
    const [y, m] = ym.split("-").map(Number);
    const d = new Date(y, m - 1 + n, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  };

  // --- Idempotency-Key ------------------------------------------------------
  // crypto.randomUUID는 보안 컨텍스트(https·localhost)에서만 있다. http로 배포하면 없으므로
  // 어디서나 쓸 수 있는 getRandomValues로 UUID v4를 만든다.
  const uuid = () => (crypto.randomUUID ? crypto.randomUUID()
    : "10000000-1000-4000-8000-100000000000".replace(/[018]/g, (c) =>
        (c ^ (crypto.getRandomValues(new Uint8Array(1))[0] & (15 >> (c / 4)))).toString(16)));

  // --- 토스트 ----------------------------------------------------------------
  function toast(msg, type = "") {
    let box = document.getElementById("toasts");
    if (!box) { box = document.createElement("div"); box.id = "toasts"; document.body.appendChild(box); }
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(() => el.remove(), type === "error" ? 7000 : 4500);
  }

  // --- API -------------------------------------------------------------------
  class ApiError extends Error {
    constructor(status, data) {
      super((data && data.message) || `오류 (${status})`);
      this.status = status; this.code = data && data.error; this.detail = data && data.detail;
    }
  }

  /** fetch 래퍼: JSON 송수신, 401이면 로그인 화면으로, 오류는 ApiError. */
  async function api(method, url, data, headers = {}) {
    const opt = { method, headers: { Accept: "application/json", ...headers }, credentials: "same-origin" };
    if (data !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(data); }
    let res;
    try {
      res = await fetch(url, opt);
    } catch (e) {
      throw new ApiError(0, { error: "NETWORK", message: "서버와 연결이 끊겼습니다. 저장되지 않았을 수 있으니 거래 목록을 확인하세요" });
    }
    if (res.status === 204) return null;
    let json = null;
    try { json = await res.json(); } catch (e) { /* 본문 없음 */ }
    if (res.status === 401 && !url.startsWith("/api/auth/")) {
      location.href = `/signin?next=${encodeURIComponent(location.pathname + location.search)}`;
    }
    if (!res.ok) throw new ApiError(res.status, json);
    if (json && typeof json === "object" && !Array.isArray(json)) json._status = res.status;
    return json;
  }
  const L = (path) => `/api/ledgers/${ledgerId}${path}`;

  /** 오류를 화면에 표시: target 요소가 있으면 거기, 없으면 토스트. 필드 오류는 detail에서 모아 보여 준다. */
  function showError(err, target) {
    let msg = err.message || String(err);
    if (Array.isArray(err.detail) && err.detail.length) {
      msg += ": " + err.detail.map((d) => (d.field ? `${d.field} ${d.message}` : d.message)).join(", ");
    }
    if (target) target.textContent = msg; else toast(msg, "error");
  }

  async function signout() {
    await api("POST", "/api/auth/signout").catch(() => {});
    location.href = "/signin";
  }

  // --- 계정·지갑 캐시 (전표 입력 창용) -----------------------------------------
  let cache = null;
  async function loadAccounts(force = false) {
    if (cache && !force) return cache;
    const [w, ex, rv] = await Promise.all([
      api("GET", L(`/wallets?month=${today().slice(0, 8)}01`)),
      api("GET", L("/accounts?type=EXPENSE")),
      api("GET", L("/accounts?type=REVENUE")),
    ]);
    cache = { wallets: w.wallets.filter((x) => x.is_active), walletsAll: w.wallets, netWorth: w.net_worth, EXPENSE: ex, REVENUE: rv };
    return cache;
  }
  function categoryOptions(tree, selected) {
    // 대분류는 optgroup, 소분류가 없으면 대분류 자체를 선택 가능
    return tree.map((top) => {
      if (!top.children.length) return `<option value="${top.account_id}" ${top.account_id == selected ? "selected" : ""}>${esc(top.name)}</option>`;
      return `<optgroup label="${esc(top.name)}">` + top.children.map((c) =>
        `<option value="${c.account_id}" ${c.account_id == selected ? "selected" : ""}>${esc(top.name)} › ${esc(c.name)}</option>`).join("") + "</optgroup>";
    }).join("");
  }
  const walletOptions = (wallets, selected) => wallets.map((w) =>
    `<option value="${w.account_id}" ${w.account_id == selected ? "selected" : ""}>${esc(w.name)} (${won(w.balance)}원)</option>`).join("");

  // --- 전표 입력 창 (지출·수입·이체, 분할, 태그, Idempotency-Key) --------------------
  /**
   * openEntryModal({kind, amendOf, initial, onSaved})
   *  - amendOf: 정정할 전표 번호 (있으면 POST …/entries/{id}/amend)
   *  - initial: {kind, entry_date, wallet_id, to_wallet_id, amount, splits[{account_id, amount}], merchant, description, tags}
   */
  async function openEntryModal(opts = {}) {
    let acc;
    try { acc = await loadAccounts(true); } catch (e) { return showError(e); }
    const init = opts.initial || {};
    let kind = init.kind || opts.kind || "EXPENSE";
    const idemKey = uuid();
    let tags = [...(init.tags || [])];
    let rendered = false;

    const back = document.createElement("div");
    back.className = "modal-back";
    back.innerHTML = `
      <div class="modal" role="dialog" aria-modal="true">
        <h2>${opts.amendOf ? `전표 #${opts.amendOf} 수정` : "전표 입력"}</h2>
        <div class="kind-tabs">
          ${["EXPENSE", "INCOME", "TRANSFER"].map((k) => `<button type="button" data-kind="${k}">${KIND[k]}</button>`).join("")}
        </div>
        <form>
          <div class="row">
            <div class="field"><label data-wallet-label>지갑</label><select name="wallet_id">${walletOptions(acc.wallets, init.wallet_id)}</select></div>
            <div class="field transfer-only"><label>받는 지갑</label><select name="to_wallet_id">${walletOptions(acc.wallets, init.to_wallet_id)}</select></div>
          </div>
          <div class="field split-only">
            <label>계정 · 금액</label>
            <div class="splits"></div>
            <button type="button" class="link add-split">+ 계정 추가 (분할)</button>
          </div>
          <div class="field transfer-only"><label>금액</label><input name="amount" type="number" min="1" step="1" value="${esc(init.amount || "")}"></div>
          <div class="row">
            <div class="field"><label>날짜</label><input name="entry_date" type="date" value="${esc(init.entry_date || today())}" required></div>
            <div class="field"><label>가맹점</label><input name="merchant" maxlength="50" value="${esc(init.merchant || "")}"></div>
          </div>
          <div class="field"><label>메모</label><input name="description" maxlength="200" value="${esc(init.description || "")}"></div>
          <div class="field split-only"><label>태그 (Enter로 추가, 공백·#·쉼표 불가)</label>
            <div class="chips"><input class="tag-input" maxlength="20" placeholder="예: 회사"></div></div>
          <div class="form-error"></div>
          <div class="foot">
            <button type="button" class="cancel">닫기</button>
            <button type="submit" class="primary">저장</button>
          </div>
        </form>
      </div>`;
    document.body.appendChild(back);
    const $ = (s) => back.querySelector(s);
    const form = $("form"), errBox = $(".form-error"), splits = $(".splits");
    const close = () => back.remove();
    $(".cancel").onclick = close;
    back.addEventListener("click", (e) => { if (e.target === back) close(); });

    function addSplit(accountId, amount) {
      const tree = kind === "INCOME" ? acc.REVENUE : acc.EXPENSE;
      const row = document.createElement("div");
      row.className = "split-row";
      row.innerHTML = `<select>${categoryOptions(tree, accountId)}</select>
        <input type="number" min="1" step="1" placeholder="금액" value="${esc(amount || "")}">
        <button type="button" class="link" title="삭제">✕</button>`;
      row.querySelector("button").onclick = () => { if (splits.children.length > 1) row.remove(); };
      splits.appendChild(row);
    }
    function renderTags(bad = []) {
      const box = $(".chips"), input = $(".tag-input");
      box.querySelectorAll(".chip").forEach((c) => c.remove());
      tags.forEach((t, i) => {
        const c = document.createElement("span");
        c.className = "chip" + (bad.includes(t) ? " bad" : "");
        c.innerHTML = `${esc(t)}<button type="button" aria-label="삭제">×</button>`;
        c.querySelector("button").onclick = () => { tags.splice(i, 1); renderTags(); };
        box.insertBefore(c, input);
      });
    }
    $(".tag-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const v = e.target.value.trim();
        if (v && !tags.includes(v)) tags.push(v);
        e.target.value = "";
        renderTags();
      }
    });
    function setKind(k) {
      kind = k;
      back.querySelectorAll(".kind-tabs button").forEach((b) => b.classList.toggle("active", b.dataset.kind === k));
      back.querySelectorAll(".transfer-only").forEach((el) => el.classList.toggle("hidden", k !== "TRANSFER"));
      back.querySelectorAll(".split-only").forEach((el) => el.classList.toggle("hidden", k === "TRANSFER"));
      $("[data-wallet-label]").textContent = k === "INCOME" ? "입금 지갑" : k === "TRANSFER" ? "보내는 지갑" : "결제 지갑";
      splits.innerHTML = "";
      const list = (!rendered && init.splits && (init.kind || "EXPENSE") === k) ? init.splits : [{}];
      rendered = true;
      list.forEach((s) => addSplit(s.account_id, s.amount));
    }
    back.querySelectorAll(".kind-tabs button").forEach((b) => (b.onclick = () => setKind(b.dataset.kind)));
    $(".add-split").onclick = () => addSplit();
    setKind(kind);
    renderTags();

    form.onsubmit = async (e) => {
      e.preventDefault();
      errBox.textContent = "";
      const pending = $(".tag-input").value.trim();
      if (pending && !tags.includes(pending)) { tags.push(pending); $(".tag-input").value = ""; renderTags(); }
      const f = new FormData(form);
      const payload = {
        kind, entry_date: f.get("entry_date"), wallet_id: Number(f.get("wallet_id")),
        merchant: f.get("merchant") || null, description: f.get("description") || null,
      };
      if (kind === "TRANSFER") {
        payload.to_wallet_id = Number(f.get("to_wallet_id"));
        payload.amount = Number(f.get("amount"));
      } else {
        payload.splits = [...splits.children].map((r) => ({
          account_id: Number(r.querySelector("select").value), amount: Number(r.querySelector("input").value) }));
        payload.tags = tags;
      }
      const btn = form.querySelector("button[type=submit]");
      btn.disabled = true;
      try {
        const url = opts.amendOf ? L(`/entries/${opts.amendOf}/amend`) : L("/entries");
        const res = await api("POST", url, payload, { "Idempotency-Key": idemKey });
        close();
        const id = res.new_entry_id || res.entry_id;
        const bal = (res.balances || []).map((b) => `${b.name} ${won(b.balance)}원`).join(" · ");
        toast(res.replayed ? `이미 저장된 전표 #${id}` : `전표 #${id} 저장${bal ? " · " + bal : ""}`);
        (res.warnings || []).forEach((w) => toast(`⚠ 예산 ${w}`, "warn"));
        if (opts.onSaved) opts.onSaved(res);
      } catch (err) {
        btn.disabled = false;
        if (err.code === "INVALID_TAG") renderTags(tags.filter((t) => /[\s#,]/.test(t)));
        showError(err, errBox);
        if (err.code === "INSUFFICIENT_BALANCE" || err.code === "BUDGET_EXCEEDED") cache = null;
      }
    };
  }

  // 페이지가 쓰는 공통 렌더러: 예산 막대
  function budgetBar(b) {
    const pct = Math.min(100, b.used_pct || 0);
    return `<div class="budget-line">
      <div class="top"><span>${esc(b.account)} ${b.is_strict ? "🔒" : ""} <span class="badge ${b.status}">${b.status}</span></span>
      <span class="num">${won(b.spent)} / ${won(b.budget)}원 (${b.used_pct ?? 0}%)</span></div>
      <div class="bar ${b.status}"><span style="width:${pct}%"></span></div></div>`;
  }

  return { ledgerId, role, uuid, esc, won, KIND, ROLE, WALLET, today, monthOf, addMonth, toast, api, L, showError,
           signout, loadAccounts, categoryOptions, walletOptions, openEntryModal, budgetBar, ApiError };
})();
