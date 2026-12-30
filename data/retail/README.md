# Retail 数据快照

- 数据来源为 D. Chen (2012) 的 [Online Retail II](https://doi.org/10.24432/C5CG6D)，使用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 许可。
- Parquet 和三个建表脚本取自 [Retail Intelligence Platform 固定提交](https://github.com/S-Harshni/Retail-Intelligence-Platform/tree/9138da0272c29f9e8dc0b61a06cba69b901dd98f)，由项目仓库原样复制。上游 Parquet 为 UCI 工作簿的格式转换，并新增工作表及原行号。
- 三个 SQL 脚本保留上游 [MIT 许可证](LICENSE)。
- 文件 `online_retail_ii.parquet` 的 SHA-256 为 `e663c2efcdea7fcd08263dd98f6048a74a4bf8971ec4dbec262e46575a036759`。原始 Parquet 为 1,067,371 行，按上游规则去重、分类后，`fact_sales` 有 1,032,918 行销售或退货事件。
