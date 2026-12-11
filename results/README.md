# 实验数据归档

## 正式批次

[formal-bounded/](formal-bounded/) 是报告正文的口径。48 个测量项各有一份 k6 汇总 JSON、一份控制台日志和一份压缩 JSONL 时序事件。

| 文件 | 内容 |
|---|---|
| [config.json](formal-bounded/config.json) | 测量参数、k6 版本、正式代码及工作负载 SHA-256 |
| [workload.json](formal-bounded/workload.json) | 正式批次实际回放的 1,000 条请求 |
| [raw/](formal-bounded/raw/) | 48 份汇总、48 份日志、48 份原始事件，文件名包含轮次、到达率和变体 |
| [runs.csv](formal-bounded/runs.csv) | 每项压测延迟、请求计数、失败率及达标判断 |
| [aggregate.csv](formal-bounded/aggregate.csv) | 各组各档的三轮统计 |
| [capacity.csv](formal-bounded/capacity.csv) | 每组最高实测达标档及该档成功吞吐 |
| [correctness-bounded.json](correctness-bounded.json) | 28 项查询正确性检查 |
| [diagnosis.json](diagnosis.json) | 代表性 SQL 的执行计划、缓冲区指标和索引大小 |

## 输入数据

运行 [fetch.sh](../fetch.sh) 可恢复 NYC TLC 黄色出租车 2024 年 1 月 Parquet 与区划 CSV。 [data_manifest.json](../data_manifest.json) 保存两份输入的 SHA-256、清洗行数及负载生成参数。Git 归档保留由这些输入产生的冻结负载、原始测量数据和汇总。 [TLC Trip Record Data](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
