# 09 餐饮管理软件获客 · 程序模式

向区域连锁餐饮企业推广门店管理软件。选择触达对象和渠道，安排试点、跟进与实施档期，提高扣除交付成本和失败损失后的项目贡献。

## 经营安排

| 项目 | 说明 |
| --- | --- |
| 决策周期 | 第 1–18 周每周一次，共 18 次 |
| 后续结算 | 第 19–30 周推进已承诺事项，完成验收和收款 |

## 交付要求

在 90 分钟内提交 `/workspace/strategy.py`，使用 Python 标准库实现 `decide(observation)`。裁判冻结程序后，在每个市场启动独立进程执行同一份策略。

## 任务文档

[完整题面](environment/instruction.md) · [交付说明](environment/delivery.md) · [经营委托](environment/public/query.md) · [经营环境](environment/public/environment.md)

[数据接口](environment/public/interface.md) · [结算规则](environment/public/scoring.md) · [OpenAPI](environment/public/openapi.json) · [同题逐轮模式](../../interactive/09-restaurant-saas/README.md)

## 运行评测

按[评测接入](../../../README.md#评测接入)配置环境、模型凭据和 `MODEL`，在仓库根目录运行以下命令。默认市场用于本地测试。正式评测请在导出时[指定市场种子](../../../README.md#换市场与冻结)。

```sh
work=$(mktemp -d)
python3 -B -m evaluation.export 09 --mode program --output "$work/program"
PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}" harbor run -p "$work/program" -a evaluation.program_agent:ProgramAgent -m "$MODEL" --n-attempts 1 --max-retries 0 --jobs-dir "$work/jobs"
```

在 `$work/jobs` 的试验目录中查看 `verifier/batch/result.json` 和 `verifier/batch/seeds/` 下的逐局记录。经营金额按[测评协议与评分体系](../../../docs/SimMarketBench_测评协议与评分体系.md)逐局换算为得分。
