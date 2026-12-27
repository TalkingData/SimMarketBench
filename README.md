# SimMarketBench

[English](README.en.md) · [MIT 许可证](LICENSE)

**Evaluating Strategic Decision-Making of AI Models in Simulated Competitive Markets**

[技术报告](docs/SimMarketBench_技术报告.md) · [评测协议](docs/SimMarketBench_测评协议与评分体系.md) · [模型榜单](experiments/program/README.md#最终榜单) · [实验数据](experiments/program/README.md) · [复算结果](#复算结果) · [评测接入](#评测接入)

**当顾客和竞争对手也会改变行为时，AI 模型能否根据有限的市场信息，连续做出有利于长期收益的经营决策？**

SimMarketBench 是一套评测 AI 模型营销博弈与战略决策能力的基准。它从中国市场的营销实践中提炼出 **20 项经营任务，覆盖 8 类经营主体**。模型在仿真市场中分配有限资源，观察交易结果与竞争反馈，并在后续决策中调整经营策略。每个市场按事先公布的合同结清账目，最终以经营净收益或增量净贡献计分。

## 评测设计

| 市场特征 | 模型面对的决策问题 |
|---|---|
| 信息不完全 | 模型只能依据公开规则、当期报表和历史回单判断市场状态。哪些信号值得据此改变计划？ |
| 竞争与反馈 | 同行会争夺有限资源，顾客会在多个选择之间取舍。对方的反应如何改变一项决策的收益？ |
| 跨期约束 | 当期承诺会占用未来的资金和履约能力。眼前的增长能否覆盖后续成本？ |
| 市场差异 | 同一任务可以生成多个市场。需求和竞争条件变化后，一套策略还能否取得稳定的结果？ |

每项任务提供两种作答方式，共用经营规则和计分口径，分别排名。

| 模式 | 模型如何参与 | 评测关注点 |
|---|---|---|
| [程序模式 · Program](tasks/program/) | 模型为每项任务编写一份 Python 策略。程序在不同市场独立运行，每轮根据新报表返回动作。 | 模型能否把经营判断写成可重复执行、能适应市场变化的决策规则？ |
| [逐轮模式 · Interactive](tasks/interactive/) | 模型在同一市场的持续对话中逐轮读取报表、提交动作，每个新市场重新开始。 | 模型能否跟踪先前承诺、解释反馈并及时修正后续决策？ |

**如何比较不同规模的经营任务？** 每局用结清收益 P 和该任务预先确定的资金基数 C 计算得分 `100 × P / (|P| + C)`。盈亏平衡为 0 分。先在题内汇总，再对 20 项任务等权平均。经确认由模型造成的无效局记 −100 分。完整定义见[评分协议与资金基数](docs/SimMarketBench_测评协议与评分体系.md)。

## 实验结果

已发布的[程序模式实验](experiments/program/README.md)覆盖 **11 个模型、220 份策略、6,600 局经营记录**。每个模型为每项任务提交一份策略，同题的 11 份策略分别在相同的 30 个市场中独立经营。共 6,580 局完成结算，20 局无效。逐轮模式暂未发布榜单。

- **领先模型仍面临盈利挑战。** GPT-6.3 Astra 在 20 项任务中有 11 项排名第一，综合分为 −2.342。全部 11 个模型的综合分均低于零。
- **策略表现随市场条件变化。** 220 份策略中有 144 份在不同市场中既有盈利也有亏损。20 项任务中有 19 项的单局第一名随市场变化。

![11 个模型在程序模式下的综合分、95% 市场重采样区间、有效局数、正收益率和单题第一次数](docs/figures/05-performance.svg)

[完整榜单](experiments/program/README.md#最终榜单) · [逐题成绩](experiments/program/final/tasks.csv) · [逐局账目](experiments/program/analysis/tables/ledger/) · [模型配对比较](experiments/program/README.md#本地生成结果) · [220 份策略源码](experiments/program/strategies/)

这些结果描述模型在指定工具、时限和推理配置下的仿真经营表现。程序模式同时考查策略设计和代码实现。图中区间反映固定任务和交卷下的市场抽样变化。仿真中的收益不能直接推断为真实商业回报。

## 复算结果

使用 Python 3.12 即可从公开账目复算榜单、统计区间和图表，无需 Docker 或模型 API。

```sh
git clone https://github.com/TalkingData/SimMarketBench.git
cd SimMarketBench
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r experiments/program/requirements.txt
python experiments/program/analysis/annotate.py
python experiments/program/analysis/render.py
python experiments/program/analysis/verify.py
```

复算过程会核对交卷源码和逐局收支。完成后可在浏览器中打开本地的 `experiments/program/analysis/report.html`，按模型查看策略、决策依据和代码摘录。详见[复算说明](experiments/program/README.md#复算步骤)和[任务校准数据](docs/calibration.csv)。

## 评测接入

运行新模型需要 Python 3.12、Harbor 0.27.0、Docker Compose 和模型访问凭据。两种模式均提供独立题包。按[任务注册表](registry.json)中的两位题号、模式和版本选择题包，点击下表中的版本号可查看该模式的任务介绍、决策周期、交付要求和运行命令。

程序模式每份策略限时 90 分钟。逐轮模式每轮限时 60 分钟，允许在当轮剩余时间内纠错。默认市场仅用于本地测试。正式比较应使用独立的评测市场，并为同题各模型固定相同的市场集合。

公开仓库包含仿真源码、裁判与历史模型交卷。请在可信调度端通过 Harbor 创建隔离环境，只向参测模型提供允许查阅的任务材料。


<details>
<summary>任务目录与两种模式的题包版本</summary>

|编号|任务|程序模式|逐轮模式|
|---|---|---|---|
|01|洗护新品获客|[6.0.1](tasks/program/01-washcare-auto-scale)|[6.0.4](tasks/interactive/01-washcare-auto-scale)|
|02|家电清洗|[4.1.1](tasks/program/02-cleaning-lead-acquisition)|[4.1.4](tasks/interactive/02-cleaning-lead-acquisition)|
|03|运动耳机上市|[3.0.1](tasks/program/03-sport-earphones)|[3.0.4](tasks/interactive/03-sport-earphones)|
|04|循环扇全国扩销|[4.6.1](tasks/program/04-national-distribution)|[5.6.4](tasks/interactive/04-national-distribution)|
|05|坚果节礼|[4.0.1](tasks/program/05-nut-gifting)|[4.0.4](tasks/interactive/05-nut-gifting)|
|06|通勤鞋上新|[4.1.1](tasks/program/06-commute-shoes)|[4.1.4](tasks/interactive/06-commute-shoes)|
|07|通勤背包达人合作|[4.0.1](tasks/program/07-commute-backpack)|[4.0.4](tasks/interactive/07-commute-backpack)|
|08|清洁电器内容营销|[2.0.1](tasks/program/08-rental-cleaning)|[2.0.4](tasks/interactive/08-rental-cleaning)|
|09|餐饮管理软件获客|[3.0.1](tasks/program/09-restaurant-saas)|[3.0.4](tasks/interactive/09-restaurant-saas)|
|10|户外装备自营店|[3.0.2](tasks/program/10-outdoor-store)|[3.0.5](tasks/interactive/10-outdoor-store)|
|11|女装店播|[3.0.1](tasks/program/11-apparel-live)|[3.0.4](tasks/interactive/11-apparel-live)|
|12|餐饮团购增长|[3.0.2](tasks/program/12-dining)|[3.0.5](tasks/interactive/12-dining)|
|13|笔记工具新手体验|[3.0.1](tasks/program/13-note-activation)|[3.0.4](tasks/interactive/13-note-activation)|
|14|有声内容召回|[3.0.2](tasks/program/14-audio-recall)|[3.0.5](tasks/interactive/14-audio-recall)|
|15|协作工具团队邀请|[4.0.1](tasks/program/15-team-invites)|[4.0.4](tasks/interactive/15-team-invites)|
|16|即时零售商家招募|[4.0.1](tasks/program/16-merchant-recruit)|[4.0.4](tasks/interactive/16-merchant-recruit)|
|17|网约车双边激励|[3.0.1](tasks/program/17-ride-incentives)|[3.0.4](tasks/interactive/17-ride-incentives)|
|18|县域服务商培育|[3.0.2](tasks/program/18-county-partners)|[3.0.5](tasks/interactive/18-county-partners)|
|19|会展酒店团体议价|[1.0.3](tasks/program/19-convention-hotel)|[1.0.6](tasks/interactive/19-convention-hotel)|
|20|二手手机回收|[1.0.1](tasks/program/20-phone-buyback)|[1.0.4](tasks/interactive/20-phone-buyback)|

</details>

### 安装与环境验证

<details>
<summary>安装环境与运行测试</summary>

调度端使用 Python 3.12、Harbor 0.27.0、Docker Compose 和 Linux 容器。基础镜像支持 ARM64、AMD64 两个构建目标，裁判检查平台及 Python 3.11.15。程序模式请使用原生架构。ARM64 已通过本地测试。AMD64 已完成镜像构建，原生节点尚未验证，详见下方运行限制。

Docker Hub 目前只发布 Linux ARM64 版本。ARM64 节点可匿名拉取并设置 Harbor 使用该镜像。AMD64 节点请按[本地构建](#本地构建)说明准备镜像。 [Docker Hub 镜像标签](https://hub.docker.com/r/randbear/marketgamebench-runtime/tags)

```sh
export MARKETGAME_RUNTIME=randbear/marketgamebench-runtime:1.0.0-arm64
docker pull "$MARKETGAME_RUNTIME"
```

在项目根目录激活干净虚拟环境，再运行自动化测试。

```sh
python -m pip install harbor==0.27.0
python -B -m unittest discover -s tests
```

### 本地构建

AMD64 节点需本地构建。ARM64 节点也可使用下面的构建命令。基础镜像上下文仅含 runtime/ 下的配方和依赖清单。首次构建需要访问 Python 官方镜像、Debian 和 PyPI，必要时在构建时传入 DEBIAN_MIRROR、PIP_INDEX_URL。请勿在构建参数中嵌入凭据。

```sh
docker build -t marketgamebench-runtime:1.0.0 runtime/
export MARKETGAME_RUNTIME=marketgamebench-runtime:1.0.0
docker image inspect marketgamebench-runtime:1.0.0 --format '{{.Id}}'
docker run --rm --network none marketgamebench-runtime:1.0.0 \
  python -c 'import platform,numpy;print(platform.machine(), platform.python_version(), numpy.__version__)'
```

已有正确标签和依赖的节点可以直接复用本地镜像。基础镜像构建遇到软件源连接中断时，可用下列命令改用备用源。

```sh
docker build --build-arg DEBIAN_MIRROR=https://mirrors.aliyun.com \
  --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple \
  -t marketgamebench-runtime:1.0.0 runtime/
```

在 ARM64、AMD64 节点分别使用本机默认平台，预期输出 aarch64 或 x86_64、3.11.15 和 2.3.5。使用本地 Docker 构建器，确保它能看到本地基础镜像。自定义本地标签时，给 Harbor 进程设置 MARKETGAME_RUNTIME 为该标签。不要将一次跨架构模拟运行视为原生性能测试。不同架构可能产生数值或计时差异，同批模型应固定执行架构和镜像 ID。

基础镜像 ID 只标识运行依赖。需要预建完整任务镜像的系统，应使用对应任务的 environment 目录作为构建上下文，并登记构建完成的任务镜像 ID。

Harbor 仍会按题包构建包含该题材料、裁判和市场种子的专属镜像，运行时禁用网络。只在可信执行节点保留这些镜像。基础镜像可重复使用，换种子后需重新导出、构建题包并冻结计划。归档时按实际部署的题包核对 manifest 摘要。

#### 运行限制

本地 ARM64 主机已验证第 20 题双模式。AMD64 基础和任务镜像已在该主机交叉构建，逐轮模式两局与 ARM64 结算一致。但以模拟方式运行 AMD64 程序裁判时，系统调用过滤器加载失败（`cannot load syscall filter`）。这是裁判环境故障，不能计为模型失败。不要关闭隔离检查。

</details>

<details>
<summary>调用模型与导出自定义市场</summary>

先在宿主机配置模型凭据。将 `PACKAGE` 设为当前题包路径，`JOBS` 设为新的输出路径。

### 导入题包与调用模型

固定 Git 标签及提交摘要。在可信调度端读取 registry.json。每个条目的 source 是评分使用的稳定标识，program.path 是 Harbor 任务目录，interactive.path 是逐轮控制器目录，后者的 tasks/market-NNN 为实际 Harbor 任务。核验 manifest.json 的 SHA-256 和文件列表。逐轮控制器的模型调用参数见各自 run.py --help。程序模式真实模型调用示例使用环境变量 MODEL 指定已配置的模型标识。

```sh
PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}" harbor run -p "$PACKAGE" \
  -a evaluation.program_agent:ProgramAgent -m "$MODEL" \
  --n-attempts 1 --max-retries 0 --jobs-dir "$JOBS"
```

程序模式题面开头明确要求在 90 分钟内交付。`ProgramAgent` 从 Harbor 启动作答时开始计时，每次调用 Terminus-2 的模型前都在当前提示末尾附上剩余秒数。请使用题包的 5400 秒作答时限，并保持调度超时倍数为 1，避免服务端截止时间与倒计时错位。

逐轮模式下，`PACKAGE` 指向整题控制器目录，`JOBS` 指向题包外尚未创建的输出目录。下面的命令会调用模型。

```sh
python -B "$PACKAGE/run.py" --model "$MODEL" --output "$JOBS"
```

### 换市场与冻结

在仓库外新建受控目录。程序模式示例如下，SEED1 与 SEED2 代表已登记的两个不同非负整数，正式批次按计划传入完整列表。逐轮模式将 program 改为 interactive。每份交卷使用独立工作区，同题各配置共享市场。禁止在公开日志留下保密参数。

```sh
python -B -m evaluation.export 20 --mode program \
  --seeds "$SEED1" "$SEED2" --output "$PACKAGES/program/20-phone-buyback"
```

</details>

<details>
<summary>冻结评测计划、核验结果与排名</summary>

将 `PACKAGES` 设为包含 `program/` 或 `interactive/` 的目录，`RUN` 设为新的计划目录。

生成全部 20 个题包后，按预先确定的评测配置冻结计划。示例中每个模型每题交卷一次，系统故障最多补测一次。正式评测须排除默认市场，并核对市场及初始状态。

本地测试可将 `PACKAGES` 设为 `tasks`，在 `freeze` 命令中加入 `--engineering`。两种模式都使用模型交卷，测试成绩仅写入 `engineering_results`，不进入正式榜单。

```sh
python -B -m evaluation.rank freeze --packages "$PACKAGES" --mode program \
  --models model-a model-b --attempts 1 --max-retries 1 --out "$RUN"
```

### 结果归档与审核

程序模式保留 verifier/batch/result.json，逐轮保留 aggregate.json。记录模型配置、真实部署包摘要、提交源码摘要、模型轨迹和日志。按原计划在 review.json 填入每个 batch 的 manifest_sha256 和 sources 中的原始文件 path。不要根据成功记录反推计划。

```sh
python -B -m evaluation.rank capture --review "$RUN/review.json" --out "$RUN/captured.json"
```

核对来源、版本和模型归属。对异常逐市场填写 decisions 的 status、reason 和 evidence。确认模型失败用 model_failure，系统故障用 system_failure，待核查用 pending。系统补测保留同一份程序及原始记录，按顺序追加来源。审核人填写 reviewer 和 protocol_ok，另存 reviewed.json。完整流程的合成样例见 [排名测试](tests/test_simmarketbench_rank.py)。

```sh
python -B -m evaluation.rank rank --plan "$RUN/plan.json" \
  --review "$RUN/reviewed.json" --out "$RUN/report.json"
```

### 评分协议 v0.5

有效市场以 operating_gain_fen 为 P，使用[逐题资金表](docs/SimMarketBench_测评协议与评分体系.md#附录初始可用资金表)的开盘元数乘 100 得到同单位 C。逐局计 100 × P / (|P| + C)。Harbor reward.txt 是经营金额，不能直接作为跨题得分。确定的模型失败对受影响的每局计 −100，保留其他有效局。系统失败、待归因或缺失阻止总分，处罚和占位金额都不进入经营统计。

程序模式先平均同一交卷的各市场，再平均各独立交卷。逐轮模式先平均同市场的独立会话，再平均市场。20 题等权，分模式排名。所有计划运行均已裁定且通过协议审核方可入榜。按未舍入总分排序，同分并列。

</details>
