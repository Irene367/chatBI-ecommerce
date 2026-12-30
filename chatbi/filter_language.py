"""Recognize explicit filter actions and current-product references in user text."""

import re


COUNTRY_CLEAR = re.compile(
    r"不限国家|所有国家|全市场"
    r"|(?:撤掉|取消|清除|移除|去掉|解除)(?:国家|市场)(?:的)?(?:筛选|限制)"
)
SKU_CLEAR = re.compile(
    r"不限(?:商品|货号|SKU)|全部商品|全商品|所有商品"
    r"|(?:所有|全部)货号(?:都)?(?:纳入|算上|包含)"
    r"|(?:撤掉|取消|清除|移除|去掉|解除)(?:商品|货号|SKU)(?:的)?(?:筛选|限制)",
    re.IGNORECASE,
)
SKU_REFERENCE = re.compile(
    r"这款|这件|这个商品|该商品|这个货号|该货号"
    r"|(?:当前|所选|已选中|最新的)(?:货号|商品|SKU)"
    r"|(?:我)?刚点的(?:商品|货号|SKU)"
    r"|(?:用|按|沿用)(?:最新|当前)的[^，。；,;]{1,24}(?:和|与|及)(?:货号|SKU)",
    re.IGNORECASE,
)
SKU_MENTION = re.compile(r"(?<![A-Za-z])(?:SKU|货号)\s*[:：]?\s*([\d][\da-zA-Z]*)", re.IGNORECASE)
PRODUCT_NAME = re.compile(r"商品名(?:称)?\s*(?:[:：]|为|是)\s*([^，。！？；,?!;]+)")
UNSPECIFIED_CLEAR = re.compile(
    r"(?:^|[，,。；;])\s*(?:请)?(?:撤掉|移除|取消|清除|去掉|解除)(?:当前(?:的)?)?(?:限制|筛选)"
    r"\s*(?=$|[，,。；;？！?!])"
)
NEGATED_FILTER = re.compile(r"排除|不要\s*(?:看|查|选|纳入|撤掉|取消)|不(?:看|查|选|纳入)|剔除|除了")
