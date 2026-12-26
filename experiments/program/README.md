# SimMarketBench 程序模式实验

[技术报告](../../docs/SimMarketBench_技术报告.md) · [评分协议](../../docs/SimMarketBench_测评协议与评分体系.md) · [策略源码](strategies/) · [复算步骤](#复算步骤)

本次实验为每个模型在每道题上选定一份程序，在同题共享的 30 个市场中独立运行。11 个模型、20 道题共 220 份程序、6,600 局，其中 6,580 局有效，20 局无效。交卷时另有 440 局程序检查，不计入排名。

## 最终榜单

| 排名 | 模型 | 均分 | 有效局 | 单题第一 |
|---:|---|---:|---:|---:|
| 1 | GPT-6.3 Astra | -2.342 | 600/600 | 11 |
| 2 | MiniMax M4 | -10.860 | 600/600 | 2 |
| 3 | Seed Evolving | -12.145 | 600/600 | 1 |
| 4 | Qwen 4 Max | -13.964 | 600/600 | 2 |
| 5 | Gemini 4 Carbon | -15.476 | 596/600 | 3 |
| 6 | HY 4 | -17.563 | 600/600 | 0 |
| 7 | GLM-5.4 | -17.592 | 600/600 | 0 |
| 8 | DeepSeek V4.1 Flash | -18.697 | 595/600 | 1 |
| 9 | Claude Fable 5.2 | -18.738 | 600/600 | 0 |
| 10 | Claude Opus 5.6 | -18.815 | 589/600 | 0 |
| 11 | Kimi K3.1 Pro | -20.737 | 600/600 | 0 |

按未舍入总分排名，上表展示三位小数。每题先平均 30 局的得分，再对 20 题等权平均。有效局以人民币分计算结清收益 P 和资金基数 C，得分为 `100 × P / (|P| + C)`。本次 20 个无效局各计 −100 分，经营金额留空。

[完整榜单](final/ranking.csv) · [逐题成绩](final/tasks.csv) · [逐局结果](final/markets.csv) · [综合分与区间](analysis/tables/summary.csv)

## 实验配置

[模型配置](analysis/tables/models.csv)列出推理强度、接口协议、单次输出参数和记录缺口。各模型使用当时接口支持的最高推理档位，计算预算可能不同。24 份作答的输出上限未核实。

[交卷记录](analysis/tables/submissions.csv)按模型和题号列出策略路径、SHA-256、题包与市场版本。路径以该 CSV 所在目录为基准。218 份来自 Benchmark 服务，另 2 份来自本地 Harbor。27 份明确记为补跑，18 份明确未补跑，175 份未标注。20 份交卷在生成阶段超时，但裁判收到了可运行的程序，仍按复评结果计分。

## 数据与方法

| 公开材料 | 可核对的内容 |
| --- | --- |
| [题目与资金基数](final/questions.csv) · [共享种子](final/seeds.json) · [起点摘要](final/openings.csv) | 每道题的结算口径及 600 个市场的定义和首轮观测摘要 |
| [逐题账目](analysis/tables/ledger/) · [案例](analysis/cases/) | 按题号、模型和种子核对收支。收支拆项以元列示，结算金额以分保存 |
| [六维标准](analysis/coding/guide.md) · [逐项证据](analysis/tables/evidence.csv) · [决策说明](analysis/coding/decisions.csv) | 1,320 项标签及对应源码。标签用于分析，不参与计分 |
| [任务校准](../../docs/calibration.csv) | 任务设计阶段的独立实验，不参与模型排名 |

技术报告图 5 和综合统计以有效局为正收益率分母，原始榜单的盈利率以每个模型的 600 个计划局为分母。金额和差额分别从未舍入值计算。

95% 区间采用配对自助法。固定题目和程序，在每题内有放回抽取 30 个市场，各模型共享下标。NumPy 随机种子为 20261223，重复 10,000 次，线性插值计算两侧百分位数。逐题剔除时，对剩余 19 题重新等权排名。

策略分组比较只计入两组都存在的题。对每道题按标签分组，比较本题得分，再用相同分组比较其余 19 题均分。各可比较题等权，结果只能描述关联。

## 复算步骤

在仓库根目录使用 Python 3.12 和独立虚拟环境。先核验发布文件，再生成本地结果。以下命令使用 `shasum`，也可用 `sha256sum -c` 核验清单。

```sh
shasum -a 256 -c experiments/program/SHA256SUMS
python -m pip install -r experiments/program/requirements.txt
python experiments/program/analysis/annotate.py
python experiments/program/analysis/render.py
python experiments/program/analysis/verify.py
shasum -a 256 -c experiments/program/SHA256SUMS.generated
```

[annotate.py](analysis/annotate.py) 调用 [audit.py](analysis/audit.py) 核对源码哈希、收支、成绩及排名，再按已发布的标注生成统计。[render.py](analysis/render.py) 生成本地图表和报告。[verify.py](analysis/verify.py) 用十进制金额和独立重采样交叉核验分数、区间、图表数据、案例和链接。

## 本地生成结果

复算后用浏览器打开 `experiments/program/analysis/` 下的 `SimMarketBench-Experiments.html` 阅读第六章，或打开 `report.html` 查看策略、代码摘录和账目。图 5–7 的复算版本位于 `docs/figures/program-*.svg`。技术报告中的编号图表保留原发布版。

下表文件均在 `experiments/program/analysis/tables/` 下生成。

| 文件 | 内容 |
| --- | --- |
| `markets.csv`、`by_question.csv` | 600 个市场的结果和逐题统计 |
| `pairs.csv`、`contributions.csv` | 55 组模型配对分差、区间和各题贡献 |
| `strategies.csv` | 220 份策略的标签、表现和逐题剔除排名 |
| `styles.csv`、`contrasts.csv` | 六维标签计数和同题分组比较 |
| `ledger/01_mean.csv` 至 `ledger/20_mean.csv` | 各模型有效局的平均收支和经营指标 |

## 复现范围

复算使用已发布的账目、程序、起点摘要和标注，不调用模型或执行策略。每个市场只发布一组起点摘要，公开脚本无法逐份重新比对当时 11 份程序收到的首轮观测。完整调用日志和逐步操作轨迹未发布，无法从这些数据重建作答过程或估计首次交付成功率。运行新测评见[评测接入](../../README.md#评测接入)。
