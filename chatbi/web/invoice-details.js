export function createInvoiceDetails({ money, scopeLabel }) {
  const byId = (id) => document.getElementById(id);
  const drawer = byId("invoice-drawer");
  const tabs = byId("invoice-periods");
  const summary = byId("invoice-summary");
  const table = byId("invoice-table");
  const rows = byId("invoice-rows");
  const notice = byId("invoice-notice");
  const retry = byId("invoice-retry");
  const pagination = byId("invoice-pagination");
  const previousPage = byId("invoice-page-previous");
  const nextPage = byId("invoice-page-next");
  let source = null;
  let period = "current";
  let page = 1;
  let opener = null;
  let request = null;

  function showNotice(message, canRetry = false) {
    notice.textContent = message;
    notice.hidden = !message;
    retry.hidden = !canRetry;
  }

  function renderScope() {
    const months = { current: source.context.month, previous: source.previous_month };
    byId("invoice-scope").textContent = months[period] + " · " + scopeLabel(source.context) + " · 英镑（GBP）";
    tabs.replaceChildren();
    for (const [value, label] of [["current", "本月"], ["previous", "上月"]]) {
      if (!months[value] || source.totals[value] === undefined) continue;
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "invoice-period";
      tab.textContent = label + " " + months[value];
      tab.setAttribute("aria-pressed", String(value === period));
      tab.addEventListener("click", () => {
        if (period === value) return;
        period = value;
        page = 1;
        renderScope();
        tabs.querySelector('[aria-pressed="true"]').focus();
        loadDetails();
      });
      tabs.append(tab);
    }
  }

  function render(data) {
    byId("invoice-expected").textContent = money(data.expected_total);
    byId("invoice-total").textContent = money(data.display_total);
    byId("invoice-count").textContent = String(data.row_count) + " 行";
    byId("invoice-signed").textContent = "退货行合计 " + money(data.signed_total);
    summary.hidden = false;

    const itemRows = data.rows.map((item) => {
      const row = document.createElement("tr");
      const invoice = document.createElement("th");
      invoice.scope = "row";
      invoice.textContent = item.invoice;
      row.append(invoice);
      for (const value of [
        item.invoice_date, item.sku, item.name, item.country, item.quantity,
        money(item.unit_price), money(item.amount), "退货",
      ]) {
        const cell = document.createElement("td");
        cell.textContent = value ?? "—";
        row.append(cell);
      }
      return row;
    });
    rows.replaceChildren(...itemRows);
    table.hidden = itemRows.length === 0;
    pagination.hidden = data.page_count <= 1;
    byId("invoice-page-label").textContent = "第 " + data.page + " / " + data.page_count + " 页";
    previousPage.disabled = data.page <= 1;
    nextPage.disabled = data.page >= data.page_count;

    if (!data.reconciled) showNotice("未对账：本次明细汇总与原回答金额不一致。", true);
    else if (data.row_count === 0) showNotice("该期间没有匹配的退货明细。");
    else showNotice("已对账 · 明细汇总与原回答一致");
  }

  async function loadDetails({ keepSummary = false } = {}) {
    request?.abort();
    const active = new AbortController();
    request = active;
    drawer.setAttribute("aria-busy", "true");
    showNotice("正在读取退货发票明细…");
    if (!keepSummary) summary.hidden = true;
    table.hidden = true;
    pagination.hidden = true;
    rows.replaceChildren();
    try {
      const response = await fetch("/api/invoice-details", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source, period, page }), signal: active.signal,
      });
      const data = await response.json();
      if (request !== active) return;
      if (data.status === "detail_open") render(data);
      else showNotice(data.message ?? "明细查询失败，请按原回答条件重试。", true);
    } catch {
      if (request === active) showNotice("明细查询失败，请按原回答条件重试。", true);
    } finally {
      if (request === active) drawer.setAttribute("aria-busy", "false");
    }
  }

  byId("invoice-close").addEventListener("click", () => drawer.close());
  drawer.addEventListener("close", () => {
    if (drawer.open) return;
    request?.abort();
    request = null;
    drawer.setAttribute("aria-busy", "false");
    opener?.focus();
  });
  previousPage.addEventListener("click", () => {
    page -= 1;
    loadDetails({ keepSummary: true });
  });
  nextPage.addEventListener("click", () => {
    page += 1;
    loadDetails({ keepSummary: true });
  });
  retry.addEventListener("click", () => loadDetails());

  return {
    open(snapshot, selectedPeriod, trigger) {
      source = snapshot;
      period = selectedPeriod;
      page = 1;
      opener = trigger;
      renderScope();
      if (!drawer.open) drawer.showModal();
      loadDetails();
    },
  };
}
