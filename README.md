# 基于真实出租车行程的区域热度查询优化

华东师范大学《系统优化》课程项目二。使用 NYC TLC 2024 年 1 月黄色出租车行程构建 12 区域热度查询，在同一台 Linux 服务器上比较两项优化及其组合。应用层将逐区域 SQL 改为单次批量查询。数据库层在独立单列索引的基础上增加区域与上车时间的联合索引。

[完整实验报告](docs/实验报告.md) · [环境与配置](docs/实验环境.md) · [实验数据索引](results/README.md)

## 正式结果

服务目标为成功请求的 p95 ≤ 200 ms、失败率 ≤ 1%，同一档位的三轮均须通过。正式实验每组测试 40、80、160、320 请求/秒。

| 组别 | 批量查询 | 联合索引 | 最高实测达标档（请求/秒） |
|---|---|---|---:|
| A | 否 | 否 | 80 |
| B | 是 | 否 | 320 |
| C | 否 | 是 | 160 |
| D | 是 | 是 | 320 |

320 是正式实验的最高测试档。在该档，B、D 的三轮 p95 中位数分别为 62 ms、18 ms。[原始汇总表](results/formal-bounded/capacity.csv)

## 在 Linux 服务器复现

准备非 root 用户、Conda、Bash、`curl`、`tar`、`sha256sum`、下载网络和数 GiB 的空闲空间。正式实验运行在 Linux x86-64。以下命令从仓库根目录运行。

```bash
conda create -n taxi-lab --override-channels -c conda-forge \
  --strict-channel-priority python=3.12 postgresql=17.12 pip -y
conda activate taxi-lab
python -m pip install -r requirements.txt

bash scripts/reproduce.sh
```

已有同名环境时，可以核对 Python 和 PostgreSQL 版本后复用。复现脚本下载公开输入并校验 SHA-256，在本次运行专用的目录建库，通过本地回环启动 API，依次运行正确性验证、执行计划采样和 48 项正式压测，结束时停止其启动的 API 和数据库。正式压测约 35 分钟，下载和建库耗时另计。默认输出写入 `results/reproduction/` 下的独立目录。

[报告第 8 节](docs/实验报告.md#8-复现流程及交付物清单)提供逐步命令、端口检查、结果核对和绘图方法。运行 `bash scripts/reproduce.sh --help` 可查看自定义输出目录的用法。

## 文件入口

| 路径 | 内容 |
|---|---|
| [app.py](app.py)、[prepare.py](prepare.py) | API、四组 SQL 访问路径、建表与建索引 |
| [benchmark.py](benchmark.py)、[bench.js](bench.js) | 逐项测量、k6 请求回放和统计 |
| [verify.py](verify.py)、[diagnose.py](diagnose.py) | 与 Parquet 计算结果交叉验证、数据库执行计划与索引大小 |
| [scripts/reproduce.sh](scripts/reproduce.sh)、[fetch.sh](fetch.sh)、[db.sh](db.sh) | 完整复现入口、数据下载、独立数据库实例 |
| [workload.json](workload.json)、[data_manifest.json](data_manifest.json) | 冻结请求和输入哈希 |
| [results/formal-bounded/](results/formal-bounded/) | 正式配置、逐轮记录、统计表及 48 组原始事件 |

借助 ChatGPT Codex 讨论实验设计、起草代码与复现脚本并整理报告。实验者实际在服务器执行测量，归档中的原始数据来自服务器运行。运行复现脚本无需模型或形式化求解器。详细范围见[报告第 8.4 节](docs/实验报告.md#84-实验文件归档)。
