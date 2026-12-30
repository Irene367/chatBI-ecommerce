# 功能规格 05 · 业务词典与 QuerySpec

**版本** MVP 0.1 · 待开发  
**依据** [MVP PRD](../PRD-MVP.md) · [月度净销售额拆解](01-monthly-net-sales-breakdown.md) · [商品拖累排行](02-product-sales-drag-ranking.md) · [多轮问数与筛选继承](03-multi-turn-filter-inheritance.md) · [发票明细下钻](04-invoice-detail-drilldown.md) · [评测用例](../evaluation/cases.json) · [评测金标](../evaluation/gold.json)

## 1. 目标与范围

每次问数在取数前生成一份已确认的 **QuerySpec**，明确查什么指标、取哪几个月、按哪些字段过滤、需要什么结果。问数服务根据规格调用现有 DuckDB 固定查询。回答展示本次使用的范围和指标口径，并保留规格快照，供历史答案、发票明细和评测核对。

本期覆盖现有问数面板的单月金额、退货冲减额环比、净销售额拆解和 SKU 拖累排行。销售订单数沿用 PRD 口径登记到词典，问数执行能力另行验收。

## 2. 业务词典

### 2.1 指标和问法

事实粒度为发票商品行，币种为 GBP。先按日期、国家和 SKU 筛选，再分别汇总销售与退货。金额用十进制定点数计算，聚合和求差后按两位小数四舍五入，结构化结果用十进制字符串。

| 标识 | 用户表达示例 | 计算口径 |
| --- | --- | --- |
| `gross_sales` | 毛销售额、销售毛额 | `fact_sales` 中销售行（`line_type = 'sale'`）的 `SUM(amount)`。后来发生退货的销售行仍计入原销售期。 |
| `return_deduction` | 退货冲减额、退货金额、本月退货多少 | 退货行（`line_type = 'return'`）的 `-SUM(amount)`。按退货发票的开票日期归属，汇总为非负值，明细行金额保留原负号。 |
| `net_sales` | 净销售额、销售净额 | 当期毛销售额减当期退货冲减额，允许为负。 |
| `sales_order_count` | 销售订单数、销售发票数 | 在筛选范围内，对销售行的 `invoice` 去重计数。同一发票含多个 SKU 时，各 SKU 的计数不可直接相加。词典已登记，本期查询组合暂未启用。 |

| 派生字段 | 触发问法或用途 | 计算与方向 |
| --- | --- | --- |
| `gross_delta` | 拆解中的毛销售额变化 | 本月毛销售额 − 上月毛销售额。 |
| `return_delta` | 退货比上月多了多少 | 本月退货冲减额 − 上月退货冲减额。正值表示退货冲减增加。 |
| `return_impact` | 退货对净销售额的影响、退货拖累多少 | 上月退货冲减额 − 本月退货冲减额。正值表示退货减少，对净额产生正向影响。按实际结果解释方向。 |
| `net_delta` | 净销售额比上月少多少、净额变化拆解 | 本月净销售额 − 上月净销售额，等于 `gross_delta + return_impact`。商品拖累排行同样按此差额筛选和排序。 |

「退货金额」「退货多了多少」「退货对净额的影响」分别对齐到单月 `return_deduction`、`return_delta`、`return_impact`。只给出含义不明确的指标名时，先确认所需口径。例如问「GMV 多少」时，可提示用户在毛销售额与净销售额中选择。

### 2.2 DuckDB 字段映射

| 业务字段 | 来源 | 解析与执行 |
| --- | --- | --- |
| 本月 `month`、基期 `previous_month` | `fact_sales.invoice_date` | 自然月格式 `YYYY-MM`，月初含、下月月初不含。环比基期固定为上一个自然月，跨年按日历推算。 |
| 国家 `country` | `fact_sales.country` | 「英国」对齐到库内值 `United Kingdom`。按发票行的国家值精确过滤，`null` 表示全市场。 |
| 商品 `sku` | `fact_sales.stock_code`、`dim_product.stock_code`、`dim_product.description` | 商品编码优先精确匹配，商品名称解析到唯一编码后才能查询。事实行按编码过滤或分组，商品名称用于展示。无唯一匹配时先澄清。`null` 表示全部商品。 |
| 金额、行类型、发票号 | `fact_sales.amount`、`fact_sales.line_type`、`fact_sales.invoice` | 行类型区分销售和退货，金额来自事实行，发票号用于明细定位及词典中的订单数定义。 |

本期所选月沿用现有服务范围 **2010-01 至 2011-11**。2009-12 可作为基期，2011-12 数据仅到 12 月 9 日。国家和 SKU 同时指定时取交集，双期查询使用同一组条件。原生品类、销售渠道、退款到账情况及退货原单关联缺少相应数据，请求这些字段时返回 `unsupported`。

## 3. QuerySpec 输入与输出

### 3.1 对齐输入

| 输入 | 来源与要求 |
| --- | --- |
| 用户问句与操作 | 问句原文，或明确的界面动作 `select_sku` / `remove_filter` 及操作参数。界面筛选动作只更新会话。 |
| 基准筛选 | 首次使用已应用的看板筛选，默认 2010-02、全市场、全商品。已建立会话后使用会话确认值。 |
| 可继承任务 | 最近一次有效问数的任务、指标和主结果字段。从未成功对齐过可执行任务且当前也未指明指标时，先澄清。 |
| 对齐依据 | 本规格的指标词典、DuckDB 字段映射、商品与国家有效值，以及待澄清问题中已解析的条件。 |

### 3.2 可执行规格

| 字段 | 类型与约束 |
| --- | --- |
| `version` | 规格与词典版本，本版固定为 `1`。 |
| `kind` | `metric` 单月、`comparison` 环比、`breakdown` 拆解、`ranking` 排行。 |
| `metric`、`focus` | `metric` 指定基础指标，`focus` 指定呈现和判分优先核对的结果字段。只允许下表列出的组合。 |
| `context` | `month`、`country`、`sku` 均显式给出，后两项允许 `null`。保存对齐后的标准值。 |
| `previous_month` | 单月为 `null`，双期为基准月的上一个自然月，由服务端推导。 |
| `by` | SKU 排行为 `sku`，其余为 `null`。排行使用固定 Top 5 规则，按净额差额升序、同额按 SKU 升序。 |
| `currency` | 固定为 `GBP`。 |

| `kind` | `metric` | `focus` | 执行结果 |
| --- | --- | --- | --- |
| `metric` | `gross_sales`、`return_deduction` 或 `net_sales` | 与 `metric` 相同 | 所选月的 `value`。 |
| `comparison` | `return_deduction` | `return_delta` | 两期退货冲减额及本月减上月差额。 |
| `breakdown` | `net_sales` | `net_delta` 或 `return_impact` | 两期金额与完整拆解，按 `focus` 选主数字。 |
| `ranking` | `net_sales` | `net_delta` | 按功能规格 02 返回结果行和排序。 |

示例 · 选中 SKU 后问「其中退货变化拖累了多少？」

```json
{
  "version": 1,
  "kind": "breakdown",
  "metric": "net_sales",
  "focus": "return_impact",
  "context": { "month": "2010-02", "country": null, "sku": "85123A" },
  "previous_month": "2010-01",
  "by": null,
  "currency": "GBP"
}
```

### 3.3 响应与执行边界

- 对齐成功，后端按 QuerySpec 的字段验证组合和值，再把筛选参数绑定到固定的只读查询。既有查询接口的金额和结果结构沿用功能规格 01–04，问数响应附带本次已验证的 `query_spec`。界面显示月份、适用的基期、国家、SKU、币种，指标说明按同一版本词典呈现。
- `answer` 和 `no_data` 提交当轮有效会话条件，记录实际使用的规格快照。所查期间有记录且金额为零时返回 `answer`；双期仅一期有记录时，空侧按 `0.00` 计算并标记；双期均无匹配时返回 `no_data`。
- `clarify`、`out_of_range`、`unsupported` 在生成可执行规格前返回，附提示或候选，保持已确认状态。歧义消解后再统一应用问句中的变更。若已对齐的查询执行失败，返回 `query_error` 并保留该次规格供按原条件重试，已确认的会话状态沿用。
- 仅选中商品或清除标签时返回 `selection_applied` 和更新后的筛选，等下一条问句再生成 QuerySpec 并取数。历史回答与下钻使用各自的原始查询快照。

## 4. 筛选继承

| 本轮表达或操作 | 应用规则 |
| --- | --- |
| 未提及某项筛选 | 继承该项已确认值，包括已经清除的 `null`。 |
| 明确指定某项筛选 | 仅替换该项。「只看英国呢」设 `country = 'United Kingdom'`；「换成 2010 年 1 月呢」设 `month = '2010-01'`，环比基期随之改为 2009-12。 |
| 明确清除国家或 SKU | 支持「不限国家」「全部商品」和移除标签。对应字段设为 `null`，其余筛选保留。 |
| 点击排行的「追问此商品」 | 使用选中行的 SKU 编码，保留月份、国家和上一有效任务。提到「这款」但无已确认 SKU 时，提示选择。 |
| 只调整条件或请求按原口径重查 | 沿用上一有效问数的 `kind`、`metric`、`focus` 和 `by`。明确换指标时只切换任务组合，未提及的筛选继续继承。 |

## 5. 验收标准

按 [cases.json](../evaluation/cases.json) 从各自初始看板开启独立会话，顺序执行每一步。先按用例和下表核对 QuerySpec，再独立按 [gold.json](../evaluation/gold.json) 的步骤键比对返回金额或排行。普通问数核对两位小数的精确值和主数字方向，筛选操作核对状态和是否执行取数。

| 用例 | 规格与行为验收 | 金标验收 |
| --- | --- | --- |
| **F02 · 排行选中 SKU 后追问** | F02.1 为全市场、全商品的 2010-02 vs 2010-01 排行，`by=sku`、`focus=net_delta`。F02.2 选中 `85123A`，只改 SKU，只返回 `selection_applied`。F02.3 切为 `breakdown / net_sales / return_impact`，保留 2 月、1 月基期和全市场。 | 排行按 F02.1 金标核对行序及金额。F02.3 退货冲减额上月 £62.90、本月 £55.40，差额 **−£7.50**，主数字 **+£7.50**，说明退货减少抵消了部分净额下滑。 |
| **F03 · 只覆盖国家** | 首问为 2010-02、全市场、`85123A`，`metric / net_sales / net_sales`。追问「只看英国呢」只设 `country = 'United Kingdom'`，两轮 `previous_month = null`，首答仍显示全市场。 | F03.1 **£7,975.17**，F03.2 **£7,280.07**。 |
| **F04 · 只覆盖月份** | `metric / gross_sales / gross_sales`、英国、`85123A`。追问只把 2010-02 改成 2010-01，两轮 `previous_month = null`，首答保留 2 月的范围与金额。 | F04.1 **£7,317.77**，F04.2 **£12,678.44**。 |
| **F05 · 清除国家** | 首问为 2010-02、英国、`85123A`，`metric / return_deduction / return_deduction`。移除国家返回 `selection_applied`，`country = null`，无取数。重查仍为 2 月、同 SKU、全市场及同一单月指标，首答保留英国。 | F05.1 **£37.70**，F05.3 **£55.40**。 |

**完成条件** 四个用例的 8 个问数步骤均通过规格与金标核对，2 个筛选操作只产生指定的状态变更。页面展示本轮实际使用的口径，旧回答保留原范围。补充用 C02 与 C03 核对差额和影响的符号，用 B01 核对指代不明时保留已确认状态。
