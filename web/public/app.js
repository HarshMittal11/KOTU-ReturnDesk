/* KOTU ReturnDesk — Mobile-first Parent Portal & Staff Desk
 * Zero external runtime dependencies. All money stays in integer paise and is
 * formatted to ₹ with integer division/modulo only (never floating-point maths).
 */
(function () {
  "use strict";

  const API_BASE = window.API_BASE || "/api";

  const REASONS = [
    { value: "WRONG_SIZE", label: "Wrong size / fit issue" },
    { value: "DEFECTIVE", label: "Defective uniform item" },
    { value: "QUALITY_ISSUE", label: "Fabric or stitching quality issue" },
    { value: "OTHER", label: "Other reason" },
  ];

  const INELIGIBLE_LABELS = {
    NOT_DELIVERED: "Not delivered yet",
    OUTSIDE_RETURN_WINDOW: "15-day return window closed",
    FULLY_RETURNED: "All units already in return",
  };

  const STATUS_META = {
    LODGED: { label: "Lodged", cls: "info", desc: "Awaiting KOTU support review" },
    WAREHOUSE_PENDING: { label: "Warehouse Pending", cls: "warn", desc: "Approved; pickup & Faridabad QC pending" },
    TO_BE_REFUNDED: { label: "To Be Refunded", cls: "info", desc: "Warehouse QC passed; refund queued" },
    CLOSED: { label: "Refunded & Closed", cls: "ok", desc: "Refund issued to original payment method" },
    REJECTED: { label: "Rejected", cls: "err", desc: "Request declined; items are eligible again" },
  };

  // Persistent session storage keys
  const STORE_CUSTOMER = "kotu_customer_session_v1";
  const STORE_STAFF = "kotu_staff_session_v1";

  function loadJson(key) {
    try {
      const raw = sessionStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  function saveJson(key, val) {
    try {
      if (val === null) sessionStorage.removeItem(key);
      else sessionStorage.setItem(key, JSON.stringify(val));
    } catch (_) {
      /* private mode fallback */
    }
  }

  function makeUuid() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (window.crypto && window.crypto.getRandomValues) {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < 16; i++) bytes[i] = Math.floor(Math.random() * 256);
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  function esc(val) {
    return String(val === null || val === undefined ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatPaise(paise) {
    const n = Math.trunc(Number(paise) || 0);
    const neg = n < 0 ? "-" : "";
    const abs = Math.abs(n);
    const rupees = Math.floor(abs / 100);
    const rem = String(abs % 100).padStart(2, "0");
    return `${neg}₹${rupees.toLocaleString("en-IN")}.${rem}`;
  }

  function formatDate(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  }

  function formatDateTime(iso) {
    if (!iso) return "—";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString("en-IN", {
      day: "numeric",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  // Application state
  const state = {
    mode: "parent", // "parent" | "staff"
    busy: false, // single flight lock against double-taps
    busyLabel: "",
    banner: null, // { kind: "error"|"success"|"info", text: "" }

    // Parent state
    customer: loadJson(STORE_CUSTOMER), // { phone, token }
    otpStep: "phone", // "phone" | "verify"
    otpPhoneInput: "9000012345",
    otpCodeInput: "",
    parentScreen: "orders", // "orders" | "my_returns" | "request" | "review" | "track"
    orders: [],
    ordersLoaded: false,
    myTickets: [],
    lineTitleIndex: {}, // line_item_id -> { title, sku }
    draft: null, // { order, quantities: {lineId: qty}, reason, note, preview, idempotencyKey }
    activeTicket: null,

    // Staff state
    staff: loadJson(STORE_STAFF), // { email, role, token }
    staffEmailInput: "support@kotu.test",
    staffPasswordInput: "Support@123",
    staffFilterStatus: "",
    staffQuery: "",
    staffPage: 1,
    staffData: { items: [], page: 1, page_size: 20, total: 0 },
    staffSelectedTicket: null,
    staffCourierQuotes: null, // { ticketId, rates, unavailable }
    staffRejectNote: "",
    staffRefundKeys: {}, // ticketId -> persistent Idempotency-Key
  };

  const dom = {
    shell: document.querySelector(".shell"),
    root: document.getElementById("appRoot"),
    banner: document.getElementById("bannerSlot"),
    modeParentBtn: document.getElementById("modeParentBtn"),
    modeStaffBtn: document.getElementById("modeStaffBtn"),
    brandHome: document.getElementById("brandHome"),
    sessionBadge: document.getElementById("sessionBadge"),
  };

  function setBanner(kind, text) {
    state.banner = text ? { kind, text } : null;
    renderBanner();
  }

  function renderBanner() {
    if (!state.banner) {
      dom.banner.innerHTML = "";
      return;
    }
    dom.banner.innerHTML = `
      <div class="banner ${esc(state.banner.kind)}" role="alert">
        <span>${esc(state.banner.text)}</span>
        <button type="button" class="banner-close" id="dismissBannerBtn" aria-label="Dismiss message">&times;</button>
      </div>
    `;
    const btn = document.getElementById("dismissBannerBtn");
    if (btn) btn.addEventListener("click", () => setBanner(null, ""));
  }

  async function apiFetch(path, opts = {}) {
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    if (opts.token) headers["Authorization"] = `Bearer ${opts.token}`;
    if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;
    let body = undefined;
    if (opts.json !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(opts.json);
    }

    let resp;
    try {
      resp = await fetch(`${API_BASE}${path}`, {
        method: opts.method || "GET",
        headers,
        body,
      });
    } catch (_) {
      const err = new Error("Network unreachable. Please check your connection and try again.");
      err.code = "NETWORK_ERROR";
      throw err;
    }

    let payload = null;
    try {
      payload = await resp.json();
    } catch (_) {
      payload = null;
    }

    if (!resp.ok) {
      const apiErr = payload && payload.error ? payload.error : null;
      const msg = apiErr && apiErr.message ? apiErr.message : `Request failed (HTTP ${resp.status})`;
      const code = apiErr && apiErr.code ? apiErr.code : `HTTP_${resp.status}`;
      const err = new Error(msg);
      err.code = code;
      err.status = resp.status;

      if (resp.status === 401 && opts.token) {
        if (state.mode === "parent" && state.customer && opts.token === state.customer.token) {
          state.customer = null;
          saveJson(STORE_CUSTOMER, null);
        } else if (state.mode === "staff" && state.staff && opts.token === state.staff.token) {
          state.staff = null;
          saveJson(STORE_STAFF, null);
        }
      }
      throw err;
    }
    return payload;
  }

  // Wrap every user mutation / fetch in a single-flight lock so double-taps cannot fire twice.
  async function runExclusive(label, fn) {
    if (state.busy) return;
    state.busy = true;
    state.busyLabel = label || "Working…";
    dom.root.setAttribute("aria-busy", "true");
    render();
    try {
      await fn();
    } catch (err) {
      setBanner("error", err && err.message ? err.message : "Something went wrong");
    } finally {
      state.busy = false;
      state.busyLabel = "";
      dom.root.setAttribute("aria-busy", "false");
      render();
    }
  }

  function indexOrderLines(orders) {
    for (const o of orders || []) {
      for (const l of o.lines || []) {
        state.lineTitleIndex[l.line_item_id] = { title: l.title || `Item #${l.line_item_id}`, sku: l.sku || "" };
      }
    }
  }

  function lineLabel(lineItemId) {
    const info = state.lineTitleIndex[lineItemId];
    return info ? info.title : `Line #${lineItemId}`;
  }

  function statusBadge(status) {
    const m = STATUS_META[status] || { label: status, cls: "neutral" };
    return `<span class="badge ${esc(m.cls)}">${esc(m.label)}</span>`;
  }

  function reasonLabel(code) {
    const found = REASONS.find((r) => r.value === code);
    return found ? found.label : code;
  }

  // ===================== PARENT DATA LOADERS =====================
  async function refreshParentOrders() {
    if (!state.customer) return;
    const [ordersRes, ticketsRes] = await Promise.all([
      apiFetch("/me/orders", { token: state.customer.token }),
      apiFetch("/me/tickets", { token: state.customer.token }),
    ]);
    state.orders = ordersRes.orders || [];
    state.myTickets = ticketsRes.tickets || [];
    state.ordersLoaded = true;
    indexOrderLines(state.orders);
  }

  async function loadParentTicket(ticketId) {
    if (!state.customer) return;
    const t = await apiFetch(`/tickets/${encodeURIComponent(ticketId)}`, { token: state.customer.token });
    state.activeTicket = t;
    state.parentScreen = "track";
  }

  // ===================== STAFF DATA LOADERS =====================
  async function refreshStaffTickets() {
    if (!state.staff) return;
    const params = new URLSearchParams();
    if (state.staffFilterStatus) params.set("status", state.staffFilterStatus);
    if (state.staffQuery) params.set("q", state.staffQuery);
    params.set("page", String(state.staffPage));
    params.set("page_size", "20");
    state.staffData = await apiFetch(`/staff/tickets?${params.toString()}`, { token: state.staff.token });
  }

  // ===================== RENDERING: PARENT PORTAL =====================
  function renderParentLogin() {
    if (state.otpStep === "verify") {
      return `
        <section class="card">
          <div class="stepper-bar">
            <span class="step-pill">1. Mobile</span>
            <span>&rarr;</span>
            <span class="step-pill current">2. Verify OTP</span>
          </div>
          <h1>Enter 6-digit OTP</h1>
          <p class="muted">Code sent to <strong>${esc(state.otpPhoneInput)}</strong>. In test mode, use <span class="mono">123456</span>.</p>
          <form id="otpVerifyForm" novalidate>
            <div class="field">
              <label for="otpInput">One-time password</label>
              <input id="otpInput" type="tel" inputmode="numeric" autocomplete="one-time-code"
                     maxlength="6" placeholder="123456" value="${esc(state.otpCodeInput)}" ${state.busy ? "disabled" : ""} required />
            </div>
            <div class="chip-row">
              <button type="button" class="chip" id="fillTestOtpBtn" ${state.busy ? "disabled" : ""}>Tap to fill test OTP (123456)</button>
            </div>
            <button type="submit" class="btn btn-primary" ${state.busy ? "disabled" : ""}>
              ${state.busy ? `<span class="spinner"></span><span>${esc(state.busyLabel)}</span>` : "Verify & View Orders"}
            </button>
            <div class="btn-row">
              <button type="button" class="btn btn-secondary btn-sm" id="changePhoneBtn" ${state.busy ? "disabled" : ""}>Change number</button>
              <button type="button" class="btn btn-secondary btn-sm" id="resendOtpBtn" ${state.busy ? "disabled" : ""}>Resend OTP</button>
            </div>
          </form>
        </section>
      `;
    }

    return `
      <section class="card">
        <h1>Parent Uniform Returns</h1>
        <p class="muted">Sign in with the mobile number used on your KOTU uniform order to request a return or track your refund.</p>
        <form id="otpRequestForm" novalidate>
          <div class="field">
            <label for="phoneInput">Indian mobile number</label>
            <input id="phoneInput" type="tel" inputmode="tel" autocomplete="tel"
                   placeholder="98765 43210" value="${esc(state.otpPhoneInput)}" ${state.busy ? "disabled" : ""} required />
          </div>
          <div class="chip-row">
            <button type="button" class="chip" id="fillDemoPhoneBtn" ${state.busy ? "disabled" : ""}>Demo parent: 90000 12345</button>
          </div>
          <button type="submit" class="btn btn-primary" ${state.busy ? "disabled" : ""}>
            ${state.busy ? `<span class="spinner"></span><span>${esc(state.busyLabel)}</span>` : "Send OTP"}
          </button>
        </form>
      </section>
      <section class="card">
        <h3>15-Day Easy Uniform Returns</h3>
        <p class="muted" style="margin:0;">Returns are open for 15 days after delivery. Your exact GST invoice breakdown (CGST/SGST or IGST) is shown before you confirm.</p>
      </section>
    `;
  }

  function renderParentTopNav() {
    const retCount = state.myTickets.length;
    return `
      <div class="subnav">
        <div class="tabs">
          <button type="button" class="tab-btn ${state.parentScreen === "orders" ? "active" : ""}" id="navOrdersBtn" ${state.busy ? "disabled" : ""}>
            My Orders (${state.orders.length})
          </button>
          <button type="button" class="tab-btn ${state.parentScreen === "my_returns" ? "active" : ""}" id="navReturnsBtn" ${state.busy ? "disabled" : ""}>
            My Returns (${retCount})
          </button>
        </div>
        <button type="button" class="link-btn" id="parentLogoutBtn" ${state.busy ? "disabled" : ""}>Sign out</button>
      </div>
    `;
  }

  function renderOrdersScreen() {
    let cards = "";
    if (!state.orders.length) {
      cards = `
        <div class="card center-card">
          <h2>No orders found</h2>
          <p class="muted">We couldn’t find any KOTU orders linked to ${esc(state.customer.phone)}.</p>
          <button type="button" class="btn btn-secondary" id="reloadOrdersBtn" ${state.busy ? "disabled" : ""}>Refresh</button>
        </div>
      `;
    } else {
      cards = state.orders
        .map((order) => {
          const anyEligible = (order.lines || []).some((l) => l.eligible && l.returnable_quantity > 0);
          let deliveryBadge = `<span class="badge warn">Not delivered yet</span>`;
          if (order.delivered_at) {
            const firstIneligible = (order.lines || [])[0];
            if (firstIneligible && firstIneligible.ineligible_reason === "OUTSIDE_RETURN_WINDOW") {
              deliveryBadge = `<span class="badge neutral">Delivered ${esc(formatDate(order.delivered_at))} · Window closed</span>`;
            } else {
              deliveryBadge = `<span class="badge ok">Delivered ${esc(formatDate(order.delivered_at))}</span>`;
            }
          }

          const linesHtml = (order.lines || [])
            .map((line) => {
              let pill = `<span class="badge ok">${line.returnable_quantity} returnable</span>`;
              if (!line.eligible) {
                const msg = INELIGIBLE_LABELS[line.ineligible_reason] || line.ineligible_reason || "Not eligible";
                pill = `<span class="badge neutral">${esc(msg)}</span>`;
              }
              const unitPrice = line.unit_price_paise !== undefined ? ` · ${formatPaise(line.unit_price_paise)}/unit` : "";
              return `
                <div class="line-row">
                  <div class="line-top">
                    <span class="line-name">${esc(line.title || line.sku || `Item #${line.line_item_id}`)}</span>
                    ${pill}
                  </div>
                  <div class="line-meta">
                    ${line.sku ? `<span class="mono">${esc(line.sku)}</span>` : ""}
                    <span>Ordered: ${line.quantity}${esc(unitPrice)}</span>
                  </div>
                </div>
              `;
            })
            .join("");

          return `
            <article class="card">
              <div class="order-head">
                <div>
                  <div class="order-title">${esc(order.name)}</div>
                  <div class="muted">Order ID <span class="mono">${esc(order.order_id)}</span></div>
                </div>
                ${deliveryBadge}
              </div>
              <div class="line-list">${linesHtml}</div>
              ${
                anyEligible
                  ? `<button type="button" class="btn btn-primary start-return-btn" data-order-id="${esc(order.order_id)}" ${state.busy ? "disabled" : ""}>Request a Return</button>`
                  : `<button type="button" class="btn btn-secondary" disabled>No items eligible for return</button>`
              }
            </article>
          `;
        })
        .join("");
    }

    return `
      ${renderParentTopNav()}
      <div style="display:flex;justify-content:space-between;align-items:center;">
        <span class="muted">Signed in as <strong class="mono">${esc(state.customer.phone)}</strong></span>
        <button type="button" class="link-btn" id="reloadOrdersBtn" ${state.busy ? "disabled" : ""}>
          ${state.busy ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      ${cards}
    `;
  }

  function renderMyReturnsScreen() {
    const listHtml = !state.myTickets.length
      ? `
        <div class="card center-card">
          <h2>No return requests yet</h2>
          <p class="muted">Select an eligible order under “My Orders” to lodge a return.</p>
        </div>
      `
      : state.myTickets
          .map(
            (t) => `
          <article class="card">
            <div class="order-head">
              <div>
                <div class="order-title">Ticket #${esc(t.id)} · ${esc(t.order_name || `Order ${t.order_id}`)}</div>
                <div class="muted">${esc(reasonLabel(t.reason))} · ${esc(formatDateTime(t.created_at))}</div>
              </div>
              ${statusBadge(t.status)}
            </div>
            <div class="kv-row">
              <span>Refund amount</span>
              <strong class="num">${esc(formatPaise(t.refund && t.refund.amount_paise))}</strong>
            </div>
            ${
              t.refund_id
                ? `<div class="kv-row"><span>Razorpay Refund ID</span><span class="mono">${esc(t.refund_id)}</span></div>`
                : ""
            }
            <button type="button" class="btn btn-secondary open-ticket-btn" style="margin-top:10px;" data-ticket-id="${esc(t.id)}" ${state.busy ? "disabled" : ""}>
              Track Status &amp; GST Receipt
            </button>
          </article>
        `
          )
          .join("");

    return `${renderParentTopNav()}${listHtml}`;
  }

  function renderRequestReturnScreen() {
    const d = state.draft;
    if (!d) return renderOrdersScreen();
    const eligibleLines = (d.order.lines || []).filter((l) => l.eligible && l.returnable_quantity > 0);
    const totalSelected = Object.values(d.quantities).reduce((a, b) => a + b, 0);

    const itemsHtml = eligibleLines
      .map((line) => {
        const qty = d.quantities[line.line_item_id] || 0;
        const max = line.returnable_quantity;
        return `
          <div class="line-row">
            <div class="line-top">
              <span class="line-name">${esc(line.title || line.sku)}</span>
              <span class="badge neutral">Max ${max}</span>
            </div>
            <div class="line-meta">
              ${line.sku ? `<span class="mono">${esc(line.sku)}</span>` : ""}
              ${line.unit_price_paise !== undefined ? `<span>${formatPaise(line.unit_price_paise)} each</span>` : ""}
            </div>
            <div class="qty-picker">
              <span class="muted">Units to return</span>
              <div class="qty-controls">
                <button type="button" class="qty-btn" data-qty-delta="-1" data-line-id="${esc(line.line_item_id)}" ${qty <= 0 || state.busy ? "disabled" : ""} aria-label="Decrease quantity">&minus;</button>
                <span class="qty-val">${qty}</span>
                <button type="button" class="qty-btn" data-qty-delta="1" data-line-id="${esc(line.line_item_id)}" ${qty >= max || state.busy ? "disabled" : ""} aria-label="Increase quantity">+</button>
              </div>
            </div>
          </div>
        `;
      })
      .join("");

    const reasonOptions = REASONS.map(
      (r) => `<option value="${esc(r.value)}" ${d.reason === r.value ? "selected" : ""}>${esc(r.label)}</option>`
    ).join("");

    return `
      <section class="card">
        <div class="stepper-bar">
          <span class="step-pill current">1. Select Items</span>
          <span>&rarr;</span>
          <span class="step-pill">2. Review GST</span>
          <span>&rarr;</span>
          <span class="step-pill">3. Track</span>
        </div>
        <h1>Return from ${esc(d.order.name)}</h1>
        <p class="muted">Choose the uniform items and quantities you want to send back.</p>

        <form id="requestPreviewForm" novalidate>
          <div class="line-list">${itemsHtml}</div>

          <div class="field">
            <label for="reasonSelect">Reason for return</label>
            <select id="reasonSelect" ${state.busy ? "disabled" : ""}>${reasonOptions}</select>
          </div>

          <div class="field">
            <label for="noteInput">Additional note (optional)</label>
            <textarea id="noteInput" maxlength="500" placeholder="E.g. Collar stitching loose on one shirt" ${state.busy ? "disabled" : ""}>${esc(d.note)}</textarea>
          </div>

          <button type="submit" class="btn btn-primary" ${totalSelected < 1 || state.busy ? "disabled" : ""}>
            ${
              state.busy
                ? `<span class="spinner"></span><span>${esc(state.busyLabel)}</span>`
                : `Review Refund & GST (${totalSelected} unit${totalSelected === 1 ? "" : "s"})`
            }
          </button>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary" id="cancelDraftBtn" ${state.busy ? "disabled" : ""}>Back to My Orders</button>
          </div>
        </form>
      </section>
    `;
  }

  function renderGstBreakdownHtml(refund) {
    if (!refund || !refund.lines) return "";
    const linesHtml = refund.lines
      .map((rl) => {
        const intraState = rl.igst_paise === 0 && (rl.cgst_paise > 0 || rl.sgst_paise > 0);
        const taxRows = intraState
          ? `
              <div class="kv-row"><span>CGST (${rl.gst_rate / 2}%)</span><span class="num">${formatPaise(rl.cgst_paise)}</span></div>
              <div class="kv-row"><span>SGST (${rl.gst_rate / 2}%)</span><span class="num">${formatPaise(rl.sgst_paise)}</span></div>
            `
          : `<div class="kv-row"><span>IGST (${rl.gst_rate}%)</span><span class="num">${formatPaise(rl.igst_paise)}</span></div>`;

        return `
          <div class="gst-box">
            <div class="line-top" style="margin-bottom:6px;">
              <span class="line-name">${esc(lineLabel(rl.line_item_id))} &times; ${rl.quantity}</span>
              <span class="badge info">${rl.gst_rate}% GST</span>
            </div>
            <div class="kv-row"><span>Taxable value (excl. GST)</span><span class="num">${formatPaise(rl.taxable_paise)}</span></div>
            ${taxRows}
            <div class="kv-row total"><span>Line refund (incl. GST)</span><span class="num">${formatPaise(rl.amount_paise)}</span></div>
          </div>
        `;
      })
      .join("");

    return `
      ${linesHtml}
      <div class="grand-box">
        <div>
          <div class="grand-label">Total Refund Amount</div>
          <div style="font-size:11.5px;opacity:0.8;">Shipping is non-refundable</div>
        </div>
        <div class="grand-amount">${formatPaise(refund.amount_paise)}</div>
      </div>
    `;
  }

  function renderReviewScreen() {
    const d = state.draft;
    if (!d || !d.preview) return renderRequestReturnScreen();

    return `
      <section class="card">
        <div class="stepper-bar">
          <span class="step-pill">1. Select Items</span>
          <span>&rarr;</span>
          <span class="step-pill current">2. Review GST</span>
          <span>&rarr;</span>
          <span class="step-pill">3. Track</span>
        </div>
        <h1>Review Refund Breakdown</h1>
        <p class="muted">Order <strong>${esc(d.order.name)}</strong> · Reason: <strong>${esc(reasonLabel(d.reason))}</strong></p>
        ${d.note ? `<p class="muted">Note: “${esc(d.note)}”</p>` : ""}

        ${renderGstBreakdownHtml(d.preview.refund)}

        <p class="muted" style="font-size:12px;">
          Idempotency key <span class="mono">${esc(d.idempotencyKey.slice(0, 8))}…</span> protects you if you tap twice or lose signal.
        </p>

        <button type="button" class="btn btn-primary" id="confirmLodgeBtn" ${state.busy ? "disabled" : ""}>
          ${state.busy ? `<span class="spinner"></span><span>${esc(state.busyLabel)}</span>` : "Confirm & Lodge Return"}
        </button>
        <div class="btn-row">
          <button type="button" class="btn btn-secondary" id="editDraftBtn" ${state.busy ? "disabled" : ""}>Edit Items</button>
        </div>
      </section>
    `;
  }

  function renderTrackTimeline(ticket) {
    const steps = [
      { code: "LODGED", title: "Return Lodged", desc: "Received and awaiting KOTU support approval." },
      { code: "WAREHOUSE_PENDING", title: "Approved · Pickup & Warehouse QC", desc: "Reverse courier pickup and inspection at Faridabad warehouse." },
      { code: "TO_BE_REFUNDED", title: "QC Passed · Queued for Refund", desc: "Approved by warehouse; ready for Razorpay payout." },
      { code: "CLOSED", title: "Refund Issued", desc: ticket.refund_id ? `Paid via Razorpay (${ticket.refund_id}).` : "Paid to original payment method." },
    ];

    if (ticket.status === "REJECTED") {
      const rejEvent = (ticket.history || []).slice().reverse().find((h) => h.to === "REJECTED");
      return `
        <ul class="timeline">
          <li class="done">
            <span class="dot"></span>
            <div class="tl-title">Return Lodged</div>
            <div class="tl-desc">${esc(formatDateTime(ticket.created_at))}</div>
          </li>
          <li class="rejected current">
            <span class="dot"></span>
            <div class="tl-title">Return Declined by Support</div>
            <div class="tl-desc">${rejEvent && rejEvent.note ? `Reason: “${esc(rejEvent.note)}”` : "Items have been restored as returnable on your order."}</div>
          </li>
        </ul>
      `;
    }

    const idx = steps.findIndex((s) => s.code === ticket.status);
    return `
      <ul class="timeline">
        ${steps
          .map((s, i) => {
            let cls = "";
            if (i < idx || ticket.status === "CLOSED") cls = "done";
            else if (i === idx) cls = "current";
            return `
              <li class="${cls}">
                <span class="dot"></span>
                <div class="tl-title">${esc(s.title)}</div>
                <div class="tl-desc">${esc(s.desc)}</div>
              </li>
            `;
          })
          .join("")}
      </ul>
    `;
  }

  function renderTrackScreen() {
    const t = state.activeTicket;
    if (!t) return renderOrdersScreen();

    return `
      <section class="card">
        <div class="order-head">
          <div>
            <div class="order-title">Return Ticket #${esc(t.id)}</div>
            <div class="muted">${esc(t.order_name || `Order ${t.order_id}`)} · ${esc(reasonLabel(t.reason))}</div>
          </div>
          ${statusBadge(t.status)}
        </div>

        ${renderTrackTimeline(t)}

        ${
          t.refund_id
            ? `<div class="banner success" style="margin-top:10px;margin-bottom:0;">
                 <span>Razorpay Refund ID: <strong class="mono">${esc(t.refund_id)}</strong></span>
               </div>`
            : ""
        }

        <div class="btn-row" style="margin-top:12px;">
          <button type="button" class="btn btn-secondary" id="refreshTicketBtn" ${state.busy ? "disabled" : ""}>
            ${state.busy ? "Refreshing…" : "Refresh Status"}
          </button>
          <button type="button" class="btn btn-secondary" id="backToOrdersBtn" ${state.busy ? "disabled" : ""}>My Orders</button>
        </div>
      </section>

      <section class="card">
        <h2>Frozen GST Refund Breakdown</h2>
        <p class="muted">Calculated in integer paise at lodging time (${esc(formatDateTime(t.created_at))}).</p>
        ${renderGstBreakdownHtml(t.refund)}
      </section>
    `;
  }

  // ===================== RENDERING: STAFF DESK =====================
  function renderStaffLogin() {
    return `
      <section class="card">
        <h1>KOTU Staff Desk</h1>
        <p class="muted">Role-based ticket triage, live courier comparison (iThink vs ShipDelight), and Razorpay refunds.</p>
        <form id="staffLoginForm" novalidate>
          <div class="field">
            <label for="staffEmailInput">Staff email</label>
            <input id="staffEmailInput" type="email" autocomplete="username" value="${esc(state.staffEmailInput)}" ${state.busy ? "disabled" : ""} required />
          </div>
          <div class="field">
            <label for="staffPwInput">Password</label>
            <input id="staffPwInput" type="password" autocomplete="current-password" value="${esc(state.staffPasswordInput)}" ${state.busy ? "disabled" : ""} required />
          </div>
          <div class="chip-row">
            <button type="button" class="chip staff-preset" data-role="SUPPORT" ${state.busy ? "disabled" : ""}>SUPPORT</button>
            <button type="button" class="chip staff-preset" data-role="WAREHOUSE" ${state.busy ? "disabled" : ""}>WAREHOUSE</button>
            <button type="button" class="chip staff-preset" data-role="ADMIN" ${state.busy ? "disabled" : ""}>ADMIN</button>
          </div>
          <button type="submit" class="btn btn-primary" ${state.busy ? "disabled" : ""}>
            ${state.busy ? `<span class="spinner"></span><span>${esc(state.busyLabel)}</span>` : "Sign in to Staff Desk"}
          </button>
        </form>
      </section>
    `;
  }

  function renderStaffDetail(t) {
    const role = state.staff.role;
    const canSupportAct = t.status === "LODGED" && (role === "SUPPORT" || role === "ADMIN");
    const canWarehouseQuote = t.status === "WAREHOUSE_PENDING";
    const canWarehouseAdvance = t.status === "WAREHOUSE_PENDING" && (role === "WAREHOUSE" || role === "ADMIN");
    const canAdminRefund = t.status === "TO_BE_REFUNDED" && role === "ADMIN";

    let quotesHtml = "";
    if (state.staffCourierQuotes && state.staffCourierQuotes.ticketId === t.id) {
      const q = state.staffCourierQuotes;
      const rateRows = (q.rates || [])
        .map(
          (r, i) => `
          <div class="courier-row">
            <div>
              <strong>${esc(r.courier)}</strong>
              ${i === 0 ? `<span class="badge ok" style="margin-left:6px;">Cheapest</span>` : ""}
              <div class="muted">ETA ${r.eta_days} day${r.eta_days === 1 ? "" : "s"}</div>
            </div>
            <strong class="num">${formatPaise(r.rate_paise)}</strong>
          </div>
        `
        )
        .join("");
      const unavailRows = (q.unavailable || [])
        .map(
          (u) => `
          <div class="courier-row">
            <span><strong>${esc(u.courier)}</strong></span>
            <span class="badge err">Unavailable (${esc(u.reason)})</span>
          </div>
        `
        )
        .join("");
      quotesHtml = `<div style="margin-top:10px;"><h3>Reverse Pickup Rates (to 121001)</h3>${rateRows}${unavailRows}</div>`;
    }

    return `
      <section class="card">
        <div class="order-head">
          <div>
            <div class="order-title">Ticket #${esc(t.id)} · ${esc(t.order_name || `Order ${t.order_id}`)}</div>
            <div class="muted">${esc(t.customer_phone || "")} · ${esc(reasonLabel(t.reason))}</div>
          </div>
          ${statusBadge(t.status)}
        </div>

        ${t.note ? `<p class="muted">Customer note: “${esc(t.note)}”</p>` : ""}
        ${renderGstBreakdownHtml(t.refund)}
        ${t.refund_id ? `<p class="muted">Razorpay Refund ID: <strong class="mono">${esc(t.refund_id)}</strong></p>` : ""}

        ${
          canSupportAct
            ? `
            <div style="border-top:1px solid var(--border);padding-top:12px;margin-top:10px;">
              <h3>Support Triage</h3>
              <button type="button" class="btn btn-primary" id="approveWarehouseBtn" ${state.busy ? "disabled" : ""}>
                Approve &rarr; WAREHOUSE_PENDING
              </button>
              <div class="field" style="margin-top:12px;">
                <label for="rejectNoteInput">Rejection note (required to reject)</label>
                <input id="rejectNoteInput" type="text" placeholder="E.g. Tags removed on returned item" value="${esc(state.staffRejectNote)}" ${state.busy ? "disabled" : ""} />
              </div>
              <button type="button" class="btn btn-danger" id="rejectTicketBtn" ${state.busy ? "disabled" : ""}>
                Reject Return
              </button>
            </div>
          `
            : ""
        }

        ${
          canWarehouseQuote
            ? `
            <div style="border-top:1px solid var(--border);padding-top:12px;margin-top:10px;">
              <h3>Warehouse & Reverse Logistics</h3>
              <button type="button" class="btn btn-secondary" id="compareCouriersBtn" ${state.busy ? "disabled" : ""}>
                ${state.busy ? "Comparing couriers…" : "Compare iThink & ShipDelight Rates"}
              </button>
              ${quotesHtml}
              ${
                canWarehouseAdvance
                  ? `<button type="button" class="btn btn-primary" id="markRefundableBtn" style="margin-top:10px;" ${state.busy ? "disabled" : ""}>
                       QC Passed &rarr; TO_BE_REFUNDED
                     </button>`
                  : `<p class="muted" style="margin-top:8px;">Sign in as WAREHOUSE or ADMIN to mark QC passed.</p>`
              }
            </div>
          `
            : ""
        }

        ${
          t.status === "TO_BE_REFUNDED"
            ? `
            <div style="border-top:1px solid var(--border);padding-top:12px;margin-top:10px;">
              <h3>Admin Razorpay Payout</h3>
              ${
                canAdminRefund
                  ? `<button type="button" class="btn btn-success" id="issueRefundBtn" ${state.busy ? "disabled" : ""}>
                       ${state.busy ? `<span class="spinner"></span><span>Processing refund…</span>` : `Issue Razorpay Refund (${formatPaise(t.refund.amount_paise)})`}
                     </button>`
                  : `<p class="muted">Only ADMIN can issue the Razorpay refund (current role: ${esc(role)}).</p>`
              }
            </div>
          `
            : ""
        }

        <div class="btn-row" style="margin-top:12px;">
          <button type="button" class="btn btn-secondary" id="closeStaffTicketBtn" ${state.busy ? "disabled" : ""}>Back to Ticket List</button>
        </div>
      </section>
    `;
  }

  function renderStaffDesk() {
    if (!state.staff) return renderStaffLogin();

    const headerBar = `
      <div class="subnav">
        <div>
          <span class="badge info">${esc(state.staff.role)}</span>
          <span class="muted" style="margin-left:6px;">${esc(state.staff.email)}</span>
        </div>
        <button type="button" class="link-btn" id="staffLogoutBtn" ${state.busy ? "disabled" : ""}>Sign out</button>
      </div>
    `;

    if (state.staffSelectedTicket) {
      return `${headerBar}${renderStaffDetail(state.staffSelectedTicket)}`;
    }

    const statuses = ["", "LODGED", "WAREHOUSE_PENDING", "TO_BE_REFUNDED", "CLOSED", "REJECTED"];
    const statusOpts = statuses
      .map((s) => `<option value="${esc(s)}" ${state.staffFilterStatus === s ? "selected" : ""}>${s || "All statuses"}</option>`)
      .join("");

    const rows = (state.staffData.items || [])
      .map(
        (t) => `
        <article class="card">
          <div class="order-head">
            <div>
              <div class="order-title">#${esc(t.id)} · ${esc(t.order_name || `Order ${t.order_id}`)}</div>
              <div class="muted"><span class="mono">${esc(t.customer_phone || "")}</span> · ${esc(formatDateTime(t.created_at))}</div>
            </div>
            ${statusBadge(t.status)}
          </div>
          <div class="kv-row">
            <span>${esc(reasonLabel(t.reason))}</span>
            <strong class="num">${formatPaise(t.refund && t.refund.amount_paise)}</strong>
          </div>
          <button type="button" class="btn btn-secondary staff-open-btn" style="margin-top:10px;" data-ticket-id="${esc(t.id)}" ${state.busy ? "disabled" : ""}>
            Open Ticket
          </button>
        </article>
      `
      )
      .join("");

    return `
      ${headerBar}
      <section class="card">
        <form id="staffFilterForm" class="filter-bar" novalidate>
          <select id="staffStatusSelect" aria-label="Filter by status" ${state.busy ? "disabled" : ""}>${statusOpts}</select>
          <input id="staffSearchInput" type="text" placeholder="Search #KOTU order or phone" value="${esc(state.staffQuery)}" ${state.busy ? "disabled" : ""} />
          <button type="submit" class="btn btn-primary btn-sm" ${state.busy ? "disabled" : ""}>Search</button>
        </form>
        <div class="muted" style="margin-top:8px;">Showing ${(state.staffData.items || []).length} of ${state.staffData.total || 0} ticket(s)</div>
      </section>
      ${rows || `<div class="card center-card"><p class="muted" style="margin:0;">No matching tickets.</p></div>`}
    `;
  }

  // ===================== MAIN RENDER & EVENT WIRING =====================
  function render() {
    dom.modeParentBtn.classList.toggle("active", state.mode === "parent");
    dom.modeParentBtn.setAttribute("aria-selected", state.mode === "parent" ? "true" : "false");
    dom.modeStaffBtn.classList.toggle("active", state.mode === "staff");
    dom.modeStaffBtn.setAttribute("aria-selected", state.mode === "staff" ? "true" : "false");
    dom.shell.classList.toggle("wide", state.mode === "staff");

    if (state.mode === "parent") {
      dom.sessionBadge.textContent = state.customer ? state.customer.phone : "Parent Guest";
      if (!state.customer) {
        dom.root.innerHTML = renderParentLogin();
      } else if (state.parentScreen === "my_returns") {
        dom.root.innerHTML = renderMyReturnsScreen();
      } else if (state.parentScreen === "request") {
        dom.root.innerHTML = renderRequestReturnScreen();
      } else if (state.parentScreen === "review") {
        dom.root.innerHTML = renderReviewScreen();
      } else if (state.parentScreen === "track") {
        dom.root.innerHTML = renderTrackScreen();
      } else {
        dom.root.innerHTML = renderOrdersScreen();
      }
    } else {
      dom.sessionBadge.textContent = state.staff ? `${state.staff.role}` : "Staff Guest";
      dom.root.innerHTML = renderStaffDesk();
    }

    renderBanner();
    wireEvents();
  }

  function wireEvents() {
    // Parent login: request OTP
    const otpReqForm = document.getElementById("otpRequestForm");
    if (otpReqForm) {
      const phoneEl = document.getElementById("phoneInput");
      phoneEl.addEventListener("input", (e) => {
        state.otpPhoneInput = e.target.value;
      });
      const demoBtn = document.getElementById("fillDemoPhoneBtn");
      if (demoBtn) {
        demoBtn.addEventListener("click", () => {
          state.otpPhoneInput = "9000012345";
          render();
        });
      }
      otpReqForm.addEventListener("submit", (e) => {
        e.preventDefault();
        setBanner(null, "");
        runExclusive("Sending OTP…", async () => {
          await apiFetch("/auth/otp/request", { method: "POST", json: { phone: state.otpPhoneInput } });
          state.otpStep = "verify";
          state.otpCodeInput = "";
          setBanner("info", "OTP sent! Enter 123456 when running in test mode.");
        });
      });
    }

    // Parent login: verify OTP
    const otpVerForm = document.getElementById("otpVerifyForm");
    if (otpVerForm) {
      const otpEl = document.getElementById("otpInput");
      otpEl.addEventListener("input", (e) => {
        state.otpCodeInput = e.target.value;
      });
      const fillOtp = document.getElementById("fillTestOtpBtn");
      if (fillOtp) {
        fillOtp.addEventListener("click", () => {
          state.otpCodeInput = "123456";
          render();
        });
      }
      document.getElementById("changePhoneBtn").addEventListener("click", () => {
        state.otpStep = "phone";
        setBanner(null, "");
        render();
      });
      document.getElementById("resendOtpBtn").addEventListener("click", () => {
        setBanner(null, "");
        runExclusive("Resending…", async () => {
          await apiFetch("/auth/otp/request", { method: "POST", json: { phone: state.otpPhoneInput } });
          setBanner("info", "A fresh OTP has been sent.");
        });
      });
      otpVerForm.addEventListener("submit", (e) => {
        e.preventDefault();
        setBanner(null, "");
        runExclusive("Verifying…", async () => {
          const res = await apiFetch("/auth/otp/verify", {
            method: "POST",
            json: { phone: state.otpPhoneInput, otp: state.otpCodeInput },
          });
          state.customer = { phone: state.otpPhoneInput.trim(), token: res.token };
          saveJson(STORE_CUSTOMER, state.customer);
          state.parentScreen = "orders";
          await refreshParentOrders();
        });
      });
    }

    // Parent nav tabs
    const navOrdersBtn = document.getElementById("navOrdersBtn");
    if (navOrdersBtn) {
      navOrdersBtn.addEventListener("click", () => {
        state.parentScreen = "orders";
        setBanner(null, "");
        render();
      });
    }
    const navReturnsBtn = document.getElementById("navReturnsBtn");
    if (navReturnsBtn) {
      navReturnsBtn.addEventListener("click", () => {
        state.parentScreen = "my_returns";
        setBanner(null, "");
        render();
      });
    }
    const parentLogoutBtn = document.getElementById("parentLogoutBtn");
    if (parentLogoutBtn) {
      parentLogoutBtn.addEventListener("click", () => {
        state.customer = null;
        state.orders = [];
        state.myTickets = [];
        state.draft = null;
        state.activeTicket = null;
        state.otpStep = "phone";
        saveJson(STORE_CUSTOMER, null);
        setBanner(null, "");
        render();
      });
    }

    const reloadOrdersBtn = document.getElementById("reloadOrdersBtn");
    if (reloadOrdersBtn) {
      reloadOrdersBtn.addEventListener("click", () => {
        setBanner(null, "");
        runExclusive("Refreshing…", refreshParentOrders);
      });
    }

    // Start return on an order
    document.querySelectorAll(".start-return-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const oid = Number(btn.getAttribute("data-order-id"));
        const order = state.orders.find((o) => o.order_id === oid);
        if (!order) return;
        const quantities = {};
        const eligible = (order.lines || []).filter((l) => l.eligible && l.returnable_quantity > 0);
        eligible.forEach((l, idx) => {
          quantities[l.line_item_id] = idx === 0 ? 1 : 0;
        });
        state.draft = {
          order,
          quantities,
          reason: "WRONG_SIZE",
          note: "",
          preview: null,
          idempotencyKey: makeUuid(),
        };
        state.parentScreen = "request";
        setBanner(null, "");
        render();
      });
    });

    // Open existing ticket from My Returns
    document.querySelectorAll(".open-ticket-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = btn.getAttribute("data-ticket-id");
        setBanner(null, "");
        runExclusive("Loading ticket…", () => loadParentTicket(tid));
      });
    });

    // Request return form controls
    document.querySelectorAll("[data-qty-delta]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!state.draft) return;
        const lineId = Number(btn.getAttribute("data-line-id"));
        const delta = Number(btn.getAttribute("data-qty-delta"));
        const line = (state.draft.order.lines || []).find((l) => l.line_item_id === lineId);
        if (!line) return;
        const next = Math.max(0, Math.min(line.returnable_quantity, (state.draft.quantities[lineId] || 0) + delta));
        state.draft.quantities[lineId] = next;
        state.draft.idempotencyKey = makeUuid(); // new selection => new idempotency key
        render();
      });
    });

    const reasonSelect = document.getElementById("reasonSelect");
    if (reasonSelect) {
      reasonSelect.addEventListener("change", (e) => {
        if (!state.draft) return;
        state.draft.reason = e.target.value;
        state.draft.idempotencyKey = makeUuid();
      });
    }
    const noteInput = document.getElementById("noteInput");
    if (noteInput) {
      noteInput.addEventListener("input", (e) => {
        if (!state.draft) return;
        state.draft.note = e.target.value;
        state.draft.idempotencyKey = makeUuid();
      });
    }
    const cancelDraftBtn = document.getElementById("cancelDraftBtn");
    if (cancelDraftBtn) {
      cancelDraftBtn.addEventListener("click", () => {
        state.draft = null;
        state.parentScreen = "orders";
        setBanner(null, "");
        render();
      });
    }

    const previewForm = document.getElementById("requestPreviewForm");
    if (previewForm) {
      previewForm.addEventListener("submit", (e) => {
        e.preventDefault();
        if (!state.draft) return;
        const items = Object.entries(state.draft.quantities)
          .filter(([, q]) => q > 0)
          .map(([lid, q]) => ({ line_item_id: Number(lid), quantity: q }));
        if (!items.length) {
          setBanner("error", "Select at least 1 unit to return.");
          return;
        }
        setBanner(null, "");
        runExclusive("Calculating GST refund…", async () => {
          const payload = {
            order_id: state.draft.order.order_id,
            type: "RETURN",
            reason: state.draft.reason,
            items,
          };
          if (state.draft.note.trim()) payload.note = state.draft.note.trim();
          state.draft.preview = await apiFetch("/tickets/preview", {
            method: "POST",
            token: state.customer.token,
            json: payload,
          });
          state.parentScreen = "review";
        });
      });
    }

    // Review screen actions
    const editDraftBtn = document.getElementById("editDraftBtn");
    if (editDraftBtn) {
      editDraftBtn.addEventListener("click", () => {
        state.parentScreen = "request";
        setBanner(null, "");
        render();
      });
    }

    const confirmLodgeBtn = document.getElementById("confirmLodgeBtn");
    if (confirmLodgeBtn) {
      confirmLodgeBtn.addEventListener("click", () => {
        if (!state.draft) return;
        const items = Object.entries(state.draft.quantities)
          .filter(([, q]) => q > 0)
          .map(([lid, q]) => ({ line_item_id: Number(lid), quantity: q }));
        const payload = {
          order_id: state.draft.order.order_id,
          type: "RETURN",
          reason: state.draft.reason,
          items,
        };
        if (state.draft.note.trim()) payload.note = state.draft.note.trim();

        setBanner(null, "");
        runExclusive("Lodging return…", async () => {
          const ticket = await apiFetch("/tickets", {
            method: "POST",
            token: state.customer.token,
            idempotencyKey: state.draft.idempotencyKey,
            json: payload,
          });
          state.activeTicket = ticket;
          state.draft = null;
          state.parentScreen = "track";
          await refreshParentOrders();
          setBanner("success", `Return Ticket #${ticket.id} lodged!`);
        });
      });
    }

    // Track screen actions
    const refreshTicketBtn = document.getElementById("refreshTicketBtn");
    if (refreshTicketBtn) {
      refreshTicketBtn.addEventListener("click", () => {
        if (!state.activeTicket) return;
        setBanner(null, "");
        runExclusive("Refreshing…", async () => {
          await loadParentTicket(state.activeTicket.id);
          await refreshParentOrders();
        });
      });
    }
    const backToOrdersBtn = document.getElementById("backToOrdersBtn");
    if (backToOrdersBtn) {
      backToOrdersBtn.addEventListener("click", () => {
        state.parentScreen = "orders";
        setBanner(null, "");
        render();
      });
    }

    // ===================== STAFF EVENTS =====================
    const staffLoginForm = document.getElementById("staffLoginForm");
    if (staffLoginForm) {
      document.getElementById("staffEmailInput").addEventListener("input", (e) => {
        state.staffEmailInput = e.target.value;
      });
      document.getElementById("staffPwInput").addEventListener("input", (e) => {
        state.staffPasswordInput = e.target.value;
      });
      document.querySelectorAll(".staff-preset").forEach((chip) => {
        chip.addEventListener("click", () => {
          const presets = {
            SUPPORT: ["support@kotu.test", "Support@123"],
            WAREHOUSE: ["warehouse@kotu.test", "Warehouse@123"],
            ADMIN: ["admin@kotu.test", "Admin@123"],
          };
          const p = presets[chip.getAttribute("data-role")];
          if (p) {
            state.staffEmailInput = p[0];
            state.staffPasswordInput = p[1];
            render();
          }
        });
      });
      staffLoginForm.addEventListener("submit", (e) => {
        e.preventDefault();
        setBanner(null, "");
        runExclusive("Signing in…", async () => {
          const res = await apiFetch("/auth/staff/login", {
            method: "POST",
            json: { email: state.staffEmailInput, password: state.staffPasswordInput },
          });
          state.staff = { email: state.staffEmailInput.trim(), role: res.role, token: res.token };
          saveJson(STORE_STAFF, state.staff);
          state.staffSelectedTicket = null;
          await refreshStaffTickets();
        });
      });
    }

    const staffLogoutBtn = document.getElementById("staffLogoutBtn");
    if (staffLogoutBtn) {
      staffLogoutBtn.addEventListener("click", () => {
        state.staff = null;
        state.staffSelectedTicket = null;
        state.staffCourierQuotes = null;
        saveJson(STORE_STAFF, null);
        setBanner(null, "");
        render();
      });
    }

    const staffFilterForm = document.getElementById("staffFilterForm");
    if (staffFilterForm) {
      document.getElementById("staffStatusSelect").addEventListener("change", (e) => {
        state.staffFilterStatus = e.target.value;
        state.staffPage = 1;
        runExclusive("Filtering…", refreshStaffTickets);
      });
      document.getElementById("staffSearchInput").addEventListener("input", (e) => {
        state.staffQuery = e.target.value;
      });
      staffFilterForm.addEventListener("submit", (e) => {
        e.preventDefault();
        state.staffPage = 1;
        setBanner(null, "");
        runExclusive("Searching…", refreshStaffTickets);
      });
    }

    document.querySelectorAll(".staff-open-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tid = btn.getAttribute("data-ticket-id");
        setBanner(null, "");
        runExclusive("Opening ticket…", async () => {
          state.staffSelectedTicket = await apiFetch(`/tickets/${encodeURIComponent(tid)}`, {
            token: state.staff.token,
          });
          state.staffCourierQuotes = null;
          state.staffRejectNote = "";
        });
      });
    });

    const closeStaffTicketBtn = document.getElementById("closeStaffTicketBtn");
    if (closeStaffTicketBtn) {
      closeStaffTicketBtn.addEventListener("click", () => {
        state.staffSelectedTicket = null;
        state.staffCourierQuotes = null;
        setBanner(null, "");
        runExclusive("Loading list…", refreshStaffTickets);
      });
    }

    const approveWarehouseBtn = document.getElementById("approveWarehouseBtn");
    if (approveWarehouseBtn) {
      approveWarehouseBtn.addEventListener("click", () => {
        const tid = state.staffSelectedTicket.id;
        setBanner(null, "");
        runExclusive("Approving…", async () => {
          state.staffSelectedTicket = await apiFetch(`/staff/tickets/${tid}/transition`, {
            method: "POST",
            token: state.staff.token,
            json: { to: "WAREHOUSE_PENDING" },
          });
          setBanner("success", `Ticket #${tid} moved to WAREHOUSE_PENDING.`);
        });
      });
    }

    const rejectNoteInput = document.getElementById("rejectNoteInput");
    if (rejectNoteInput) {
      rejectNoteInput.addEventListener("input", (e) => {
        state.staffRejectNote = e.target.value;
      });
    }

    const rejectTicketBtn = document.getElementById("rejectTicketBtn");
    if (rejectTicketBtn) {
      rejectTicketBtn.addEventListener("click", () => {
        const tid = state.staffSelectedTicket.id;
        setBanner(null, "");
        runExclusive("Rejecting…", async () => {
          state.staffSelectedTicket = await apiFetch(`/staff/tickets/${tid}/transition`, {
            method: "POST",
            token: state.staff.token,
            json: { to: "REJECTED", note: state.staffRejectNote },
          });
          setBanner("info", `Ticket #${tid} rejected; items restored to customer's returnable balance.`);
        });
      });
    }

    const compareCouriersBtn = document.getElementById("compareCouriersBtn");
    if (compareCouriersBtn) {
      compareCouriersBtn.addEventListener("click", () => {
        const tid = state.staffSelectedTicket.id;
        setBanner(null, "");
        runExclusive("Comparing couriers…", async () => {
          const quotes = await apiFetch(`/staff/tickets/${tid}/courier-rates`, { token: state.staff.token });
          state.staffCourierQuotes = Object.assign({ ticketId: tid }, quotes);
        });
      });
    }

    const markRefundableBtn = document.getElementById("markRefundableBtn");
    if (markRefundableBtn) {
      markRefundableBtn.addEventListener("click", () => {
        const tid = state.staffSelectedTicket.id;
        setBanner(null, "");
        runExclusive("Updating…", async () => {
          state.staffSelectedTicket = await apiFetch(`/staff/tickets/${tid}/transition`, {
            method: "POST",
            token: state.staff.token,
            json: { to: "TO_BE_REFUNDED" },
          });
          setBanner("success", `Ticket #${tid} ready for ADMIN refund.`);
        });
      });
    }

    const issueRefundBtn = document.getElementById("issueRefundBtn");
    if (issueRefundBtn) {
      issueRefundBtn.addEventListener("click", () => {
        const tid = state.staffSelectedTicket.id;
        if (!state.staffRefundKeys[tid]) {
          state.staffRefundKeys[tid] = makeUuid();
        }
        setBanner(null, "");
        runExclusive("Refunding via Razorpay…", async () => {
          state.staffSelectedTicket = await apiFetch(`/staff/tickets/${tid}/refund`, {
            method: "POST",
            token: state.staff.token,
            idempotencyKey: state.staffRefundKeys[tid],
          });
          setBanner("success", `Refund ${state.staffSelectedTicket.refund_id} processed! Ticket CLOSED.`);
        });
      });
    }
  }

  // Top-level mode switchers
  dom.modeParentBtn.addEventListener("click", () => {
    if (state.mode === "parent" || state.busy) return;
    state.mode = "parent";
    setBanner(null, "");
    if (state.customer && !state.ordersLoaded) {
      runExclusive("Loading orders…", refreshParentOrders);
    } else {
      render();
    }
  });

  dom.modeStaffBtn.addEventListener("click", () => {
    if (state.mode === "staff" || state.busy) return;
    state.mode = "staff";
    setBanner(null, "");
    if (state.staff) {
      runExclusive("Loading tickets…", refreshStaffTickets);
    } else {
      render();
    }
  });

  dom.brandHome.addEventListener("click", () => {
    if (state.busy) return;
    setBanner(null, "");
    if (state.mode === "parent" && state.customer) {
      state.parentScreen = "orders";
    } else if (state.mode === "staff" && state.staff) {
      state.staffSelectedTicket = null;
    }
    render();
  });

  // Initial boot
  if (state.customer) {
    runExclusive("Loading your orders…", refreshParentOrders);
  } else {
    render();
  }
})();

