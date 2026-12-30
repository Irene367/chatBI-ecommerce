// Spec 09 scoring. The browser owns session state; gold reaches only these checks.
const assert = require("node:assert/strict");
const { createHash } = require("node:crypto");
const { readFileSync, readdirSync } = require("node:fs");
const { resolve, join, relative } = require("node:path");

const taskIds = ["ranking", "net_delta", "return_impact", "return_delta", "net_sales", "gross_sales", "return_deduction"];
const moneyText = /^-?\d+\.\d{2}$/;
const monthText = /^\d{4}-\d{2}$/;
const read = path => JSON.parse(readFileSync(path, "utf8"));
const sha256 = value => createHash("sha256").update(value).digest("hex");
const pick = (obj, fields) => Object.fromEntries(fields.map(field => [field, obj?.[field]]));

async function verifyRun(metadata, casesPath, goldPath, gold, host) {
  const response = await fetch(new URL("/api/eval-audit", host));
  assert.ok(response.ok, "Use the Spec 09 audited evaluation server.");
  const audit = await response.json();
  assert.equal(audit.warehouse_sha256, gold.warehouse_sha256);
  const casesFingerprint = sha256(readFileSync(casesPath));
  assert.equal(gold.cases_sha256, casesFingerprint);
  if (metadata.source === "model") {
    assert.deepEqual(pick(metadata, ["model", "output_mode", "temperature", "seed", "timeout_seconds", "intent_contract_version"]), {
      model: "qwen3-4b-instruct-2507-q4_k_m", output_mode: "schema", temperature: 0, seed: 42,
      timeout_seconds: 150, intent_contract_version: 1,
    });
    assert.match(audit.model.runtime_version, /\b13793\b/);
  }
  const root = resolve(__dirname, "..");
  const appFiles = readdirSync(join(root, "chatbi"), { recursive: true })
    .filter(name => /\.(py|html|js|css)$/.test(name)).sort();
  const app = Object.fromEntries(appFiles.map(file =>
    [relative(root, join(root, "chatbi", file)).replaceAll("\\", "/"), sha256(readFileSync(join(root, "chatbi", file)))]));
  return { ...audit, cases_sha256: casesFingerprint, gold_sha256: sha256(readFileSync(goldPath)), app_sha256: sha256(JSON.stringify(app)) };
}

function object(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function scope(value) {
  return object(value) && monthText.test(value.month)
    && ["country", "sku"].every(field => value[field] === null || typeof value[field] === "string");
}

function hasMoney(obj, fields) {
  return object(obj) && fields.every(field => typeof obj[field] === "string" && moneyText.test(obj[field]));
}

function specShape(spec) {
  return object(spec) && spec.version === 1 && ["metric", "ranking", "comparison", "breakdown"].includes(spec.kind)
    && typeof spec.metric === "string" && typeof spec.focus === "string" && spec.currency === "GBP" && scope(spec.context)
    && (spec.kind === "metric" ? spec.previous_month === null : monthText.test(spec.previous_month))
    && spec.by === (spec.kind === "ranking" ? "sku" : null);
}

function chatShape(data, http) {
  const state = data.state;
  if (http !== 200 || !scope(data.context) || !scope(state?.context)
    || !(state.task === null || taskIds.includes(state.task))) return false;
  if (state.pending !== null && (!scope(state.pending?.context) || !Array.isArray(state.pending.fields))) return false;
  if (data.status === "clarify") return typeof data.message === "string" && !data.query_spec;
  if (data.status === "selection_applied") return !data.query_spec && !data.result;
  if (!specShape(data.query_spec) || data.result?.status !== data.status || !scope(data.result?.context)) return false;
  const result = data.result;
  if (data.status === "no_data") return typeof result.message === "string";
  if (data.status !== "answer") return false;
  if (result.kind === "metric") return hasMoney(result, ["value"]) && typeof result.metric === "string";
  if (result.kind === "ranking") return Array.isArray(result.rows)
    && result.rows.every(row => typeof row.key === "string" && hasMoney(row, ["current", "previous", "delta"]));
  return ["comparison", "breakdown"].includes(result.kind) && hasMoney(result.primary, ["amount"])
    && hasMoney(result.previous, ["net_sales", "gross_sales", "return_deduction"])
    && hasMoney(result.current, ["net_sales", "gross_sales", "return_deduction"])
    && hasMoney(result, ["net_delta", "gross_delta", "return_delta", "return_impact"]);
}

function stateProjection(state) {
  if (!state) return null;
  const { context, task, pending } = state;
  return {
    context, task, pending: pending ? {
      ...pick(pending, ["context", "task"]),
      fields: [...pending.fields].sort(),
      ...(pending.sku_options?.length ? { candidate_skus: pending.sku_options.map(option => option.sku).sort() } : {}),
    } : null,
  };
}

function metricQueries(response) {
  const count = response.headers()["x-chatbi-eval-metric-queries"];
  return count === undefined ? null : Number(count);
}

async function visibleScope(page) {
  const entries = await page.locator("#chat-scope [data-field]").evaluateAll(nodes =>
    nodes.map(node => [node.dataset.field, node.firstChild?.textContent]));
  return Object.fromEntries(entries);
}

function expectedChips(context, monthLabel) {
  return {
    month: "月份 · " + monthLabel(context.month),
    country: "国家 · " + (context.country ?? "全市场"),
    sku: "商品 · " + (context.sku ?? "全部商品"),
  };
}

async function selectHistorical(source, step, awaitResponse) {
  const action = step.source === "clarification"
    ? source?.getByRole("button", { name: new RegExp("^" + step.sku + " · ") })
    : source?.getByRole("button", { name: "追问此商品 " + step.sku, exact: true });
  if (!action || await action.count() !== 1) throw new Error("Missing SKU control in source reply " + step.source_step);
  const page = source.page();
  const [response] = await Promise.all([awaitResponse(page, "/api/chat"), action.click()]);
  const data = await response.json();
  await page.locator('#chat-history[aria-busy="false"]').waitFor();
  return { data, response };
}

function scoring(row, step, index) {
  const { checks } = row;
  const want = (...keys) => keys.every(key => checks[key] === true);
  const layers = { response_structure: want("status", "api_contract") };
  if (step.action === "ask") layers.response_structure &&= want("ui_status");
  if (step.expected.query_spec) {
    layers.query_spec = want("query_spec");
    layers.execution = checks.observed_execution === true;
  }
  if (index > 0 && step.action !== "open_detail") {
    layers.inheritance = want("confirmed_context", "confirmed_task", "pending", "ui_chips", "client_continuity");
  }
  if (step.expected.status === "clarify") {
    layers.clarification = want("status", "clarification_content", "no_query", "no_metric_sql");
  }
  if (step.expected.status === "no_data") layers.no_data = want("result", "ui_money", "observed_execution");
  if (step.expected.query_spec?.kind === "ranking") layers.ranking = want("result", "ui_money");
  if (step.expected.status === "answer" && step.expected.query_spec.kind !== "ranking") {
    layers.amount = want("result", "ui_money")
      && (step.expected.query_spec.kind === "metric" || want("ui_return_periods"))
      && (step.expected.query_spec.focus !== "net_delta" || want("ui_breakdown"));
  }
  if (step.action === "open_detail") {
    layers.detail_scope = want("scope", "detail_source", "detail_period", "detail_tab", "context_preserved", "ui_chips");
    layers.detail_amount = want("result", "audit_sample", "reconciled", "ui_money", "ui_rows", "ui_detail_totals");
  }
  return layers;
}

async function runCase(browser, url, item, trace, helpers) {
  const { record, expectedSpec, gbp, monthLabel, awaitResponse, openDashboard, replyTo, inspectAnswer, inspectDetail, gold } = helpers;
  const page = await browser.newPage();
  page.setDefaultTimeout(10000);
  const articles = new Map();
  const snapshots = new Map();
  let confirmed = null;
  let chatRequests = 0;
  page.on("request", request => {
    if (new URL(request.url()).pathname === "/api/chat") chatRequests++;
  });
  try {
    const dashboard = await openDashboard(page, url, item.dashboard);
    assert.deepEqual(dashboard.context, item.dashboard);
    await page.locator('#chat-scope [data-field="month"]').filter({ hasText: monthLabel(item.dashboard.month) }).waitFor();
    for (const [index, step] of item.steps.entries()) {
      const id = item.id + "." + (index + 1);
      const want = step.expected;
      const reference = gold[id];
      const row = {
        id, case: item.id, action: step.action, question: step.text ?? null, source_step: step.source_step,
        expected: { ...want, ...(want.query_spec ? { query_spec: expectedSpec(step, id) } : {}), gold: reference ?? null },
        actual: { state_before: stateProjection(confirmed) ?? { context: dashboard.context, task: null, pending: null } },
        checks: {}, differences: {},
      };
      const start = performance.now();
      try {
        if (step.close_drawer && await page.locator("#invoice-drawer").isVisible()) {
          await page.locator("#invoice-close").click();
          await page.locator("#invoice-drawer").waitFor({ state: "hidden" });
        }
        if (step.action === "open_detail") {
          const before = await visibleScope(page);
          const beforeCount = chatRequests;
          const { data, response } = await inspectDetail(row, page, articles.get(step.source_step), step);
          const request = response.request().postDataJSON();
          const original = snapshots.get(step.source_step);
          row.actual = { ...row.actual, request, response: data, http: response.status() };
          record(row, "api_contract", response.ok() && data.status === "detail_open" && scope(data.context)
            && hasMoney(data, ["expected_total", "display_total", "signed_total"]) && Number.isInteger(data.row_count)
            && Array.isArray(data.rows) && typeof data.reconciled === "boolean", true);
          const wantedSource = {
            answer_id: original?.answer_id, context: want.context, currency: "GBP",
            previous_month: item.steps[step.source_step - 1].expected.query_spec.previous_month,
          };
          record(row, "detail_source", pick(request.source, Object.keys(wantedSource)), wantedSource);
          record(row, "detail_period", request.period, step.period);
          record(row, "detail_tab", await page.locator('#invoice-periods [aria-pressed="true"]').textContent(),
            (step.period === "current" ? "本月 " : "上月 ") + reference.month);
          record(row, "context_preserved", { before, chatRequests: chatRequests - beforeCount },
            { before: await visibleScope(page), chatRequests: 0 });
          record(row, "ui_detail_totals", {
            expected: await page.locator("#invoice-expected").textContent(),
            signed: await page.locator("#invoice-signed").textContent(),
            request_total: request.source?.totals?.[step.period],
          }, { expected: gbp(reference.display_total), signed: "退货行合计 " + gbp(reference.signed_total),
            request_total: reference.display_total });
        } else {
          const { data, article, response } = step.action === "ask" ? await replyTo(page, step.text)
            : await selectHistorical(articles.get(step.source_step), step, awaitResponse);
          const request = response.request().postDataJSON();
          const state = stateProjection(data.state);
          row.actual = {
            ...row.actual, request, response: data, state_after: state, http: response.status(),
            metric_sql_calls: metricQueries(response),
            ...(article ? { ui_text: await article.innerText() } : {}),
          };
          record(row, "client_continuity", request.state, confirmed);
          if (data.state) confirmed = data.state;
          record(row, "api_contract", chatShape(data, response.status()), true);
          record(row, "confirmed_context", state?.context, want.after.context);
          record(row, "confirmed_task", state?.task, want.after.task);
          record(row, "pending", state?.pending, want.after.pending);
          if (step.action === "ask") {
            articles.set(index + 1, article);
            snapshots.set(index + 1, {
              answer_id: "answer-" + articles.size, spec: data.query_spec,
              text: row.actual.ui_text, ui_spec: await article.getAttribute("data-query-spec"),
            });
            await inspectAnswer(row, article, data, step);
            if (want.query_spec) {
              record(row, "observed_execution", row.actual.metric_sql_calls === 1
                && ["answer", "no_data"].includes(data.status) && Boolean(data.result), true);
              if (want.query_spec.kind === "breakdown" && want.query_spec.focus === "net_delta") {
                record(row, "ui_breakdown", row.actual.ui_text.includes(
                  "毛销售额变化 " + gbp(reference.gross_delta, true) + " · 退货影响 " + gbp(reference.return_impact, true)), true);
              }
            } else {
              record(row, "clarification_content", want.clarification.field === "sku"
                ? (data.sku_options ?? []).map(option => option.sku).sort().join(",") === reference.candidate_skus.join(",")
                  && reference.candidate_skus.every(code => row.actual.ui_text.includes(code))
                : want.clarification.message_contains.every(fragment => row.actual.ui_text.includes(fragment)), true);
            }
          } else {
            record(row, "status", data.status, want.status);
            record(row, "selection_control", request.action === "select_sku" && request.sku === step.sku, true);
          }
          if (!want.query_spec) record(row, "no_metric_sql", row.actual.metric_sql_calls, 0);
        }
        record(row, "ui_chips", await visibleScope(page), expectedChips(want.after.context, monthLabel));
        const history = await Promise.all([...snapshots.entries()].map(async ([number, saved]) => {
          const article = articles.get(number);
          return await article.innerText() === saved.text && await article.getAttribute("data-query-spec") === saved.ui_spec;
        }));
        record(row, "history", history.every(Boolean), true);
      } catch (error) {
        row.checks.browser_step = false;
        row.differences.browser_step = { message: error.message.slice(0, 650) };
        const earlier = trace.find(previous => !previous.passed);
        if (earlier) row.blocked_after = earlier.id;
      }
      row.actual.state_after ??= stateProjection(confirmed) ?? row.actual.state_before;
      row.layers = scoring(row, step, index);
      row.passed = Object.values(row.layers).every(Boolean) && Object.values(row.checks).every(Boolean);
      row.elapsed_ms = Math.round(performance.now() - start);
      trace.push(row);
      console.log(id, row.passed ? "PASS" : "FAIL", Object.keys(row.differences).join(", "), row.elapsed_ms + " ms");
    }
  } finally {
    await page.close();
  }
}

const score = values => ({ passed: values.filter(Boolean).length, total: values.length });
function summarize(rows) {
  const cases = [...new Set(rows.map(row => row.case))];
  const layers = Object.fromEntries([...new Set(rows.flatMap(row => Object.keys(row.layers)))]
    .map(layer => [layer, score(rows.filter(row => layer in row.layers).map(row => row.layers[layer]))]));
  const attempts = rows.map(row => row.actual.response?.intent_recovery?.attempts).filter(list => list?.length);
  const normalized = attempts.filter(([first]) => first.shape_valid && first.repairs.length > 0).length;
  const retries = attempts.filter(list => list.length > 1);
  const hasModelResponses = rows.some(row => row.actual.response?.intent_source === "model");
  return {
    cases: score(cases.map(id => rows.filter(row => row.case === id).every(row => row.passed))),
    steps: score(rows.map(row => row.passed)), layers,
    model_structure: !hasModelResponses ? null : {
      calls: attempts.length,
      not_called: rows.filter(row => row.actual.response?.intent_recovery?.recovery === "not_called").length,
      first: score(attempts.map(([first]) => first.shape_valid && first.repairs.length === 0)),
      normalized,
      retry_triggered: retries.length,
      retry_recovered: retries.filter(list => !list[0].shape_valid && list.at(-1).shape_valid).length,
      final: score(attempts.map(list => list.some(attempt => attempt.shape_valid))),
    },
  };
}

module.exports = { verifyRun, runCase, summarize };
