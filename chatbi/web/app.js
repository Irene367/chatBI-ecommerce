import { createConversation } from "./conversation.js";
import { createInvoiceDetails } from "./invoice-details.js";

const byId = (id) => document.getElementById(id);
const form = byId("filters");
const month = byId("month");
const country = byId("country");
const sku = byId("sku");
const picker = byId("sku-picker");
const list = byId("sku-options");
const noMatches = byId("sku-empty");
const clearSku = byId("sku-clear");
const apply = byId("apply");
const results = byId("results");
const notice = byId("notice");
const retry = byId("retry");

const gbp = new Intl.NumberFormat("en-GB", { style: "currency", currency: "GBP" });
let products = new Map();
let selectedSku = "";
let matches = [];
let activeIndex = -1;
let lastScope = null;
let busy = false;

function tone(value) {
  return Number(value) < 0 ? "negative" : Number(value) > 0 ? "positive" : "neutral";
}

function money(value, signed = false) {
  const number = Number(value);
  const prefix = number < 0 ? "−" : signed && number > 0 ? "+" : "";
  return prefix + gbp.format(Math.abs(number));
}

function monthLabel(value) {
  const [year, selectedMonth] = value.split("-");
  return year + " 年 " + Number(selectedMonth) + " 月";
}

function scopeLabel({ country: market, sku: code }) {
  const product = products.get(code);
  return (market || "全市场") + " · " + (product ? product.label : (code || "全部商品"));
}

function showNotice(message, canRetry = false) {
  byId("notice-text").textContent = message;
  retry.hidden = !canRetry;
  notice.hidden = false;
}

function collapseSkus() {
  list.hidden = true;
  noMatches.hidden = true;
  activeIndex = -1;
  sku.setAttribute("aria-expanded", "false");
  sku.removeAttribute("aria-activedescendant");
}

function highlightSku(index) {
  activeIndex = index;
  for (const [position, option] of [...list.children].entries()) {
    option.setAttribute("aria-selected", String(position === index));
  }
  const option = list.children[index];
  sku.setAttribute("aria-activedescendant", option.id);
  option.scrollIntoView({ block: "nearest" });
}

function chooseSku(product) {
  selectedSku = product?.code ?? "";
  sku.value = product?.label ?? "";
  clearSku.hidden = !sku.value;
  sku.setCustomValidity("");
  collapseSkus();
}

function openSkus() {
  if (sku.disabled) return;
  const term = selectedSku ? "" : sku.value.trim().toLowerCase();
  matches = [];
  for (const product of products.values()) {
    if (!term || product.search.includes(term)) matches.push(product);
    if (matches.length === 12) break;
  }
  activeIndex = -1;
  sku.removeAttribute("aria-activedescendant");
  const items = matches.map((product, index) => {
    const option = document.createElement("li");
    option.id = "sku-option-" + index;
    option.setAttribute("role", "option");
    option.setAttribute("aria-selected", "false");
    const code = document.createElement("span");
    code.className = "sku-code";
    code.textContent = product.code;
    const name = document.createElement("span");
    name.className = "sku-name";
    name.textContent = product.name || product.code;
    option.append(code, name);
    option.addEventListener("mousedown", (event) => event.preventDefault());
    option.addEventListener("click", () => chooseSku(product));
    return option;
  });
  list.replaceChildren(...items);
  list.hidden = items.length === 0;
  noMatches.hidden = !list.hidden;
  sku.setAttribute("aria-expanded", String(!list.hidden));
}

sku.addEventListener("focus", openSkus);
sku.addEventListener("input", () => {
  selectedSku = "";
  clearSku.hidden = !sku.value;
  sku.setCustomValidity("");
  openSkus();
});
sku.addEventListener("keydown", (event) => {
  if (event.key === "Escape" || event.key === "Tab") {
    collapseSkus();
  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (list.hidden) openSkus();
    if (!matches.length) return;
    const next = event.key === "ArrowDown"
      ? (activeIndex + 1) % matches.length
      : (activeIndex <= 0 ? matches.length - 1 : activeIndex - 1);
    highlightSku(next);
  } else if (event.key === "Enter" && !list.hidden && activeIndex >= 0) {
    event.preventDefault();
    chooseSku(matches[activeIndex]);
  }
});
document.addEventListener("pointerdown", (event) => {
  if (!picker.contains(event.target)) collapseSkus();
});
clearSku.addEventListener("click", () => {
  chooseSku(null);
  sku.focus();
});

function renderTable(data) {
  for (const [key, id, label] of [
    ["previous", "prev-column", "上月"], ["current", "curr-column", "本月"],
  ]) {
    const period = key === "previous" ? data.previous_month : data.context.month;
    byId(id).textContent = label + " " + period + (data[key].has_records ? "" : "（无交易）");
  }
  const metrics = [
    ["gross_sales", "毛销售额", "gross_delta"],
    ["return_deduction", "退货冲减额", "return_delta"],
    ["net_sales", "净销售额", "net_delta"],
  ];
  const rows = metrics.map(([metric, title, delta]) => {
    const row = document.createElement("tr");
    const header = document.createElement("th");
    header.scope = "row";
    header.textContent = title;
    row.append(header);
    for (const amount of [data.previous[metric], data.current[metric]]) {
      const cell = document.createElement("td");
      cell.textContent = money(amount);
      row.append(cell);
    }
    const change = document.createElement("td");
    change.textContent = money(data[delta], true);
    change.dataset.tone = tone(delta === "return_delta" ? data.return_impact : data[delta]);
    row.append(change);
    return row;
  });
  byId("comparison").replaceChildren(...rows);
}

function rankingAmount(amount, hasRecords) {
  const cell = document.createElement("td");
  const value = document.createElement("span");
  value.className = "ranking-money";
  value.textContent = money(amount);
  cell.append(value);
  if (!hasRecords) {
    const marker = document.createElement("small");
    marker.className = "ranking-muted";
    marker.textContent = "无交易";
    cell.append(marker);
  }
  return cell;
}

function renderRanking(ranking, data) {
  const tbody = byId("ranking-rows");
  const table = byId("ranking-table");
  const message = byId("ranking-message");
  const hasRows = ranking?.status === "answer" && ranking.rows.length > 0;
  table.hidden = !hasRows;
  message.hidden = hasRows;
  byId("ranking-retry").hidden = Boolean(ranking && ranking.status !== "query_error");

  if (!hasRows) {
    tbody.replaceChildren();
    byId("ranking-message-text").textContent = ranking?.message || "商品排行查询失败，请重试。";
    return;
  }

  byId("ranking-prev-column").textContent = "上月 " + data.previous_month;
  byId("ranking-curr-column").textContent = "本月 " + data.context.month;
  tbody.replaceChildren(...rankingRows(ranking.rows, chat.selectSku));
}

function rankingRows(items, selectSku) {
  return items.map((item) => {
    const row = document.createElement("tr");
    const rank = document.createElement("td");
    rank.className = "ranking-position";
    rank.textContent = item.rank;

    const product = document.createElement("th");
    product.scope = "row";
    if (item.name !== item.key) {
      const name = document.createElement("span");
      name.className = "ranking-name";
      name.textContent = item.name;
      product.append(name);
    }
    const skuCode = document.createElement("span");
    skuCode.className = "ranking-sku";
    skuCode.textContent = item.key;
    product.append(skuCode);
    const follow = document.createElement("button");
    follow.type = "button";
    follow.className = "ask-product";
    follow.textContent = "追问此商品";
    follow.setAttribute("aria-label", "追问此商品 " + item.key);
    follow.addEventListener("click", () => selectSku(item.key));
    product.append(follow);

    const delta = document.createElement("td");
    delta.className = "ranking-delta";
    delta.textContent = money(item.delta, true);
    delta.dataset.tone = tone(item.delta);
    row.append(rank, product, rankingAmount(item.previous, item.previous_has_records),
      rankingAmount(item.current, item.current_has_records), delta);
    return row;
  });
}

function renderResult(data) {
  byId("current-period").textContent = monthLabel(data.context.month);
  byId("previous-period").textContent = monthLabel(data.previous_month);
  byId("net-current").textContent = money(data.current.net_sales);
  byId("net-previous").textContent = money(data.previous.net_sales);
  const netDelta = byId("net-delta");
  netDelta.textContent = money(data.net_delta, true);
  netDelta.dataset.tone = tone(data.net_delta);
  byId("scope-label").textContent = scopeLabel(data.context) + " · 英镑（GBP）";
  renderTable(data);
  renderRanking(data.product_ranking, data);

  const scale = Math.max(Math.abs(Number(data.gross_delta)), Math.abs(Number(data.return_impact)));
  for (const [value, label, chart] of [
    [data.gross_delta, "gross-change", "gross-bar"],
    [data.return_impact, "return-impact", "impact-bar"],
  ]) {
    const numeric = Number(value);
    const width = scale ? 50 * Math.abs(numeric) / scale : 0;
    const bar = byId(chart);
    bar.style.width = width + "%";
    bar.style.left = (numeric < 0 ? 50 - width : 50) + "%";
    bar.dataset.tone = tone(value);
    byId(label).textContent = money(value, true);
    byId(label).dataset.tone = tone(value);
  }
  results.hidden = false;
  notice.hidden = true;
}

async function request(path) {
  const response = await fetch(path);
  const body = await response.json();
  if (!response.ok && !body.message) throw new Error("查询失败，请重试。");
  return body;
}

async function runQuery(scope) {
  if (busy) return;
  lastScope = scope;
  busy = true;
  apply.disabled = true;
  results.hidden = true;
  results.setAttribute("aria-busy", "true");
  showNotice("正在查询月度数据…");
  try {
    const parameters = new URLSearchParams({ month: scope.month });
    if (scope.country) parameters.set("country", scope.country);
    if (scope.sku) parameters.set("sku", scope.sku);
    const data = await request("/api/monthly?" + parameters);
    if (data.status === "answer" || data.status === "no_data") chat.applyDashboard(data.context);
    if (data.status === "answer") {
      renderResult(data);
      return;
    }
    if (data.status === "no_data") {
      showNotice(monthLabel(scope.month) + "与上月 · " + scopeLabel(scope) + "。两个月均无记录。");
    } else {
      showNotice(data.message || "查询失败，请重试。", data.status === "query_error");
    }
  } catch {
    showNotice("无法连接月度查询，请重试。", true);
  } finally {
    busy = false;
    apply.disabled = false;
    results.setAttribute("aria-busy", "false");
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!selectedSku && sku.value.trim()) {
    const exact = products.get(sku.value.trim().toUpperCase());
    if (!exact) {
      sku.setCustomValidity("请从下拉选项选择商品，或输入完整 SKU。");
      sku.reportValidity();
      return;
    }
    chooseSku(exact);
  }
  collapseSkus();
  runQuery({ month: month.value, country: country.value, sku: selectedSku });
});

async function initialize() {
  showNotice("正在读取筛选选项…");
  try {
    const data = await request("/api/filters");
    if (!data.months) {
      showNotice(data.message || "筛选选项加载失败，请重试。", true);
      return;
    }
    for (const value of data.months) month.add(new Option(monthLabel(value), value));
    month.value = data.default_month;
    for (const market of data.countries) country.add(new Option(market, market));
    products = new Map(data.skus.map(({ code, name }) => {
      const label = name ? code + " · " + name : code;
      return [code, { code, name, label, search: label.toLowerCase() }];
    }));
    for (const control of [month, country, sku]) control.disabled = false;
    await runQuery({ month: month.value, country: "", sku: "" });
  } catch {
    showNotice("无法读取筛选选项，请重试。", true);
  }
}

byId("ranking-retry").addEventListener("click", () => {
  if (lastScope) runQuery(lastScope);
});

retry.addEventListener("click", () => {
  if (lastScope) runQuery(lastScope);
  else initialize();
});
const invoiceDetails = createInvoiceDetails({ money, scopeLabel });
const chat = createConversation({ money, monthLabel, scopeLabel, rankingRows, openInvoiceDetails: invoiceDetails.open });
initialize();
