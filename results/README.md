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

## 试跑及故障记录

[pilot/](pilot/)、[pilot-v2/](pilot-v2/) 和 [stability-check/](stability-check/) 保存试跑或稳定性验证证据。[formal/](formal/) 保存早期故障批次的配置、全部 60 项逐轮结果和 k6 汇总、以及以下诊断样本的原始事件。原机器下载副本保留该批次的完整原始日志与事件。

- 第一轮 C、160 请求/秒出现成功响应和超时并存。
- 第一轮 C、D、A、240 请求/秒均无成功响应。
- 第一轮 D、320 请求/秒短暂恢复，随后的 A、320 请求/秒再次失效。
- 第二轮 B、80 请求/秒仍无成功响应。

发布归档对各批次 `config.json` 中的 `workload` 和 `out` 使用项目相对路径。其余字段、统计表、工作负载与保留的原始事件沿用服务器记录。

## 输入数据

运行 [fetch.sh](../fetch.sh) 可恢复 NYC TLC 黄色出租车 2024 年 1 月 Parquet 与区划 CSV。 [data_manifest.json](../data_manifest.json) 保存两份输入的 SHA-256、清洗行数及负载生成参数。Git 归档保留由这些输入产生的冻结负载、原始测量数据和汇总。 [TLC Trip Record Data](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page)
