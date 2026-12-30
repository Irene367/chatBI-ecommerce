// Browser-level check for retry visibility and stale manual retry protection.
const assert = require("node:assert/strict");
const { chromium } = require(process.env.CHATBI_PLAYWRIGHT || "playwright");

const base = process.env.CHATBI_EVAL_URL || "http://127.0.0.1:18782/";
const context = { month: "2010-02", country: null, sku: null };
const initial = { context, task: null, pending: null };
const confirmed = { context, task: "net_sales", pending: null };
const spec = {
  version: 1, kind: "metric", metric: "net_sales", focus: "net_sales", context,
  previous_month: null, by: null, currency: "GBP",
};

async function main() {
  const browser = await chromium.launch({ executablePath: process.env.CHATBI_BROWSER || undefined, headless: true });
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const requests = [];
    await page.route("**/api/chat", async route => {
      requests.push(route.request().postDataJSON());
      if (requests.length === 1) {
        await route.fulfill({ status: 503, json: {
          status: "intent_error", message: "暂时无法解析问句，请按原条件重试。",
          context, state: initial, retryable: true,
        } });
      } else if (requests.length === 2) {
        await route.fulfill({ json: {
          status: "answer", context, state: confirmed, intent_source: "model", query_spec: spec,
          result: { kind: "metric", metric: "net_sales", value: "527144.16", currency: "GBP" },
        } });
      } else {
        await route.fulfill({ status: 503, json: {
          status: "intent_error", message: "问数条件或模型输出未通过校验，请重新表述。",
          context, state: confirmed, retryable: false,
        } });
      }
    });
    await page.goto(base, { waitUntil: "domcontentloaded" });
    await page.locator("#net-current").filter({ hasText: "£527,144.16" }).waitFor();
    const question = page.getByLabel("问数问题");
    const submit = page.getByRole("button", { name: "发送", exact: true });
    const articles = page.locator(".chat-answer");
    await question.fill("本月净销售额多少？");
    await submit.click();
    const retry = articles.nth(0).getByRole("button", { name: "重试", exact: true });
    await retry.click();
    await articles.nth(1).locator(".chat-amount").filter({ hasText: "£527,144.16" }).waitFor();
    assert.equal(requests.length, 2);
    assert.deepEqual(requests[0], requests[1], "Manual retry changed the original payload");

    await retry.click();
    await page.locator("#chat-status").filter({ hasText: "会话或筛选已有更新" }).waitFor();
    assert.equal(requests.length, 2, "Stale manual retry called the server");
    assert.deepEqual(JSON.parse(await articles.nth(1).getAttribute("data-query-spec")), spec);

    await question.fill("做一个格式拦截样例");
    await submit.click();
    await articles.nth(2).waitFor();
    assert.equal(await articles.nth(2).getByRole("button", { name: "重试", exact: true }).count(), 0);
    assert.deepEqual(requests[2].state, confirmed, "The later successful state changed");
    console.log("Verified original manual retry, stale retry suppression, blocked retry visibility, and preserved confirmation.");
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
