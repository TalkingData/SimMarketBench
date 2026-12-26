# 02 家电清洗 · 逐轮模式

为四个片区安排清洗推广和用工。推广、用工与上门履约共用现金，需要在承接能力内提高专项净贡献。

## 经营安排

| 项目 | 说明 |
| --- | --- |
| 决策周期 | 26 周，每周一和周四各一次，分别覆盖 3 天和 4 天，共 52 次 |
| 后续结算 | 再用 35 天结清 |

## 交付要求

每个市场使用独立会话。每轮读取 `/usr/local/share/marketing-task/live/observation.json`，把动作写入 `/workspace/action.json`，按提示连续确认两次。

每轮限时 60 分钟，校验失败可在剩余时间内修正并重新确认。已通过的动作不能撤回。整局不另设时限。

## 任务文档

[完整题面](tasks/market-001/environment/instruction.md) · [交付说明](tasks/market-001/environment/delivery.md) · [经营委托](tasks/market-001/environment/public/query.md) · [经营环境](tasks/market-001/environment/public/environment.md)

[数据接口](tasks/market-001/environment/public/interface.md) · [结算规则](tasks/market-001/environment/public/scoring.md) · [OpenAPI](tasks/market-001/environment/public/openapi.json) · [同题程序模式](../../program/02-cleaning-lead-acquisition/README.md)

## 运行评测

按[评测接入](../../../README.md#评测接入)配置环境、模型凭据和 `MODEL`，在仓库根目录运行以下命令。默认市场用于本地测试。正式评测请在导出时[指定市场种子](../../../README.md#换市场与冻结)。

```sh
work=$(mktemp -d)
python3 -B -m evaluation.export 02 --mode interactive --output "$work/interactive"
python3 -B "$work/interactive/run.py" --model "$MODEL" --output "$work/jobs"
```

汇总结果见 `$work/jobs/aggregate.json`，每个市场的观察、动作和终账见对应试验目录的 `verifier/live-evidence/`。经营金额按[测评协议与评分体系](../../../docs/SimMarketBench_测评协议与评分体系.md)逐局换算为得分。
