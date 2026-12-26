# 新客运营工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每天读取开盘报表，提交当日新客运营安排。传递方式见本模式交付说明。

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
| 受理 | Receipt | 第 2 至 21 天开盘附昨日回单，最后一天接收新客后进入清算。 |
| 无效 | — | 未通过字段或合同校验，该场交付无效。 |

**Response example** 开场报表摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 类型 | 所有字段均可省略。未知字段不受理；数值须用十进制整数字面量，价格为正，金额与数量非负，最大 9007199254740991。 |
| 资金 | 迁移按各来源新客数和剩余工位分派，提醒按可联系名单执行，两项实际费用合计不得超过 cash_fen。 |

## Schemas

来源数组按校园、职场、创作排列。

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `routes` | array | 各入口的起始工作区：空白、课程、项目、资料库、写作；缺省均为空白。 |
| `imports` | array | 各入口请求的迁移名额，人数；缺省三个零。 |
| `reminders` | array | 各来源请求提醒人数；缺省三个零。 |
| `price_yuan` | integer | 本批首期报价，整数元，缺省 99。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | integer | 今日序号。 |
| `rounds` | integer | 新客运营天数。 |
| `registrations` | array | 今日各入口入组人数。 |
| `import_slots` | integer | 今日迁移服务总名额。 |
| `opted_in` | array | 今日各入口可提醒人数。 |
| `cash_fen` | integer | 开盘可用资金，分。 |
| `rival_offer` | string | 最近公布的替代产品试用活动或常规方案。 |
| `rival_through_day` | array | 三个来源最近公布的试用截止日（含当日）；0 表示尚无公告。 |
| `receipt` | object | 首日为空对象，此后为昨日回单。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `searches` | array | 各入口昨天关于课程、项目、资料库、写作的功能检索次数。 |
| `saves` | array | 昨天新注册并保存笔记的人数。 |
| `reuses` | array | 此前批次在注册后第 3 天重新编辑或引用原笔记的人数。 |
| `subscriptions` | integer | 昨日订阅总数。 |
| `refunds` | integer | 昨日退款总数。 |
| `imports` | array | 昨日实际分派的迁移名额。 |
| `reminders` | array | 昨日实际发送的提醒。 |
| `cohorts` | array | 当日有新进展的批次，按注册日和来源识别。字段为该批累计值，未到业务日为 null。第 33 天终账 cohorts 列出全部批次。 |

### CohortReceipt

| JSON 字段 | 类型 | 含义 |
| --- | --- | --- |
| `registered_day` | integer | 注册日，1 至 21。 |
| `source` | string | 注册来源。 |
| `registrations` | integer | 注册人数。 |
| `route` | string | 该批起始工作区。 |
| `price_yuan` | integer | 发出并保留的首期报价，元。 |
| `imports` | integer | 当日实际分派工位数。 |
| `saves` | integer | 当日首次保存人数。 |
| `reminders` | integer 或 null | 第 3 天实际发送的提醒数。 |
| `reuses` | integer 或 null | 第 3 天重新编辑或引用人数。 |
| `subscriptions` | integer 或 null | 第 7 天订阅笔数。 |
| `refunds` | integer 或 null | 第 9 天退款笔数。 |
| `retained` | integer 或 null | 第 9 天退款后留单笔数。 |
| `payout_fen` | integer 或 null | 第 11 天实际到账金额，分，已扣渠道费。 |
| `reminded_reuses` | integer 或 null | 第 3 天收到提醒且在当日复用的用户数，计入本批 reuses。 |
