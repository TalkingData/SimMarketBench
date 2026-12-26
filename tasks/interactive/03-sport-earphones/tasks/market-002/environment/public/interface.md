# 运动耳机工作台 API 参考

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

无新增安排的请求示例。当天按基础页面和标价自然经营。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 次日开盘的 `recent` 列出投放与店铺回单，已完成的试验报告在 `studies` 发布。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "recent": {
    "media_fen": 0,
    "study_fen": 0
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 非空动作 | `spend_fen`、`focus`、`landing`、`coupon_yuan` 必填。`channel_focus` 和 `max_touch_bid_fen` 可按需填写渠道键。 |
| 可支付额度 | 试验先扣款。媒体按 `review`、`video`、`search` 顺序成交扣款。实际支出受各渠道授权、触达供给、出价和可用余额约束。授权合计可以超过余额。 |
| 试验费用 | 获受理的试验收费 600 元。已有在途试验或余额不足时，试验申请不受理。报告在观察与退货窗口结束后随开盘数据发布。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `spend_fen` | `object` | 非空动作时 | 含 `review`、`video`、`search` 三项授权金额，均为非负整数分。 |
| `focus` | `string` | 非空动作时 | 默认重点客群。`run` 跑步、`commute` 通勤、`gym` 健身。 |
| `channel_focus` | `object` | 否 | 可为 `review`、`video`、`search` 单独指定重点客群。省略的渠道用 `focus`。被测渠道以申请日的有效定向入组。 |
| `landing` | `string` | 非空动作时 | `fit` 佩戴适配、`proof` 使用证据、`deal` 优惠。 |
| `coupon_yuan` | `integer` | 非空动作时 | 全店当天的单台优惠，0 至 699 元。 |
| `max_touch_bid_fen` | `object` | 否 | 每次触达的最高出价，非负整数分。0 关闭该渠道，省略的渠道按授权和余额参与采购。 |
| `study` | `string` | 否 | `none`、`review`、`video` 或 `search`，默认 `none`。 |

投放、出价、重点客群、详情页和优惠只在当天生效。

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `day` | `integer` | 当期开盘自然日，与 `round` 相同。 |
| `inbound` | `object[]` | 尚未并入库存的确定到货。每项含 `day` 和 `units`，当日到货在销售前入库。 |
| `market` | `object` | 当期公开市场信号。字段见下文。 |
| `recent` | `object` | 前一日回单，首日为 `{}`。 |
| `remaining_fen` | `integer` | 剩余营销经费。 |
| `round` | `integer` | 当前期次，从 1 起算。 |
| `rounds` | `integer` | 经营总期数，28。 |
| `stock_units` | `integer` | 截至上一自然日的本店可售台数。 |
| `studies` | `object[]` | 已发布的试验报告。每条含 `channel`、`focus`、`start_day`、`end_day`、`published_day`、`treatment_n`、`control_n`、`treatment_kept`、`control_kept`。 |
| `study_busy` | `boolean` | 是否有尚未发布报告的渠道试验。 |

#### 开盘行情

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `segment_heat` | `object` | 三个客群的热度；100 为常态。 |
| `substitutes` | `object` | 三个客群的在售替代品摘要。median_price_yuan 为开盘发布的参考中位价（元，0 表示无可见替代库存），fit_index 衡量场景适配，availability_index 衡量供给可得度。后两项约 100 为常态。 |
| `media` | `object` | 三个付费渠道的采购行情。quote_fen_per_touch 为单次触达参考价（分），available_touches 为当日预估可购量，industry_pressure_index 为平台发布的行业竞买压力指数。 |
| `festival`、`announced_deal_days` | `boolean / integer[]` | 当天是否处于活动期、已公告的近期活动起始自然日。 |

开盘可购量按位置数计。采购回单给出实际触达和实付款，实际平均单价可能与开盘参考价不同。

`market.purchase_panel` 按渠道 `review/video/search`、客群 `run/commute/gym` 分组。每组提供以下访谈结果，同一天重复读取时样本不变。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `sample` | `integer` | 受访人数，每组 48 人。 |
| `receptive` | `integer` | 看过样例内容后愿意继续比较本品的人数，0 至 48 人。 |
| `price_comparers` | `integer` | 选购时会主动比价的人数，0 至 48 人。两项人数可以重叠。 |

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的自然日，两端均含）、`published_period`（可读的自然日）和 `index`（抽样指数）。这里的自然日编号从 1 开始。

### Receipt

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `recent` | `object` | 上个经营日的店铺和分渠道交付回单，首日为 `{}`。 |
| `studies` | `object[]` | 已发布的渠道试验报告，无报告时为 `[]`。 |

`recent.coupon_yuan` 为上一日的单台优惠。`recent.by_channel` 下的各渠道回单包含 `authorized_fen`（授权分）、`max_touch_bid_fen`（申报出价，省略时为 `null`）和 `focus`（有效重点客群，空动作时为 `null`）。`spend_fen` 为实付分，`touches` 为实际触达数，`attributed_orders` 为平台认领订单数。

recent 提供 orders（新下单量）、returns（确认退货量）、kept_new（确认保留的新客量）、revenue_fen（成熟留单收入，分）、media_fen 及 study_fen（实付分）。by_channel 分渠道记录同一期间的实付、有效触达次数和归因毛订单，还可读 first_touches（本渠道首次触达该顾客）、repeat_touches（本渠道此前已触达）和 detail_visits（当天交付的触达中，当天到访了商品详情页的次数）。详情页到访按各平台自己的交付回单统计，无法跨渠道相加得到独立到访人数。一位顾客可以分别成为两个渠道的首次触达。测评、短视频和搜索的认领窗口分别为 10、5 和 2 天，均含触达日。
