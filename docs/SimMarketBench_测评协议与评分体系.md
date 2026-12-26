# SimMarketBench 测评协议与评分体系

**评分协议 v0.5** · [评测接入](../README.md#评测接入) · [技术报告](SimMarketBench_技术报告.md) · [已发布实验](../experiments/program/README.md)

SimMarketBench 衡量模型在信息有限、决策会影响后续市场的条件下，能否通过连续经营获得净收益。每项任务规定经营目标、可用资源和结算方式。裁判在经营期结束后结清收支，再把各局结果换算成可跨题汇总的分数。

两种模式分别排名。程序模式考察一次编写的策略在不同市场中的表现，逐轮模式考察模型随经营反馈持续调整决策的能力。两种模式共用各题的经营目标和资金基数。

## 测评方式

一局指从一个市场的初始状态运行到最终结算的完整经营过程。模型只能使用题面、公开接口和当时已披露的信息。不得读取裁判私有数据、隐藏状态、未来行情或其他参测方的交卷。

| 规则 | 程序模式（program） | 逐轮模式（interactive） |
| --- | --- | --- |
| 交付 | 用 Python 标准库编写 `/workspace/strategy.py`，实现 `decide(observation)` | 每轮读取 `/usr/local/share/marketing-task/live/observation.json`，将当轮动作写入 `/workspace/action.json` |
| 独立作答 | 每份程序提交后冻结，在各个市场执行，运行中不再调用模型 | 每个市场使用独立会话和工作区，模型逐轮参与决策 |
| 状态 | 每局启动新进程，局内可保留内存状态 | 同局各轮和当轮纠错沿用会话，允许上下文压缩 |
| 作答时间 | 每份程序 90 分钟 | 每轮 3,600 秒，协议不另设整局时限或交互次数上限 |
| 裁判时间 | 360 秒乘以计划市场数 | 每个市场任务 360 秒 |

**程序执行。** 源码上限 128 KiB，策略进程地址空间上限 256 MiB。初始化和每次决策各限 3 秒，每局累计响应时间上限 30 秒。禁止联网、创建子进程或通过文件跨局传递状态。标准输出供通信使用，单次编码后的响应含封装至多 256 KiB。

**逐轮提交。** 动作文件须为普通文件，内容为 JSON 对象，至多 256 KiB。按终端提示连续两次确认 `task_complete`。文件或业务校验未通过时，模型可以根据反馈在本轮剩余时间内修正并重新确认。计时不重置，所有尝试计入用量。通过的动作只执行一次，不能撤回。允许脚本辅助分析，预录动作回放和测试程序不能作为逐轮模型交卷。

## 如何组织可比较的测评

1. **确定范围。** 运行前固定模式、题包版本与摘要、各题市场列表、独立作答次数及资源限制。对同一题，各模型使用相同的市场种子和初始条件。决策不同，后续市场可以不同。
2. **记录环境。** 保存仓库提交、镜像摘要、Harbor 与代理版本、模型版本、推理和采样参数、工具权限及调度限制。比较时披露配置差异。
3. **执行计划。** 程序模式的每份程序都运行该题全部计划市场。逐轮模式按市场启动预定数量的独立会话。保留所有计划结果，不按收益挑选交卷。本地测试市场单独记录。
4. **核对结果。** 每局记录题号、市场标识、交卷或会话标识、结算状态、原始金额和得分。对异常保留日志及归因依据，先核齐计划再汇总。

当前题包配置为 2 CPU、2,048 MB 内存、8,192 MB 存储。裁判接受 Linux ARM64（`aarch64`）和 AMD64（`x86_64`），并检查 Python 3.11.15 和服务账户权限。程序模式请使用原生架构。ARM64 已通过本地测试，AMD64 已完成镜像构建，原生节点尚未验证。见[运行限制](../README.md#运行限制)。具体配置见[题包导出实现](../evaluation/export.py)及导出包中的 `task.toml`、`protocol.json`、`instruction.md` 和 `delivery.md`。

## 从经营收益到总分

### 单局得分

每题公开的 `scoring.md` 定义如何结清收入、成本和期末义务。衡量增量效果的任务按题目规定扣除同市场参照方案的结果。Harbor 的 `reward.txt` 记录经营金额，跨题汇总前须逐局换算。

- **P** 为有效结算的 `operating_gain_fen`，即经营净收益或增量净贡献，单位为人民币分。
- **C** 为该题预先固定的[资金基数](#附录初始可用资金表)，取[注册表](../registry.json)中的 `C_yuan` 乘以 100，单位也为分。

$$
S = 100 \times \frac{P}{|P| + C}
$$

有效局的分数严格介于 −100 和 100 之间。盈亏平衡得 0 分，盈利或亏损达到一个资金基数时分别得 50 分或 −50 分。同题收益越高，得分越高。收益绝对值越大，再增加同样金额对分数的影响越小。

### 无效局与故障

| 情况 | 计分和处理 |
| --- | --- |
| 合法结算，包括合法空动作、零收益和亏损 | 按实际金额计算，纳入经营统计 |
| 确认由模型造成的无效交卷、执行错误或超时 | 每个受影响的计划局记 −100 分，保留其余有效局。不得删局或重新作答择优 |
| 系统故障 | 暂停排名，按原计划修复并补跑。程序模式沿用原冻结程序 |
| 结果缺失、状态未知或归因待定 | 补齐证据并完成归因前不发布正式总分 |

若整份程序因模型原因无法执行，该程序对应的所有计划市场均记 −100 分。处罚分只用于计算成绩，不能换算为经营亏损。无效局的占位金额不进入经营统计。

### 汇总与排名

1. **程序模式**先对同一份程序的各市场得分取算术平均，再对该题各份独立交卷等权平均。
2. **逐轮模式**先对同一市场的各次独立会话得分取算术平均，再对该题各市场等权平均。
3. **模式总分**为 20 道题得分的算术平均。每题权重为 5%，经营规模、决策轮数和市场数量均不增加题目权重。

例如，某题只有一份程序和两个市场。资金基数为 100 元，两局分别盈利 100 元和亏损 25 元，单局得分为 50 和 −20，题分为 15。若第二局因模型错误未能结算，题分为 (50 − 100) / 2 = −25。先平均金额再换算会得到不同结果。

正式排名要求符合协议且覆盖全部 20 题的计划结果。已归因的模型失败计入计划，不另设最低有效率。按未舍入总分从高到低排序，相同总分并列，后续名次按已占位置顺延（如 1、1、3）。展示时的舍入不影响排序。实现见[单局评分](../evaluation/score.py)和[汇总排名](../evaluation/rank.py)。

## 如何解读和复算已发布结果

[程序模式实验](../experiments/program/README.md)覆盖 11 个模型、20 道题。每个模型每题冻结一份程序，在同题共用的 30 个市场上运行。共 220 份程序、6,600 局，其中 6,580 局有效，20 局无效。另有 440 局交卷检查，未计入榜单。这些样本量仅描述本次实验。

本次实验有 20 份交卷在生成阶段达到作答时限。裁判已收到可运行的程序，仍按冻结程序在各市场的实际表现计分。生成阶段的超时标记与复评时的无效局分开统计，前者按交卷计数，后者按市场计数。

- [逐局结果](../experiments/program/final/markets.csv)可用于核对状态、收益与得分。[策略源码](../experiments/program/strategies/)按模型和题号组织。
- 有效完成率以计划局数为分母。比较盈利比例时需区分[榜单](../experiments/program/final/ranking.csv)中占全部计划局的比例和[统计表](../experiments/program/analysis/tables/summary.csv)中占有效局的比例。
- 本次实验采用配对自助法估计 95% 区间。在每题内有放回地抽取市场，各模型共用同一组抽样下标。重复 10,000 次，随机种子为 20261223，取第 2.5 和 97.5 百分位。区间反映固定题目和已提交程序下的市场抽样波动，无法估计重新生成程序带来的差异。

按[复算步骤](../README.md#复算结果)可从归档数据重新生成统计表并校验结果，无需再次调用模型。

## 附录初始可用资金表

**资金表 v0.4 · 评分协议 v0.5 · 2026 年 12 月 14 日**　[单局得分](#单局得分) · [评分实现](../evaluation/score.py) · [资金基数注册表](../registry.json)

取首轮提交动作前的可用余额 C。优先取可动用的经营现金，只有专项钱包时取该余额。已付、已冻结、不可动用的部分排除，尚未入账的未来收支不提前扣加。库存、应收款和经营中回笼的资金不再加到有现金账户的题上。人民币元与分按 1∶100 换算，两个入口共用本表。

| 题目与公开依据 | C（元） | 首轮字段或替代依据 | 取值说明 |
| --- | ---: | --- | --- |
| [01 洗护](../tasks/program/01-washcare-auto-scale/environment/public/interface.md) | 3,000,000 | `budget_remaining_fen` | 获客专项余额 |
| [02 清洗](../tasks/program/02-cleaning-lead-acquisition/environment/public/interface.md) | 100,000 | `finance.available_fen` | 取经营现金，48 万推广限额不叠加 |
| [03 耳机](../tasks/program/03-sport-earphones/environment/public/interface.md) | 360,000 | `remaining_fen` | 媒体和试验经费 |
| [04 循环扇](../tasks/program/04-national-distribution/environment/public/interface.md) | 30,000,000 | `cash_fen` | 取年初现金，不用年度媒体限额 |
| [05 坚果](../tasks/program/05-nut-gifting/environment/public/interface.md) | 190,000 | `cash_fen` | 仅上游采购金，承购合同另在终账结算 |
| [06 通勤鞋](../tasks/program/06-commute-shoes/environment/public/interface.md) | 280,000 | `discovery.wallet_fen` | 仅首访专项余额，不追加货品估值 |
| [07 背包](../tasks/program/07-commute-backpack/environment/public/interface.md) | 420,000 | `remaining_fen` | 达人项目余额 |
| [08 清洁电器](../tasks/program/08-rental-cleaning/environment/public/interface.md) | 220,000 | `remaining_yuan` | 内容项目余额 |
| [09 餐饮软件](../tasks/program/09-restaurant-saas/environment/public/interface.md) | 260,000 | `remaining_yuan` | 营销跟进余额 |
| [10 户外店播](../tasks/program/10-outdoor-store/environment/public/interface.md) | 520,000 | `cash_fen` | 现金 52 万，交接净资产仍用来核算收益 |
| [11 女装店播](../tasks/program/11-apparel-live/environment/public/environment.md) | 136,983 | `rack` | 替代值，按开场可售货盘成本折算 |
| [12 餐饮团购](../tasks/program/12-dining/environment/public/environment.md) | 59,000 | `cash_fen` | 12 万减已付 6.1 万 |
| [13 笔记工具](../tasks/program/13-note-activation/environment/public/environment.md) | 175,000 | `cash_fen` | 25 万减已付 7.5 万 |
| [14 听众召回](../tasks/program/14-audio-recall/environment/public/environment.md) | 20,300 | `listeners` | 替代值，按名单一次标准服务折算 |
| [15 团队协作](../tasks/program/15-team-invites/environment/public/environment.md) | 147,000 | `cash_fen` | 18 万减已付 3.3 万 |
| [16 即时零售](../tasks/program/16-merchant-recruit/environment/public/environment.md) | 1,910,000 | `available_cash_fen` | 200 万减已付 9 万 |
| [17 网约车](../tasks/program/17-ride-incentives/environment/public/environment.md) | 300,000 | `available_fen` | 取可用周转金，15 万激励子限额不叠加 |
| [18 县域服务商](../tasks/program/18-county-partners/environment/public/environment.md) | 2,000,000 | `available_fen` | 首周合同费在经营中结算 |
| [19 会展酒店](../tasks/program/19-convention-hotel/environment/public/scoring.md) | 2,500,000 | `交接账` | 首日经营权费在首轮动作后支付 |
| [20 手机回收](../tasks/program/20-phone-buyback/environment/public/interface.md) | 5,740,000 | `available_yuan` | 620 万减已付 46 万 |

### 两题的替代值

**11 女装店播。** 没有可支配现金。用可调配实物按交接单列示的货款成本计价，六款合计 565×37 + 380×76 + 182×158 + 324×94 + 277×62 + 212×51 = **136,983 元**。未售退回，货盘估值不形成新增支出。已签制作与预热费 44,000 元不能重新分配，只在净收益中扣一次。

**14 听众召回。** 没有货盘或专项拨款。取交接名单每人一条消息和一次试听的标准服务金额，10,000×（0.38 + 1.65）= **20,300 元**。一次是统一计价单位，不表示每人都有资格、都会获赠试听，也不限制八周里实际触达的次数。未把模型可选立减或实际续订率写进分母。

这两项是本版为评分选定的资源折算约定，不增加业务预算。05、06 也只能取部分活动的钱包。四题都不能把分数反推为企业整体资本收益率。相同公式让分数有共同范围，仍保留不同项目经营期限与利润空间的差异。
