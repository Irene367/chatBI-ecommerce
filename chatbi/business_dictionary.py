"""Versioned metric definitions and entity aliases for conversational queries."""

DICTIONARY_VERSION = 1
CURRENCY = "GBP"

METRICS = {
    "gross_sales": {
        "aliases": ("毛销售额", "销售毛额"),
        "description": "按销售发票日期归属，汇总销售行金额。后来退货的销售仍计入原期毛销售额。",
    },
    "return_deduction": {
        "aliases": ("退货冲减额", "退货金额", "退货"),
        "description": "按退货发票日期归属，对退货行金额求和后取反。汇总按非负值展示，发票明细保留负号。",
    },
    "net_sales": {
        "aliases": ("净销售额", "销售净额"),
        "description": "当期毛销售额减去当期退货冲减额，退货按退货发票日期归属。",
    },
    "sales_order_count": {
        "aliases": ("销售订单数", "销售发票数", "订单数"),
        "description": "筛选范围内按销售发票号去重。同一发票可含多个商品，各商品订单数不可直接相加。",
    },
    "gross_delta": {
        "description": "本月毛销售额减去上月毛销售额。",
    },
    "return_delta": {
        "description": "本月退货冲减额减去上月退货冲减额。正值表示退货冲减增加。",
    },
    "return_impact": {
        "description": "上月退货冲减额减去本月退货冲减额。正值表示退货减少，对净销售额有正向影响。",
    },
    "net_delta": {
        "description": "本月净销售额减去上月净销售额，等于毛销售额变化加上退货对净销售额的影响。",
    },
}

COUNTRY_ALIASES = {
    "英国": "United Kingdom", "法国": "France", "荷兰": "Netherlands",
    "德国": "Germany", "美国": "USA", "澳大利亚": "Australia",
    "日本": "Japan", "西班牙": "Spain", "葡萄牙": "Portugal",
}


def mentions_metric(question: str, metric: str) -> bool:
    return any(alias in question for alias in METRICS[metric]["aliases"])
