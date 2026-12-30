# 电商 ChatBI

当前实现 [月度净销售额拆解](specs/01-monthly-net-sales-breakdown.md)，提供本地网页、查询函数和命令行入口。Retail 数据随项目提供，数据来源与许可见 [Retail 快照说明](data/retail/README.md)。

## 构建数据仓库

需要 Python 3.11+。在仓库根目录运行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m chatbi build
```

构建会校验 Parquet 指纹，执行随附的上游 SQL，核对事实表记录数和正负号，再将 DuckDB 写入 `data/warehouse.duckdb`。重复构建会先验证新库，再替换旧库。查询使用只读连接。

## 打开月度分析页面

完成数据仓库构建后，在仓库根目录运行：

```powershell
.\.venv\Scripts\python.exe -m chatbi serve
```

打开 [本地 ChatBI](http://127.0.0.1:8765/)。选择月份、国家和 SKU，然后点击「查询」。SKU 支持按编码或商品名搜索。页面默认对比 2010 年 2 月和 1 月，筛选选项和金额都来自本地 DuckDB。下方的 [商品拖累排行](specs/02-product-sales-drag-ranking.md) 使用同一组筛选，按环比差额列出最多 5 个下降商品。点排行中的「追问此商品」后，在 [问数面板](specs/03-multi-turn-filter-inheritance.md) 输入「其中退货影响多少？」和「只看英国呢？」可验证筛选继承。点击回答中的退货金额打开 [发票明细抽屉](specs/04-invoice-detail-drilldown.md)，双期回答可切换本月和上月，并按那条回答的筛选逐期对账。端口冲突时可传 `--port 8766`。用 Ctrl+C 停止服务。


## 月度查询与问答

```powershell
.\.venv\Scripts\python.exe -m chatbi monthly --month 2010-02
.\.venv\Scripts\python.exe -m chatbi monthly --month 2010-02 --country "United Kingdom" --sku 85123A
.\.venv\Scripts\python.exe -m chatbi ask --month 2010-02 "2 月退货比 1 月多了多少？"
.\.venv\Scripts\python.exe -m chatbi ask --month 2010-02 "相比 1 月，2 月退货变化对净销售额的影响是多少？"
```

`monthly` 接受明确的查询月份和筛选。`ask` 用规则路由首份规格的三种问法，并使用已确认的国家与 SKU 参数。两种入口都返回两期金额、带符号的变化和本轮实际筛选。默认比较期为所选月份的上一个自然月。

## 验收

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

C01–C04、F02–F05、F07–F08 的问句和起始条件读取自 [评测用例](evaluation/cases.json)，独立对照 [标准答案](evaluation/gold.json)。边界检查覆盖单侧有记录、零退货、无记录、无效月份、退货减少和查询失败、排行并列及只有一期有交易。

## 模型问数与对照评测

模型模式使用兼容 Chat Completions 的 JSON 接口。配置模型服务的 `/v1` 地址和模型名，远程服务需要密钥时通过 `CHATBI_MODEL_API_KEY` 环境变量提供。规则模式是默认入口。请求超时可用 `CHATBI_MODEL_TIMEOUT` 指定，默认 45 秒。

```powershell
$env:CHATBI_MODEL_BASE_URL = 'http://127.0.0.1:18081/v1'
$env:CHATBI_MODEL = 'qwen3-4b-instruct-2507-q4_k_m'
$env:CHATBI_MODEL_TIMEOUT = '150'
$env:CHATBI_MODEL_OUTPUT = 'schema'
.\.venv\Scripts\python.exe -m chatbi serve --intent-mode model --port 8766
```

本次本地复测使用 Qwen3-4B-Instruct-2507 Q4_K_M 和 llama.cpp。若已准备本次评测的缓存，可在一个终端启动本机模型服务，在另一个终端启动模型模式。

```powershell
.\.model-cache\llama-b13793\llama-server.exe -m .\.model-cache\qwen3-4b-instruct-2507-q4_k_m.gguf --host 127.0.0.1 --port 18081 --alias qwen3-4b-instruct-2507-q4_k_m -c 8192 -np 2 -t 8
```


复现评测时分别启动规则和模型服务，使用 Node.js 与 Playwright 执行相同用例。若 Playwright 由本机工具链提供，用 `CHATBI_PLAYWRIGHT` 指定其包路径。可通过 `CHATBI_BROWSER` 指定现有 Edge 或 Chrome。每次执行需指定独立的 JSON 输出路径。

```powershell
node evaluation/run_intent_eval.cjs --source rule --split dev --jobs 2 --url http://127.0.0.1:8765/ --out rule-dev.json
node evaluation/run_intent_eval.cjs --source model --split dev --jobs 2 --url http://127.0.0.1:8766/ --out model-dev.json
```

冻结模型、提示词和代码后，将 `--split` 换成 `holdout` 并指定新的输出文件。数据快照、用例及金标沿用 [第六份功能规格](specs/06-model-intent-queryspec-alignment.md)。

### 模型输出结构与回放

本地 llama.cpp 评测使用 `$env:CHATBI_MODEL_OUTPUT = 'schema'` 启用结构约束。已有兼容模型服务可以用 `json` 模式，服务端的结构与业务依据校验保持一致。一次问数最多尝试两次模型调用，共享 `CHATBI_MODEL_TIMEOUT`。模式、契约版本和模型配置可从 `/api/intent` 查看。

规格 08 复测使用 `evaluation/follow-up-cases.json` 和 `evaluation/follow-up-gold.json`，用回放脚本的 `--split independent --cases ... --gold ...` 参数指定；F08 可用 `--ids F08`。如需复跑 B1，在隔离副本使用 `git apply --reverse evaluation/spec07-model-baseline.patch` 恢复规格 07 的应用代码。
