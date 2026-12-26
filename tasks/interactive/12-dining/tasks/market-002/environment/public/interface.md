# 三店团购工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每天读取开盘报表，提交当日发券安排。传递方式见本模式交付说明。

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
| 受理 | Receipt | 第 2 至 21 天开盘附昨日回单，最后一天发售后进入履约清算。 |
| 无效 | — | 未通过字段或合同校验，该场交付无效。 |

**Response example** 开场报表摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 类型 | 所有字段均可省略。未知字段不受理。数值须用十进制整数字面量，价格为正，金额与数量非负，最大 9007199254740991。 |
| 资金 | 推广金额按元换算成分后不得超过 cash_fen。 |

## Schemas

门店数组按写字楼、商场、社区街店排列。

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `store` | string | 写字楼、商场、社区街店。默认 office。 |
| `meal` | string | 工作简餐、双人餐、聚会餐。默认 lunch。 |
| `content` | string | 菜品介绍、到店过程、用餐场景。默认 menu。 |
| `price_yuan` | integer | 券价，整元，默认所选套餐常规价。 |
| `media_yuan` | integer | 当日推广，整元，默认 0，不超过开盘可用资金。 |
| `limit` | integer | 本批发售上限，张，默认按需求接单。 |
| `network` | boolean | 是否三店通兑。默认 false。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | integer | 当日序号。 |
| `rounds` | integer | 发售天数。 |
| `cash_fen` | integer | 可用于下单的资金，分。 |
| `outstanding` | array | 按主推门店列示未结券张数。 |
| `peer_prices_yuan` | array | 简餐、双人、聚会三类同行最近报价，元。 |
| `receipt` | object | 首日为空对象，此后为昨日回单。 |
| `peer_through_day` | array | 三类同行最近公布的促销截止日，顺序同报价。0 表示尚无活动。截止日当天有效。 |
| `district_index` | array | 当日三家门店所在商圈的团购浏览热度抽样指数，100 为常态。 |
| `seat_forecast` | array | 明日起连续四天的初步座位预报，已扣预订堂食，未扣项目用座和临时散客。按日期、门店、午晚市排列。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `free_seats` | array | 昨日各店扣除预订堂食后的初始座位数，合计午市与晚市。 |
| `visits` | array | 昨日三店实际核销单数。 |
| `refunds` | integer | 昨日退券张数。 |
| `repeat_orders` | integer | 昨日实际接待后续消费单数。 |
| `sold` | integer | 昨日新售券张数。 |
| `payout_fen` | integer | 昨日履约形成的应收净额，分。 |
| `kitchen_fen` | integer | 昨日出品成本，分。 |
| `cross_store_fen` | integer | 昨日跨店服务费，分。 |
| `seat_sessions` | array | 昨日各店扣除预订堂食后的初始座位数，按门店、午晚市排列。 |
| `batches` | array | 昨日有变动的批次，按发券日识别。以下均为截至昨日收盘的累计数。第 31 天终账列出全部批次。 |
| `walk_in_requests` | array | 昨日各店临时到店的散客需求人数，按门店、午晚市排列。 |
| `displaced` | array | 昨日因项目核销和自费回访占座而少接待的散客人数，按门店、午晚市排列。 |
| `displacement_fen` | integer | 昨日按每位少接待的散客 12 元支付的补偿合计，分，不分摊到批次。 |

**VoucherBatch 批次明细**

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `issue_day` | integer | 发券日。 |
| `store` | string | 主推店。 |
| `meal` | string | 套餐。 |
| `content` | string | 内容类型。 |
| `network` | boolean | 是否通兑。 |
| `price_yuan` | integer | 原券单价，元。 |
| `media_fen` | integer | 本批视频推广费用，分。 |
| `sold` | integer | 售出券张数。 |
| `requests` | integer | 实际到店请求单数，每桌计一次。 |
| `requested_sessions` | array | 各店各餐段首选到店请求单数，午、晚排列。 |
| `redeemed` | integer | 实际核销单数。 |
| `by_store` | array | 按实际接待店列示核销单数。 |
| `served_sessions` | array | 按实际接待店、午晚市列示核销单数。 |
| `full_refunds` | integer | 到店后可接受且适用的门店均无足够座位而退款的券数。 |
| `expired_refunds` | integer | 到期未用而退款的券数。 |
| `cross_store_fen` | integer | 异店履约费用，分。 |
| `repeat_orders` | integer | 本批核销客带来的实际回访消费单数。 |
| `invoiced_fen` | integer | 核销及回访形成的累计净应收，分，含已到账部分。 |
| `received_fen` | integer | 上述应收中已实际到账的金额，分。 |
| `kitchen_fen` | integer | 核销及回访实际出品成本，分。 |
