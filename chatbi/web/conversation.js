export function createConversation({ money, monthLabel, scopeLabel, rankingRows, openInvoiceDetails }) {
  const byId = (id) => document.getElementById(id);
  const panel = byId("chat");
  const form = byId("chat-form");
  const input = byId("chat-question");
  const send = byId("chat-send");
  const reset = byId("chat-new");
  const history = byId("chat-history");
  const chips = byId("chat-scope");
  const status = byId("chat-status");
  const metricLabels = {
    net_sales: "单月净销售额",
    gross_sales: "单月毛销售额",
    return_deduction: "单月退货冲减额",
  };
  let dashboard = { month: "2010-02", country: null, sku: null };
  let state = null;
  let revision = 0;
  let busy = false;
  let answerNumber = 0;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function renderScope() {
    const scope = state?.context ?? dashboard;
    chips.replaceChildren();
    for (const [field, label] of [
      ["month", "月份 · " + monthLabel(scope.month)],
      ["country", "国家 · " + (scope.country || "全市场")],
      ["sku", "商品 · " + (scope.sku || "全部商品")],
    ]) {
      const chip = element("span", "chat-chip", label);
      chip.dataset.field = field;
      if (field !== "month" && scope[field]) {
        const remove = element("button", "chat-chip-remove", "×");
        remove.type = "button";
        remove.disabled = busy;
        remove.setAttribute("aria-label", field === "country" ? "移除国家筛选" : "移除商品筛选");
        remove.addEventListener("click", () => transition({ action: "remove_filter", field }));
        chip.append(remove);
      }
      chips.append(chip);
    }
  }

  function renderBusy(value) {
    busy = value;
    send.disabled = busy;
    reset.disabled = busy;
    history.setAttribute("aria-busy", String(busy));
    for (const button of document.querySelectorAll(".ask-product, .chat-entry button")) {
      button.disabled = busy;
    }
    renderScope();
  }

  function showStatus(message) {
    status.textContent = message;
    status.hidden = !message;
  }

  function addEntry(entry) {
    history.hidden = false;
    history.append(entry);
    history.scrollTop = history.scrollHeight;
  }

  function retryButton(action) {
    const snapshotRevision = revision;
    const button = element("button", "chat-secondary", "重试");
    button.type = "button";
    button.addEventListener("click", () => {
      if (revision !== snapshotRevision) {
        showStatus("会话或筛选已有更新，请按当前条件重新提问。");
        return;
      }
      action();
    });
    return button;
  }

  function resultTitle(response) {
    const query = response.query_spec ?? response.query;
    if (query?.kind === "ranking") return "商品拖累排行";
    if (query?.kind === "metric") return metricLabels[query.metric];
    if (query?.focus === "return_impact") return "退货变化对净额的影响";
    if (query?.focus === "return_delta") return "退货冲减额环比";
    return query ? "月度净销售额拆解" : "问数";
  }

  function answerScope(response) {
    const spec = response.query_spec;
    const scope = spec?.context ?? response.query_context ?? response.context;
    if (!scope?.month) return "";
    const previous = spec ? spec.previous_month : response.result?.previous_month;
    const currency = spec?.currency ?? response.result?.currency;
    return monthLabel(scope.month) + (previous ? " 对比 " + monthLabel(previous) : "")
      + " · " + scopeLabel(scope) + (currency ? " · " + currency : "");
  }

  function addRanking(answer, result) {
    if (!result.rows.length) {
      answer.append(element("p", "chat-explanation", result.message));
      return;
    }
    const wrap = element("div", "table-wrap");
    const table = element("table", "ranking chat-ranking");
    table.setAttribute("aria-label", "问数商品拖累排行");
    const thead = element("thead");
    const headings = element("tr");
    for (const label of ["名次", "商品 / SKU", "上月", "本月", "环比差额"]) {
      const cell = element("th", "", label);
      cell.scope = "col";
      headings.append(cell);
    }
    thead.append(headings);
    const tbody = element("tbody");
    tbody.append(...rankingRows(result.rows, selectSku));
    table.append(thead, tbody);
    wrap.append(table);
    answer.append(wrap);
  }

  function returnSnapshot(response) {
    const result = response.result;
    const spec = response.query_spec;
    if (response.status !== "answer" || spec?.currency !== "GBP") return null;
    const validAmount = (amount) => typeof amount === "string" && /^[0-9]+\.[0-9]{2}$/.test(amount);
    const totals = {};
    if (result.kind === "metric" && result.metric === "return_deduction" && validAmount(result.value)) {
      totals.current = result.value;
    } else if (result.kind === "breakdown" || result.kind === "comparison") {
      if (validAmount(result.current?.return_deduction)) totals.current = result.current.return_deduction;
      if (spec.previous_month && validAmount(result.previous?.return_deduction)) totals.previous = result.previous.return_deduction;
    }
    if (!Object.keys(totals).length) return null;
    return {
      answer_id: "answer-" + answerNumber,
      context: { ...spec.context }, currency: spec.currency,
      previous_month: spec.previous_month, totals,
    };
  }

  function drillableAmount(snapshot, period, text, label, className = "", fallbackTag = "span") {
    if (!snapshot || snapshot.totals[period] === undefined) return element(fallbackTag, className, text);
    const button = element("button", (className + " invoice-amount").trim(), text);
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.addEventListener("click", () => openInvoiceDetails(snapshot, period, button));
    return button;
  }

  function returnAmounts(result, snapshot) {
    const text = element("p", "chat-explanation");
    text.append("退货冲减额 · 上月 ",
      drillableAmount(snapshot, "previous", money(result.previous.return_deduction), "查看上月退货明细"),
      " · 本月 ",
      drillableAmount(snapshot, "current", money(result.current.return_deduction), "查看本月退货明细"));
    return text;
  }

  function renderAnswer(response, action, payload) {
    answerNumber += 1;
    const snapshot = returnSnapshot(response);
    const answer = element("article", "chat-entry chat-answer");
    answer.dataset.status = response.status;
    if (response.intent_source) answer.dataset.intentSource = response.intent_source;
    const spec = response.query_spec;
    answer.dataset.kind = spec?.kind ?? "";
    answer.dataset.metric = spec?.metric ?? "";
    answer.dataset.focus = spec?.focus ?? "";
    if (spec) answer.dataset.querySpec = JSON.stringify(spec);
    answer.append(element("h3", "chat-answer-title", resultTitle(response)));
    const context = answerScope(response);
    if (context) answer.append(element("p", "chat-answer-scope", context));

    const result = response.result;
    if (response.status === "answer" && result.kind === "ranking") {
      addRanking(answer, result);
    } else if (response.status === "answer" && result.kind === "metric") {
      answer.append(drillableAmount(snapshot, "current", money(result.value), "查看本月退货明细", "chat-amount", "strong"));
    } else if (response.status === "answer") {
      const value = money(result.primary.amount, true);
      const focus = result.primary.field;
      if (focus === "return_delta" || focus === "return_impact") {
        const label = focus === "return_delta" ? "查看退货差额明细" : "查看退货影响明细";
        answer.append(drillableAmount(snapshot, "current", value, label, "chat-amount", "strong"));
      } else {
        answer.append(element("strong", "chat-amount", value));
      }
      answer.append(element("p", "chat-explanation", result.primary.summary));
      if (focus === "net_delta") {
        const changes = element("p", "chat-explanation");
        changes.append("毛销售额变化 " + money(result.gross_delta, true) + " · 退货影响 ",
          drillableAmount(snapshot, "current", money(result.return_impact, true), "查看退货影响明细"));
        answer.append(changes);
      }
      answer.append(returnAmounts(result, snapshot));
    } else {
      answer.append(element("p", "chat-explanation", response.message ?? result?.message ?? "当前请求无法完成。"));
      for (const option of response.sku_options ?? []) {
        const choose = element("button", "chat-secondary", option.sku + " · " + option.name);
        choose.type = "button";
        choose.addEventListener("click", () => selectSku(option.sku));
        answer.append(choose);
      }
      if (response.status === "query_error" || (response.status === "intent_error" && response.retryable)) {
        answer.append(retryButton(() => response.retry
          ? transition({ action: "retry", plan: response.retry })
          : transition(action, false, payload)));
      }
    }
    if (spec && response.metric_definition) {
      const definition = element("details", "chat-explanation");
      definition.append(element("summary", "", "指标口径"), element("p", "", response.metric_definition));
      answer.append(definition);
    }
    addEntry(answer);
  }

  async function transition(action, record = true, originalPayload = null) {
    if (busy) return;
    if (record && action.action === "ask") addEntry(element("p", "chat-entry chat-user", action.question));
    const payload = originalPayload ?? { dashboard, state, ...action };
    renderBusy(true);
    showStatus(action.action === "ask" || action.action === "retry" ? "正在查询…" : "");
    try {
      const response = await fetch("/api/chat", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const data = await response.json();
      if (data.state) {
        const committed = ["answer", "no_data", "selection_applied"].includes(data.status);
        if (committed || JSON.stringify(state) !== JSON.stringify(data.state)) revision += 1;
        state = data.state;
      }
      if (data.status === "selection_applied") {
        showStatus(action.action === "select_sku" ? "已选中 SKU " + action.sku + "，可继续追问。" : "");
      } else {
        showStatus("");
        renderAnswer(data, action, payload);
      }
    } catch {
      showStatus("");
      const failure = element("article", "chat-entry chat-answer");
      failure.append(element("p", "chat-explanation", "无法连接问数服务，请重试。"));
      failure.append(retryButton(() => transition(action, false, payload)));
      addEntry(failure);
    } finally {
      renderBusy(false);
    }
  }

  async function selectSku(sku) {
    if (busy) return;
    panel.scrollIntoView({ block: "nearest" });
    await transition({ action: "select_sku", sku });
    input.focus({ preventScroll: true });
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (busy || !question) return;
    input.value = "";
    transition({ action: "ask", question });
  });

  reset.addEventListener("click", () => {
    state = null;
    revision += 1;
    history.replaceChildren();
    history.hidden = true;
    input.value = "";
    showStatus("");
    renderScope();
    input.focus({ preventScroll: true });
  });

  renderScope();
  return {
    selectSku,
    applyDashboard(context) {
      if (["month", "country", "sku"].some(field => dashboard[field] !== context[field])) revision += 1;
      dashboard = { ...context };
      if (!state) renderScope();
    },
  };
}
