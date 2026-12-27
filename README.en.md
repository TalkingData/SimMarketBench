# SimMarketBench

[中文](README.md) · [Technical report and English abstract](docs/SimMarketBench_技术报告.md#abstract) · [Leaderboard](experiments/program/README.md#最终榜单) · [Scoring protocol](docs/SimMarketBench_测评协议与评分体系.md) · [MIT license](LICENSE)

How well can a model manage a marketing budget when customers respond, competitors react and the payoff may take weeks to observe? TalkingData's SimMarketBench puts these decisions into 20 simulated tasks across eight types of businesses, inspired by marketing practices in China.

In **program mode**, a model writes a Python policy once. The program then reacts to the market without further model calls. In **interactive mode**, the model makes decisions each round. The published leaderboard covers program mode only.

## Reproduce the results

Use Python 3.12 from the repository root. Recomputing the published results from the ledgers requires no model API or Docker.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r experiments/program/requirements.txt
python experiments/program/analysis/annotate.py
python experiments/program/analysis/render.py
python experiments/program/analysis/verify.py
```

Open `experiments/program/analysis/report.html` locally. See the [per-market results](experiments/program/final/markets.csv), [model settings](experiments/program/analysis/tables/models.csv), [submitted programs](experiments/program/strategies/) and [calibration summaries](docs/calibration.csv). Calibration summaries alone cannot reproduce individual calibration runs.

## Interpret the scores

For each model, one selected program per task ran in 30 shared markets. Eleven tasks measure net operating profit. Nine measure incremental net contribution over a baseline. Each task contributes equally to the final score. All 11 models had negative overall scores. A negative incremental contribution means the intervention underperformed the baseline, even if the business itself was profitable.

The reported intervals resample markets with tasks and programs held fixed. They do not capture variation across newly generated programs. The simulated outcomes do not establish how a policy would perform in a real business.

For new model evaluations, follow the [setup instructions](README.md#评测接入) and review the [task registry](registry.json).
