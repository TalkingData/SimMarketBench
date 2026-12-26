# 租住清洁电器工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

操作名用于查阅文档。实际读取和提交方式见当前模式的交付说明。每期开盘后受理一份最终动作。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数，工作台提供当前决策点的报表。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | `Observation` | 当日可用的经营信息，以及已发布的回单。 |

### submitAction · 提交本期动作

**Request body** 必填。一个 JSON 对象，数据模型为 `Action`。

**Request example**

无新增安排的请求示例。当天无新增制作、发布或调研工单，既有承诺继续履行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 店铺日报在 `retail`，成熟订单在 `retail_maturity`。发布和搜索位申请回单在申请后第 2 日列入 `post_reports`，含落选搜索位的基础费。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "post_reports": [],
  "research_pending": false
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 制作费用与工位 A | 制作 `demo` 4,200 元，1 个班次，D+2 日交付。 |
| 制作费用与工位 B | 制作 `bench` 7,900 元，2 个班次，D+4 日交付。 |
| 制作费用与工位 C | 制作 `diary` 7,500 元，2 个班次，D+5 日交付。 |
| 发布费用与预留 | 发布 `notes`、`video`、`search` 基础费分别为 4,100、5,200、1,600 元。提交时按基础费加出价上限预留，实际付款见回单。 |
| 制作资格和班次 | 新素材 ID 为 1–24 个 ASCII 字母、数字、下划线，须有至少一个字母或数字，本次上市计划内唯一。结束前来不及交付的工单无效。新工单所需班次与开盘 `production_load` 合计不得超过 2 个班次。本次工单也占用次日对应班次。 |
| 出价及素材资格 | 出价为非负整数元，搜索需要正额出价，且该素材须在此前 1–10 天发布过图文或短视频。每条发布须指向已经交付的素材，一份素材同一天最多发布一次。已有素材跨日可以再用。 |
| 调研费用与期限 | 调研费 2,200 元，需在第 25 天或更早发起。合计最高可支付额为当日制作费、基础发布费、各条出价上限与调研费之和，不能超过开盘余额。 |
| 无效条件与工单受理 | 未声明的字段、错过期限或超预算是非法提交。竞争落选是一种正常生意结果。留空动作时，当天的自然经营和前序营销影响继续结算。 |
| 调研在途与制作交付 | 有调研尚未回单时不能再次申请。制作工单还需满足当日报表所列的班次余量和按证据形式约定的交付日。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `produce` | `object` | 否 | 一个制作工单。提交时须恰含 `id`（新素材 ID）、`scene`（主题）、`evidence`（证据形式）。 |
| `publish` | `object[]` | 否 | 各条使用不同的已交付素材。每项须恰含 `id`（已交付素材 ID）、`channel`（渠道）、`bid_yuan`（整数出价上限）。 |
| `research` | `string` | 否 | 委托调研主题，取与 `produce.scene` 相同的枚举。 |

主题取 `storage`、`quiet`、`pet`、`upkeep`。证据形式取 `demo`、`bench`、`diary`。发布渠道取 `notes`、`video`、`search`。

### Observation

金额为整数元，索引约以 100 为常态。开盘报表的顶层 `round` 和 `day` 都是从 1 开始的自然日。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `remaining_yuan`、`stock_units` | `integer` | 开盘未用预算和现货。第 15 天补货在当天成交前入库 |
| `market` | `object` | 按主题提供内容讨论指数 `conversation_index` 和购物搜索指数 `shopping_search_index` |
| `competitor` | `object` | 按主题提供当日替代品公开报价 `substitute_price_yuan` 和平台监测的同题材表达指数 `repeated_claims`。后者有估计误差 |
| `media` | `object` | 按渠道提供竞价参考 `reference_yuan` 与有误差的流量估计 `delivery_index` |
| `assets` | `object` | 按自定 ID 列出主题、证据方式、`ready_day`、实际分发次数 `uses` 和搜索位资格 `search_ready` |
| `production_load` | `integer` | 今天已经被昨天工单占用的班次数，单日总计最多 2 个 |
| `retail` | `object[]` | 最近最多四个已结束日的全店订单、各类订单和退款 |
| `retail_maturity` | `object` 或 `null` | 最新结清的自有销售批次。字段为下单日 `order_day`、结算日 `settlement_day`、总单数 `orders`、退款单数 `refunds` 和保留单数 `kept`。批次按下单日汇总，覆盖全店。开局尚无到期批次时为 null |
| `post_reports` | `object[]` | 发布或申请搜索位后第二天送达的回单。每条含素材 `id`、主题 `scene`、提交日 `post_day`、渠道 `channel`、竞价结果 `won`、实际付款 `paid_yuan`，以及 `views`、`comments`、`search_visits`、`attributed_orders`。搜索落选的回单列明基础费，四项交付指标均为 0 |
| `research`、`research_pending` | `null 或 object / boolean` | 最近一份已送达调研，可能为空；是否有未完调研 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `day` | `integer` | 当期开盘自然日，从 1 起算。 |
| `round` | `integer` | 当前经营期次，从 1 起算。 |
| `rounds` | `integer` | 经营总期次。 |

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的自然日，两端均含）、`published_period`（可读的自然日）和 `index`（抽样指数）。这里的自然日编号从 1 开始。

### Receipt

`Receipt` 是开盘报表的 `post_reports` 数组。每项对应一次图文、短视频发布或搜索位申请，提交后第 2 天可读。当天没有这类回单时为空数组。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `[].id`、`[].scene`、`[].channel` | `string` | 素材 ID、工单主题及提交渠道。 |
| `[].post_day` | `integer` | 提交发布或申请搜索位的自然日。 |
| `[].won`、`[].paid_yuan` | `boolean`、`integer` | 加热或搜索位是否中标，以及该条工单实际支付的总金额（元）。 |
| `[].views`、`[].comments`、`[].search_visits`、`[].attributed_orders` | `integer` | 播放、评论、搜索到访和平台归因订单。搜索位落选时这四项均为 0，实付仍包含 1,600 元基础费。 |
