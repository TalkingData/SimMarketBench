# 听众运营工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每周读取开盘报表，提交本周召回安排。传递方式见本模式交付说明。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 工作台当前报表及最近已完成时段的回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 使用本段各字段的缺省值。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 第 2 至 8 周开盘附上周回单，第八周提交后跟踪至第十二周。 |
| 无效 | — | 未通过字段或合同校验，该场交付无效。 |

**Response example** 开场报表摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 动作 | 未知键、类型错误、越界、重复及合同外优惠使本局无效。编号与立减使用 JSON 整数字面量。 |
| 授权 | 已知编号当周无资格则跳过，仅按实发送达和收费。 |

## Schemas

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| batches | array | 批次数组，可省略。每个元素必须含 ids 数组，逐一列出匿名听众编号（1 至 10000）。同周跨批及批内均不得重复。空批次合法。 |
| batches[].message | string | 各批可选 continue（默认）或 release，分别为续听或更新主题。 |
| batches[].trial、batches[].discount_yuan | boolean、integer | 各批可选，默认 false 和 0。立减为 0 至 28 整数元。 |

### Observation

行表使用整数数组。以下为固定列序，标志列中 1 表示是、0 表示否。两部作品编号为 0、1。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| round、rounds | integer | 当周序号、经营总周数。 |
| updates、rival_releases、latest | array | 两部作品本周是否更新、同类竞品是否上新、本周开盘最新集号。 |
| listeners | array | 每周完整名单，列为 听众ID、作品、最近收听周、已听到的集号、会员有效至周（含）、消息授权、本周可联系。有效至周为 −99 表示交接期内无生效订单。 |
| past_calendar | array | 首周附交接期逐周日历，列为 周、两部作品各自最新集号、两类竞品上新标志。以后为空数组。 |
| history | array | 首周附交接期逐人事件行，列为 ID、周、当周听到的集号（0 无有效收听）、消息（0 无、1 常规、2 附优惠）、订单原始实付元（0 无订单）、全额退款标志、撤权标志。以后为空数组。 |
| events | array | 上周逐人流水，列为 ID、实发标志、更新主题标志、实发试听标志、承诺立减元、有效收听标志、期末听到的集号、订单原始实付元、全额退款标志、撤权标志。首周为空数组。仅有消息或收听的人产生记录。 |
| receipt | object | 首周为空对象，此后为上周汇总回单。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| sent | integer | 实发人数 |
| returns | integer | 原中断至少两周、本周恢复有效收听的人数 |
| contact_returns | integer | 实发者中回流人数 |
| disabled | integer | 撤权人数 |
| full_price | integer | 原价留单数 |
| discounted | integer | 优惠留单数 |
| refunds | integer | 全额退款数 |
| income_fen | integer | 留单净回款，分 |
| royalty_fen | integer | 内容分成，分 |
| trial_fen | integer | 试听费，分 |
| send_fen | integer | 消息费，分 |
