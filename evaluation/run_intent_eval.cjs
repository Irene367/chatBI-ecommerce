// Replay Spec 06 as a user and score the API, exact amounts and visible state independently.
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const { resolve } = require("node:path");
const { parseArgs } = require("node:util");
const { chromium } = require(process.env.CHATBI_PLAYWRIGHT || "playwright");

let gold;
const excluded = new Set(["M04", "M07", "M08", "C05", "C07"]);
const money = new Intl.NumberFormat("en-GB", { currency: "GBP", style: "currency" });
const baseScope = { month: "2010-02", country: null, sku: null };
const fields = ["gross_sales", "return_deduction", "net_sales"];

function gbp(value, signed = false) {
  const number = Number(value);
  return (number < 0 ? "−" : signed && number > 0 ? "+" : "") + money.format(Math.abs(number));
}
function monthLabel(month) {
  const [year, number] = month.split("-");
  return year + " 年 " + Number(number) + " 月";
}
function previousMonth(month) {
  const [year, number] = month.split("-").map(Number);
  return new Date(Date.UTC(year, number - 2, 1)).toISOString().slice(0, 7);
}
const pick = (obj, keys) => Object.fromEntries(keys.map(key => [key, obj?.[key]]));
function record(row, key, actual, expected) {
  try { assert.deepEqual(actual, expected); row.checks[key] = true; }
  catch { row.checks[key] = false; row.differences[key] = { expected, actual: actual ?? null }; }
}

function expectedSpec(step, id) {
  const { context, reference, query_spec } = step.expected;
  if (query_spec) return { version: 1, context, currency: "GBP", ...query_spec };
  const isEmpty = reference.kind === "no_records";
  const kind = isEmpty ? "metric" : id === "C06.1" ? "breakdown" : reference.kind;
  const metric = isEmpty ? "return_deduction" : reference.metric ?? "net_sales";
  const focus = kind === "metric" ? metric : kind === "comparison" ? "return_delta"
    : id === "F02.3" || id === "C03.1" ? "return_impact" : "net_delta";
  return {
    version: 1, kind, metric, focus, context,
    previous_month: kind === "metric" ? null : previousMonth(context.month),
    by: kind === "ranking" ? "sku" : null, currency: "GBP",
  };
}

function awaitResponse(page, path) {
  return page.waitForResponse(reply => new URL(reply.url()).pathname === path, { timeout: 165000 });
}

async function openDashboard(page, url, scope) {
  const loading = awaitResponse(page, "/api/monthly");
  await page.goto(url, { waitUntil: "domcontentloaded" });
  const initial = await (await loading).json();
  if (JSON.stringify(scope) === JSON.stringify(baseScope)) return initial;
  await page.locator("#month").selectOption(scope.month);
  await page.locator("#country").selectOption(scope.country ?? "");
  if (scope.sku) {
    const input = page.locator("#sku");
    await input.fill(scope.sku);
    const option = page.locator("#sku-options").getByRole("option").filter({ hasText: scope.sku });
    await option.first().waitFor();
    await input.press("ArrowDown");
    await input.press("Enter");
  }
  const queried = awaitResponse(page, "/api/monthly");
  await page.getByRole("button", { name: "查询", exact: true }).click();
  return (await queried).json();
}

async function replyTo(page, text) {
  const articles = page.locator(".chat-answer");
  const index = await articles.count();
  const reply = awaitResponse(page, "/api/chat");
  await page.getByLabel("问数问题").fill(text);
  await page.getByRole("button", { name: "发送", exact: true }).click();
  const response = await reply;
  const data = await response.json();
  const article = articles.nth(index);
  await article.waitFor();
  await page.locator('#chat-history[aria-busy="false"]').waitFor();
  return { data, article, response };
}

async function inspectAnswer(row, article, data, step) {
  const expected = step.expected;
  const reference = gold[row.id];
  record(row, "status", data.status, expected.status);
  record(row, "scope", data.state?.context, expected.context);
  record(row, "ui_status", await article.getAttribute("data-status"), expected.status);
  if (["answer", "no_data"].includes(expected.status)) {
    const spec = expectedSpec(step, row.id);
    record(row, "query_spec", data.query_spec, spec);
    record(row, "sql_executed", ["answer", "no_data"].includes(data.status) && Boolean(data.result), true);
    record(row, "ui_spec", JSON.parse((await article.getAttribute("data-query-spec")) || "null"), spec);
    const scopes = await article.locator(".chat-answer-scope").allTextContents();
    const text = scopes.join(" ");
    record(row, "ui_scope", [monthLabel(spec.context.month), spec.context.country ?? "全市场",
      spec.context.sku ?? "全部商品", "GBP", ...(spec.previous_month ? [monthLabel(spec.previous_month)] : [])]
      .every(part => text.includes(part)), true);
    if (expected.status === "no_data") {
      record(row, "result", data.status === "no_data" && Boolean(await article.getByText("没有记录", { exact: false }).count()), true);
      record(row, "ui_money", await article.locator(".chat-amount").count(), 0);
      return;
    }
    const result = data.result ?? {};
    let projected, wanted;
    if (spec.kind === "metric") {
      projected = pick(result, ["metric", "value"]);
      wanted = pick(reference, ["metric", "value"]);
    } else if (spec.kind === "ranking") {
      const columns = ["key", "previous", "current", "delta"];
      projected = result.rows?.map(row => pick(row, columns));
      wanted = reference.rows;
      const displayed = await article.locator("tbody tr").evaluateAll(rows => rows.map(row => [
        row.querySelector(".ranking-sku")?.textContent, ...Array.from(row.querySelectorAll(".ranking-money, .ranking-delta")).map(cell => cell.textContent),
      ]));
      record(row, "ui_money", displayed, wanted.map(row => [row.key, gbp(row.previous), gbp(row.current), gbp(row.delta, true)]));
      if (!wanted.length) record(row, "ui_empty_ranking", (await article.innerText()).includes("没有净销售额下降"), true);
    } else if (row.id === "C06.1" || spec.kind === "comparison") {
      projected = {
        previous: result.previous?.[spec.metric], current: result.current?.[spec.metric], delta: result[spec.focus],
      };
      wanted = pick(reference, ["previous", "current", "delta"]);
      if (row.id === "C06.1") record(row, "empty_period", result.current?.has_records, false);
    } else {
      projected = {
        previous: pick(result.previous, fields), current: pick(result.current, fields),
        ...pick(result, ["gross_delta", "return_delta", "return_impact", "net_delta"]),
      };
      wanted = pick(reference, Object.keys(projected));
      if (row.id === "F02.3") record(row, "ui_direction", (await article.innerText()).includes("抵消"), true);
    }
    record(row, "result", projected, wanted);
    if (spec.kind === "comparison" || spec.focus === "return_impact" || spec.focus === "net_delta" && spec.kind === "breakdown") {
      const before = spec.kind === "comparison" ? reference.previous : reference.previous?.return_deduction;
      const after = spec.kind === "comparison" ? reference.current : reference.current?.return_deduction;
      if (before !== undefined && after !== undefined) {
        record(row, "ui_return_periods", await article.getByRole("button", { name: /查看(?:上|本)月退货明细/ }).allTextContents(),
          [gbp(before), gbp(after)]);
      }
    }
    if (spec.kind !== "ranking") {
      const value = spec.kind === "metric" ? reference.value : reference[spec.focus] ?? reference.delta;
      record(row, "ui_money", (await article.locator(".chat-amount").allTextContents())[0], gbp(value, spec.kind !== "metric"));
    }
    return;
  }

  record(row, "no_query", Boolean(data.query_spec), false);
  const message = await article.innerText();
  if (expected.clarification) {
    const { field, message_contains: parts } = expected.clarification;
    record(row, "clarification", Boolean(data.state?.pending?.fields?.includes(field)
      && parts.every(part => message.includes(part))), true);
  } else if (row.id === "B01.2") {
    record(row, "clarification", Boolean(data.state?.pending?.fields?.includes("sku") && /商品|SKU/.test(message)), true);
  } else if (row.id === "B02.1") {
    record(row, "clarification", data.sku_options?.map(option => option.sku).sort(), [...reference.candidate_skus].sort());
    record(row, "ui_candidates", reference.candidate_skus.every(code => message.includes(code)), true);
  } else if (row.id === "B03.1") {
    record(row, "clarification", /2011-11/.test(message) && /12 月 9 日/.test(message), true);
  } else if (row.id === "B04.1") {
    record(row, "clarification", /到账/.test(message) && /原单|原订单/.test(message), true);
  }
}

async function select(page, step) {
  let button;
  if (step.action === "select_sku") {
    const trigger = page.locator(".chat-answer").getByRole("button", { name: "追问此商品 " + step.sku });
    button = trigger.last();
  } else {
    const label = step.field === "country" ? "移除国家筛选" : "移除商品筛选";
    button = page.locator("#chat-scope").getByRole("button", { name: label });
  }
  if (!button || !await button.count()) throw new Error("Required filter control is missing.");
  const [reply] = await Promise.all([awaitResponse(page, "/api/chat"), button.click()]);
  const data = await reply.json();
  await page.locator("#chat-send").waitFor();
  const changes = step.action === "select_sku" ? ["sku", step.sku] : [step.field, step.field === "country" ? "全市场" : "全部商品"];
  await page.locator('#chat-scope [data-field="' + changes[0] + '"]').filter({ hasText: changes[1] }).waitFor();
  return data;
}

async function inspectDetail(row, page, source, step) {
  const label = step.period === "current" ? "本月" : "上月";
  const button = await page.locator("#invoice-drawer").isVisible()
    ? page.locator("#invoice-periods").getByRole("button", { name: new RegExp("^" + label) })
    : source?.getByRole("button", { name: "查看" + label + "退货明细" });
  if (!button || !await button.count()) throw new Error("Required historical drilldown control is missing.");
  const [reply] = await Promise.all([awaitResponse(page, "/api/invoice-details"), button.click()]);
  const data = await reply.json();
  const ref = gold[row.id];
  row.actual = { ...row.actual, ...pick(data, ["status", "context", "month", "row_count", "display_total", "reconciled"]) };
  record(row, "status", data.status, step.expected.status);
  record(row, "scope", data.context, step.expected.context);
  const columns = ["month", "line_type", "row_count", "signed_total", "display_total"];
  record(row, "result", pick(data, columns), pick(ref, columns));
  record(row, "audit_sample", data.rows?.slice(0, ref.audit_sample.length).map((item, i) =>
    pick(item, Object.keys(ref.audit_sample[i]))), ref.audit_sample);
  record(row, "reconciled", data.reconciled, true);
  await page.locator('#invoice-drawer[aria-busy="false"]').waitFor();
  const visible = await page.locator("#invoice-summary").isVisible();
  record(row, "ui_money", visible ? await page.locator("#invoice-total").innerText() : null, gbp(ref.display_total));
  record(row, "ui_rows", visible ? await page.locator("#invoice-count").innerText() : null, ref.row_count + " 行");
  return { data, response: reply };
}

async function runCase(browser, url, item, output) {
  const page = await browser.newPage();
  page.setDefaultTimeout(15000);
  const articles = [];
  const history = [];
  const dashboardResult = await openDashboard(page, url, item.dashboard);
  for (const [index, step] of item.steps.entries()) {
    const id = item.id + "." + (index + 1);
    const row = {
      id, case: item.id, split: item.split, action: step.action, question: step.text ?? null,
      expected: step.expected, checks: {}, differences: {},
    };
    if (step.action === "open_detail") row.source_step = step.source_step;
    const start = performance.now();
    try {
      if (step.action === "ask") {
        const { data, article } = await replyTo(page, step.text);
        articles[index + 1] = article;
        row.actual = {
          ...pick(data, ["status", "context", "intent_source", "intent", "alignment", "intent_error_code", "intent_diagnostic", "intent_recovery", "intent_elapsed_ms", "query_spec", "message"]),
          result: pick(data.result, ["value", "primary", "previous", "current", "rows", "message"]),
        };
        await inspectAnswer(row, article, data, step);
        history.push([article, await article.innerText(), await article.getAttribute("data-query-spec")]);
      } else if (step.action === "open_dashboard") {
        record(row, "status", dashboardResult.status, step.expected.status);
        record(row, "scope", dashboardResult.context, step.expected.context);
        record(row, "result", dashboardResult.net_delta, gold[id].net_delta);
        await page.locator("#net-delta").filter({ hasText: gbp(gold[id].net_delta, true) }).waitFor();
        record(row, "ui_money", (await page.locator("#net-delta").innerText()).includes(gbp(gold[id].net_delta, true)), true);
      } else if (step.action === "open_detail") {
        await inspectDetail(row, page, articles[step.source_step], step);
      } else {
        const data = await select(page, step);
        row.actual = pick(data, ["status", "context"]);
        record(row, "status", data.status, step.expected.status);
        record(row, "scope", data.state?.context, step.expected.context);
        record(row, "no_query", Boolean(data.query_spec || data.result), false);
      }
      if (history.length) {
        const unchanged = await Promise.all(history.map(async ([article, text, spec]) =>
          await article.innerText() === text && await article.getAttribute("data-query-spec") === spec));
        record(row, "history", unchanged.every(Boolean), true);
      }
    } catch (error) {
      row.checks.browser_step = false;
      row.differences.browser_step = { message: error.message.slice(0, 650) };
      const earlier = output.find(step => !step.passed);
      if (earlier) row.blocked_after = earlier.id;
      for (const name of ["status", "scope"]) row.checks[name] ??= false;
      if (step.action === "ask" && ["answer", "no_data"].includes(step.expected.status)) {
        for (const name of ["query_spec", "sql_executed", "ui_spec", "result", "ui_money"]) row.checks[name] ??= false;
      } else if (step.action === "ask") {
        for (const name of ["no_query", "clarification"]) row.checks[name] ??= false;
      } else if (step.action === "open_detail" || step.action === "open_dashboard") {
        for (const name of ["result", "ui_money"]) row.checks[name] ??= false;
      }
    }
    row.elapsed_ms = Math.round(performance.now() - start);
    row.passed = Object.values(row.checks).every(Boolean);
    output.push(row);
    console.log(id, row.passed ? "PASS" : "FAIL", Object.keys(row.differences).join(", "), row.elapsed_ms + " ms");
  }
  await page.close();
}

function summarize(rows) {
  const caseIds = [...new Set(rows.map(row => row.case))];
  const checks = {};
  for (const row of rows) for (const [name, passed] of Object.entries(row.checks)) {
    const count = checks[name] ??= { passed: 0, total: 0 };
    count.total++;
    if (passed) count.passed++;
  }
  return {
    cases: { passed: caseIds.filter(id => rows.filter(row => row.case === id).every(row => row.passed)).length, total: caseIds.length },
    steps: { passed: rows.filter(row => row.passed).length, total: rows.length }, checks,
  };
}

async function main() {
  const { values } = parseArgs({ options: {
    url: { type: "string", default: "http://127.0.0.1:8765/" },
    source: { type: "string", default: "rule" },
    split: { type: "string", default: "dev" },
    out: { type: "string" },
    cases: { type: "string" },
    gold: { type: "string" },
    ids: { type: "string" },
    jobs: { type: "string", default: "1" },
  } });
  const jobs = Number(values.jobs);
  if (!Number.isInteger(jobs) || jobs < 1 || jobs > 8) throw new Error("--jobs must be an integer between 1 and 8.");
  if (!values.out || !["dev", "holdout", "independent", "generalization"].includes(values.split) || !["rule", "model"].includes(values.source)) {
    throw new Error("Use --out <path> --split dev|holdout|independent|generalization --source rule|model [--ids A,B] [--cases <path> --gold <path>]");
  }
  const generalization = values.split === "generalization" ? require("./generalization-eval.cjs") : null;
  const suite = generalization ? "generalization-" : "";
  const casesPath = values.cases ?? resolve(__dirname, suite + "cases.json");
  const goldPath = values.gold ?? resolve(__dirname, suite + "gold.json");
  const cases = JSON.parse(readFileSync(casesPath, "utf8")).cases;
  const goldFile = JSON.parse(readFileSync(goldPath, "utf8"));
  gold = goldFile.results;
  const host = new URL(values.url);
  if (host.hostname !== "127.0.0.1" && host.hostname !== "localhost") throw new Error("Use a local ChatBI server.");
  const metadata = await (await fetch(new URL("/api/intent", host))).json();
  assert.equal(metadata.source, values.source);
  const frozen = await generalization?.verifyRun(metadata, casesPath, goldPath, goldFile, host);
  const tally = generalization?.summarize ?? summarize;
  const rows = [];
  const browser = await chromium.launch({ executablePath: process.env.CHATBI_BROWSER || undefined, headless: true });
  try {
    const ids = values.ids?.split(",").map(id => id.trim()).filter(Boolean);
    const selected = ids ? ids.map(id => {
      const item = cases.find(row => row.id === id);
      assert.ok(item, "Unknown case " + id);
      return item;
    }) : cases.filter(row => row.split === values.split && !excluded.has(row.id));
    assert.ok(selected.length, "No matching cases.");
    for (let index = 0; index < selected.length; index += jobs) {
      const batches = await Promise.all(selected.slice(index, index + jobs).map(async item => {
        const trace = [];
        if (generalization) {
          await generalization.runCase(browser, host.href, item, trace, {
            record, expectedSpec, gbp, monthLabel, awaitResponse, openDashboard, replyTo, inspectAnswer, inspectDetail, gold,
          });
        } else {
          await runCase(browser, host.href, item, trace);
        }
        return trace;
      }));
      rows.push(...batches.flat());
      const version = generalization ? "09" : values.ids || values.split === "independent" ? "07" : "06";
      writeFileSync(values.out, JSON.stringify({ version, split: values.split, jobs, metadata, frozen, summary: tally(rows), rows }, null, 2) + "\n");
    }
  } finally {
    await browser.close();
  }
  console.log(JSON.stringify(tally(rows)));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
