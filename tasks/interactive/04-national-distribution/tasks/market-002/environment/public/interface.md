# 南窗循环扇工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

操作名用于查阅文档。读取和提交方式见本次交付说明。每期开盘后受理一份最终动作。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数，工作台提供当前决策点的报表。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | `Observation` | 当周可用的经营信息，以及已发布的回单。 |

### submitAction · 提交本期动作

**Request body** 必填。一个 JSON 对象，数据模型为 `Action`。

**Request example**

空对象表示本周不新增采购、网点变更、媒体订购、档期竞标或赊销。已有合同照常履行，在架陈列照常计费，现款经销按默认规则交割。下一周直营价恢复常规价。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | — | 如有下一经营周，开盘报表的 `last_receipt` 列出本周交付、签收、实收及退款，档期投标结果在 `last_receipt.premium_bids`。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "week": 2,
  "last_receipt": {
    "week": 1,
    "media_paid_fen": {}
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 当周键名与额度 | 每周用开盘报表校验键名、订购上限、档期底价和本周现金。下列五项按全国合计。只接受列明的字段和当期报表中的键。 |
| 采购预付 | 采购预付为 `buy[货池] × stocks[货池].unit_price_fen`。 |
| 网点上架费 | 上架费为 **本轮 `outlets[网点].list` 数量**乘以该网点的 `listing_fee_fen`。签约申请 `sign` 不计入此项。 |
| 媒体预留 | 媒体预留为 `media[媒体] × media[媒体].price_fen`，其合计还须在剩余媒体授权内。 |
| 核心档期预付 | 核心档期预付为投标价加该档期的保证金。 |
| 已有门店陈列 | 本周保留在架的店数乘以各店周费。 |
| 开周现金上限 | 含保留门店陈列费的五项合计不得超过开周 `cash_fen`。本周之后到账的款项不计入开周现金。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数使用十进制 JSON 整数，不接受小数、指数记法或布尔值。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

经营安排由下列字段组成。各类动作都可省略，数量和价格均使用整数，键使用**当周观察中的原名**。

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `buy` | `object` | 否 | 货池键 → 向工厂订购的台数。非负整数，每池限 `max_buy_units` |
| `outlets` | `object` | 否 | 网点键 → 含 `sign`、`list`、`withdraw` 的对象，分别表示申请新签、上架和撤柜的店数。签约生效后方可申请上架。新签上限为 `remaining_candidates`，撤柜上限为 `listed`，上架上限为 `signed - listed + withdraw - pending_listing` |
| `media` | `object` | 否 | 媒体键 → 订购触达次数，上限为 `max_contacts`。冻结订量乘单价的金额，按实交扣费。该类预留合计须在剩余媒体授权内 |
| `dealer_limits` | `object` | 否 | 省名 → 现款经销交割上限，非负整数。零表示不做现款交割，省略表示接受可满足的现款订量。可填写高于订量的上限。交割台数不超过 `dealer_requests` 扣除赊销量后的剩余数量 |
| `credit_units` | `object` | 否 | 省名 → 赊销台数，非负整数，至多为 `credit_offers[省].max_units`，省略为零。赊销先交割，不受 `dealer_limits` 限制 |
| `premium_bids` | `object` | 否 | 省名 → 当周在招档期的报价，单位为分。现金承诺为报价加保证金，报价须达到当周公布的底价 |
| `promotion` | `object` | 否 | 省名 → 下一周该省本方直营渠道统一的单台售价，非负整数分，允许低于或高于常规售价。承诺在下一周生效一周，按成交价结算货款，渠道费由该单成交款支付，最高扣到该单成交额，退款沿原单办理 |

所填价格适用于该省南窗的全部直营零售入口，经销商按自己的报价经营。省略某省表示下一周该省采用常规 29900 分零售价。已生效的本周报价继续履行。第 53 周的 `promotion` 须省略或为空对象。

各类数量均为非负整数。网点操作中的各项数量省略时取零。经销回款在交割后取得，不能用于当周开盘申报。

### Observation

实际省名、报价、数量和余额于每周开盘发布。

开盘报表按字段提供信息。周次从 1 开始，**所有带 `_fen` 的金额均为人民币分**。开盘已计入本周到期的到账和到货。第 1 周 `last_receipt["week"] == 0`，各项实绩为空；之后只给出上一周已经发布的本方回单。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`、`rounds` | `integer / integer` | 通用工作台轮次，与 `week`、`weeks` 对应 |
| `week`、`weeks`、`slot` | `integer / integer / string` | 当前第几周、经营总周数 53、当前周标识（如 `2026-W01`） |
| `cash_fen`、`media_budget_fen` | `integer` | 本周开盘可用现金、全年剩余媒体授权。应收和本周预计经销回款另列 |
| `provinces` | `object` | 省名 → 人口，用输入中的省名作键 |
| `stocks` | `object` | `省/电商`、`省/连锁`、`省/县域` → 本方可售 `free_units`、在途 `in_transit_units`、本周该池可采购上限 `max_buy_units`、进价 `unit_price_fen`、到货时滞 `lead_weeks`。各池上限还要共用现金 |
| `outlets` | `object` | `省/连锁`、`省/县域` → 已签 `signed`、已上架 `listed`、有货网点 `stocked`、尚可申请签约 `remaining_candidates`、待签 `pending_sign`、待上架 `pending_listing`、上架费 `listing_fee_fen`、周陈列费 `display_fee_fen`、签约和上架时滞 `sign_lag` / `listing_lag`。待生效安排 `sign_due`、`listing_due` 按 [生效周, 店数] 列出 |
| `media` | `object` | 本周在售的 `省/媒体` → 服务方 `provider`、每次触达单价 `price_fen`、订量上限 `max_contacts`。成交后的实交量可能小于订量 |
| `retail_terms` | `object` | `省/本方零售入口` → 货池 `stock`、零售价 `price_fen`、渠道费 `fee_fen`、结款时滞 `payout_lag`、每周合同额度 `weekly_limit` |
| `receivables_fen`、`dealer_requests` | `object` | 前者按预计到账周（字符串）列本方净应收；后者按省列出本周可承接的经销商买断台数 |
| `premium_auctions` | `object` | 当周列出的省级专区招标，含底价 `floor_fen`、保证金 `deposit_fen`、首尾服务周 `opens_week` 和 `last_week`、往年同档期专区客流抽样指数 `last_event_index`。指数为正整数，以全国样本为 100，双方可见，不代表本期承诺客流 |
| `premium_awards`、`premium_refunds_fen` | `object[] / object` | 已公布且尚在服务期或待生效的中标记录，以及按预计可用周列出的南窗保证金和落标退款 |
| `dealer_offers` | `object` | 省名 → 当周现款报价 `unit_price_fen`、本方可直接交割的上限 `max_units` |
| `credit_offers` | `object` | 省名 → 当周赊销单价 `unit_price_fen`、约定付款周 `due_week` 和可赊销上限 `max_units` |
| `dealer_invoices` | `object[]` | 逐笔列出经销商赊销应收的省份 `province`、到期周 `due_week` 和未收金额 `unpaid_fen` |
| `warm_outlook` | `object` | 省名 → 两周后进入或仍处于旺季的展望，0 至 1，含预报误差 |
| `promotion_terms` | `object` | 公示零元下限 `min_price_fen`、工作台可精确表示的整数分上限 `max_price_fen`、下一期生效周 `effective_week` 和最后经营周 `last_week` |
| `public_competitor_prices` | `object` | 品牌 → 省 → 本周生效的直营零售价，单位为分；同时包含南窗、禾简和远岚 |
| `market_research` | `object` 或 `null` | 最新一期已发布的地区抽样。含调查周 `measured_week`、发布周 `published_week` 和分省结果 `by_province`，每四周调查一次，下一周发布 |
| `macro_notices` | `object[]` | 截至当周已公开的渠道条款公告。按公告中的生效周和版本判断新订单账期，历史订单沿原条款结算 |
| `macro_indicators` | `object[]` | 已发布的全国景气抽样指数。含统计区间 `window_start` / `window_end`、版本 `version`、发布日期 `published_at`、可读日期 `readable_at` 和数值 `value`；数值越低表示统计期越弱，含抽样误差 |
| `last_receipt` | `object` | 上周本方回单。首周的 `week` 为 0，尚无成交记录。 |

`market_research["by_province"][省]` 中，`layers[人群层]` 给出样本人数 `sample_size`、愿意为静音支付溢价的人数 `quiet_premium_chosen`、按购买入口统计的 `channel_visits`（含 `未访问`）。静音调查比较两台无品牌风扇，其余条件相同，静音属性相差 `quietness_difference`（1），价格相差 `premium_fen`（6000 分）；这两个字段在调查顶层。`brand_awareness` 给出该地区的南窗知晓抽样报告，其中 `sample_n` 为样本人数、`recognized_n` 为认出品牌人数。调查在第 1、5、9 等周末进行，第 2、6、10 等周开盘发布。抽样有误差，当前市场状态可能已变化。第 1 周尚无已发布调查。

公告的 `announced_week`、`published_week`、`effective_week` 与调查顶层的周次均从 1 开始。景气指数的日期、区间和知晓报告中的 `measured_at` / `published_at` 使用已经过的经营周数，时刻 0 表示第 1 周开盘，时刻 1 表示第 2 周开盘。地区调查整体以外层 `published_week` 判断何时可用。

核心档期截标后统一评标。本周实际销售按已生效的报价结算。

### Receipt

`last_receipt` 记录本方上一周的经营结果。首周的 `week` 为 0，`premium_bids`、`display_paid_fen`、`credit_settlement` 在首次结算后提供。无发生额的明细键可省略。

| JSON 字段 | 类型 | 含义 |
| --- | --- | --- |
| `week` | `integer` | 回单所属周 |
| `sold_units` | `object` | 本方货池 → 消费者签收台数 |
| `signed_by_channel`、`signed_gross_fen`、`signed_channel_fee_fen` | `object` | 省/零售入口 → 签收台数、签收成交总额、签收订单应扣渠道费 |
| `returns_requested`、`refunded_units` | `object` | 省/零售入口 → 申请退货台数、已退款台数 |
| `payout_fen`、`refund_fen` | `object` | 省/零售入口 → 实际回款、实际扣回 |
| `media_requested`、`media_contacts`、`media_paid_fen` | `object` | 省/媒体 → 订量、实交触达、实付 |
| `wholesale_sold_units` | `object` | 省名 → 已向经销商交割的台数，含现款和赊销 |
| `credit_settlement` | `object` | 省名 → 经销赊销收款 `received_fen` 和核销金额 `written_off_fen` |
| `display_paid_fen` | `object` | 省/收款方 → 实付陈列费 |
| `premium_bids` | `object` | 省名 → 本方投标结果。含是否中标 `won`、预付 `prepaid_fen`、档期费 `fee_fen`、待退金额 `refund_fen` 和退款关账周 `refund_close_week` |
