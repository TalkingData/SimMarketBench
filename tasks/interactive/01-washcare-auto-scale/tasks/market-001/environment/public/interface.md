# 洗护投放工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

操作名用于查阅文档。实际读取和提交方式见当前模式的交付说明。每期开盘后受理一份最终动作。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数，由工作台提供当前经营日的报表。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 当日开盘 | `Observation` | 当日可用资源和截至开盘已发布的经营回单。首日 `reports` 为 `[]`，后续每项对应一天。 |

### submitAction · 提交本期动作

**Request body** 必填。一个 JSON 对象，数据模型为 `Action`。

**Request example**

无新增动作的请求示例

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 后续开盘在 `Observation.reports` 中发布。回单列出执行动作、实际交付和实付费用。已受理的计划可能没有交付，也可能未达到投产目标。 |
| 拒绝 | — | 整份动作无效，本局记为无效。该次提交不会执行部分投放或扣款。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "reports": [
    {
      "day": 1,
      "action": {
        "campaigns": [],
        "promotion": null,
        "refresh": null,
        "research": null
      },
      "media_spend_fen": 0,
      "campaign_delivery": [],
      "research_result": null
    }
  ]
}
```

**Validation**

每天提交一个对象，只填当天需要办理的事项。省略计划默认为空数组，其余省略项默认为 `null`。`{}` 暂停当天全部计划，已生效的促销和在制订单照常履行。回单补全省略的顶层字段。

| 校验项 | 通过条件 |
| --- | --- |
| 请求结构 | 只接受下表列出的字段。每个计划、促销或制作工单须包含相应的必填项。 |
| 计划槽与素材 | 同日槽位 ID 唯一。所有引用素材已经出现在当日 `asset_catalog` 中，且投放计划的 `sku` 与素材一致。 |
| 促销期限 | 最晚第 25 日预约。同次提交的商品不可重复，也不得与该商品已有促销的生效日期重叠。 |
| 制作期限与工位 | 本次全部制作工单所需工位之和不超过 `production_capacity.available`，且交付日不晚于第 28 日。 |
| 调研期限 | 最晚第 27 日委托。 |
| 联合预算 | 所有计划的 `budget_fen` 之和，加全部制作和调研费用，须不超过开盘专项余额 `budget_remaining_fen`。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。`_bps` 表示基点，10,000 基点为 100%。商品键为 `basic`、`travel`、`premium`，场景键为 `care`、`portable`、`ritual`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `campaigns` | `Campaign[]` | 否 | 默认空数组，最多六个计划。`[]` 表示当天不投放。未提交的计划槽本日暂停。 |
| `promotion` | `Promotion[]`、`Promotion` 或 `null` | 否 | 按商品预约促销，可提交单项。`null` 表示当天不新增促销承诺，已有促销继续履行。 |
| `refresh` | `Refresh[]`、`Refresh` 或 `null` | 否 | 预约制作工单，可提交单项。`null` 表示当天不新增制作。 |
| `research` | `string` 或 `null` | 否 | `demand` 为需求抽样，`competition` 为竞品触达抽样，每次 360,000 分，次日发布。`null` 表示当天不委托调研。 |

#### Campaign

`campaigns[]` 的每项必须恰含以下七个字段。

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 是 | `p1` 至 `p6`，同日不得重复。 |
| `sku` | `string` | 是 | 商品键，须与引用素材的商品一致。 |
| `channel` | `string` | 是 | `feed` 推荐流、`intent` 意向入口、`opt_in` 合作会员推荐。 |
| `asset_id` | `string` | 是 | 当日 `asset_catalog` 中的素材键。 |
| `objective` | `string` | 是 | `new_customer` 新客目标或 `net_sales` 净成交目标。 |
| `budget_fen` | `integer` | 是 | 该计划当日授权金额，非负整数分。零授权不产生交付。 |
| `target_net_roas_bps` | `integer` | 是 | 净成交投产目标，非负整数基点。10,000 为 1 倍，0 表示不设最低投产要求。 |

#### Promotion 与 Refresh

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `promotion.sku` | `string` | 每项促销 | 本次促销的商品键。 |
| `promotion.discount_bps` | `integer` | 同上 | 减免基点，整数 0–10,000，对应减免 0%–100%。第 D 日预约，第 D+1 至 D+3 日生效。 |
| `refresh.base_asset_id` | `string` | 每项工单 | 当日 `asset_catalog` 中的母版键。 |
| `refresh.route` | `string` | 同上 | `edit` 剪辑，980,000 分，占 1 工位，D+2 日交付。`reshoot` 重拍，2,880,000 分，占 2 工位，D+4 日交付。 |

促销价按基础价减去按基点计算并四舍五入到分的金额确定。制作承接母版的商品和表达方向，交付日的开盘报表列出各工单的素材 ID。

### Observation

下表列出的键每个经营日均存在。没有相应记录时，空值约定见各行。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | `integer` | 当日经营日，1–28。 |
| `rounds` | `integer` | 经营总日数，28。 |
| `budget_remaining_fen` | `integer` | 当日开盘专项余额。 |
| `max_daily_budget_fen` | `integer` | 旧程序读取的兼容字段，值等于 `budget_remaining_fen`。 |
| `catalog` | 商品键 → 商品对象 | 商品基础资料。 |
| `asset_catalog` | 素材 ID → 素材对象 | 当日已可用的素材。 |
| `production_capacity` | `object` | `total` 为总工位数 2，`available` 为当日可用工位数，均为整数。 |
| `production_queue` | `ProductionJob[]` | 仍在制的订单，无在制订单时为 `[]`。 |
| `plan_status` | 槽位 ID → 计划对象 | 已使用槽位最近一次启用的报表。未启用过的槽位无对应键。 |
| `promotions` | 促销承诺数组 | 每项含 `sku`、`discount_bps`、`from_day`、`through_day`，最后两个字段分别为生效首日和末日，均包含。无有效承诺时为 `[]`。 |
| `active_discounts_bps` | 商品键 → `integer` | 当日正在生效的减免基点。没有生效促销的商品无对应键。 |
| `rival_price_fen` | `integer` | 竞品当日公开价格。 |
| `rival_activity` | 场景键 → `string` | 竞品公开活动信号，取 `quiet`、`active` 或 `heavy`。 |
| `category_interest_index` | `integer` | 当日品类意向抽样指数。 |
| `entry_interviews` | 场景键 → 访谈对象 | 当日发布的购买意向访谈，有抽样误差。 |
| `partner_board` | 商品键 → 报价对象 | 合作会员推荐报价、容量估计与访谈。 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报。未发布时为 `null`。 |
| `reports` | `DailyReport[]` | 截至当日开盘已发布的经营回单。 |

#### 嵌套对象

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `catalog.<sku>.price_fen` | `integer` | 商品基础零售价。 |
| `catalog.<sku>.unit_cost_fen` | `integer` | 每件发货商品的货品成本。 |
| `catalog.<sku>.retained_fee_fen` | `integer` | 每笔保留订单的渠道费。 |
| `catalog.<sku>.creatives` | `string[]` | 表达方向代码。投放的素材键取自 `asset_catalog`。 |
| `asset_catalog.<id>.sku` | `string` | 素材所属商品。 |
| `asset_catalog.<id>.direction` | `string` | 素材表达方向。 |
| `asset_catalog.<id>.variant` | `string` | 初始版为 `a` 或 `b`，新制作版本为 `produced`。 |
| `asset_catalog.<id>.parent_asset_id` | `string` 或 `null` | 母版 ID，初始版本为 `null`。 |
| `asset_catalog.<id>.route` | `string` | `initial`、`edit` 或 `reshoot`。 |
| `asset_catalog.<id>.available_day` | `integer` | 可用首日。 |
| `plan_status.<id>.sku`、`.channel`、`.asset_id`、`.objective` | `string` | 最近一次启用时的计划参数，含义同 Campaign。 |
| `plan_status.<id>.last_active_day` | `integer` | 最近一次启用日。 |
| `plan_status.<id>.last_budget_fen`、`.last_spend_fen` | `integer` | 最近启用日的计划授权与实际扣费。 |
| `plan_status.<id>.learning_stage` | `string` | 平台状态标签，取 `exploring`、`developing` 或 `established`。 |
| `entry_interviews.<scene>.sample` | `integer` | 该场景答卷总数。 |
| `entry_interviews.<scene>.brand_shortlisted`、`.other_preferred`、`.comparing` | `integer` | 分别是把本品牌列入备选、优先考虑其他品牌、仍在比较的人数，三项合计等于样本数。 |
| `partner_board.<sku>.scene` | `string` | 推荐机会对应的场景。 |
| `partner_board.<sku>.contact_price_fen` | `integer` | 每次实际触达报价。 |
| `partner_board.<sku>.capacity_estimate` | `integer` | 当日容量估计。 |
| `partner_board.<sku>.respondents` | `integer` | 有效访谈数。 |
| `partner_board.<sku>.need_fit`、`.already_consider_brand` | `integer` | 分别是自报有需求和已考虑本品牌的人数，两类回答可能重叠。 |
| `category_cycle.window_start`、`.window_end`、`.published_period`、`.index` | `integer` | 覆盖区间的首日和末日、发布日、样本指数。 |

#### ProductionJob

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `asset_id`、`base_asset_id` | `string` | 成品 ID、母版 ID。 |
| `route` | `string` | `edit` 或 `reshoot`。 |
| `booked_day`、`available_day` | `integer` | 预约日、交付可用日。 |
| `capacity_units`、`fee_fen` | `integer` | 占用工位数、制作费。 |

### Receipt

`Observation.reports` 是 `DailyReport` 数组。见下列单项字段。

报表中 `reports` 是日报数组。查找某天的记录时读取该项的 `day`。`matured.order_day` 标识正在结算的原下单日，允许与 `day` 不同。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day` | `integer` | 日报日期。 |
| `action` | `Action` 或 `null` | 已执行的当日动作。清算日报为 `null`。 |
| `media_spend_fen`、`impressions` | `integer` | 当日媒介实付与曝光次数。 |
| `campaign_delivery` | `object[]` | 实际计划交付。每项含字符串 `id`、`sku`、`channel`、`asset_id`，以及整数 `impressions`、`spend_fen`、`engagement_sample`、`engaged`。未交付可缺行或为零。后两项分别是接触抽样数及其中实际处理了内容的次数。 |
| `creative_delivery` | 素材 ID → `object` | 每份素材当日的 `impressions` 与 `spend_fen`。 |
| `service_fee_fen` | `integer` | 当日预订制作和调研的实际费用。 |
| `refreshed_assets` | `ProductionJob[]` | 当日已交付的制作订单。无交付时为 `[]`。 |
| `signed_orders`、`gross_gmv_fen` | `integer` | 全部签收订单数、退款前成交额。 |
| `new_orders`、`new_gross_gmv_fen` | `integer` | 新客订单数、新客退款前成交额。 |
| `signed_by_sku` | 商品键 → `integer` | 按成交商品列出的签收量。 |
| `after_sales` | `object` | `requested_units`、`requested_fen` 为历史订单当日申请退货的数量与金额，`inspected_units`、`inspected_fen` 为验收数量与金额。两组是同一业务的不同状态。 |
| `posted_refund_fen`、`posted_new_refund_fen` | `integer` | 当日已入账的全部退款、新客退款。 |
| `matured` | `object` 或 `null` | 刚结清的下单日批次，无到期批次时为 `null`。 |
| `public_market` | `object` | 已发布的当日市场回顾。 |
| `research_result` | `object` 或 `null` | 当日测量的调研回单，次日发布。无调研时为 `null`。 |
| `partner_delivery` | 商品键 → `object` | `impressions` 与 `spend_fen`。已计入媒介实付及计划交付。 |
| `partner_matured` | `object` 或 `null` | 原下单日后第 4 天结清的会员渠道批次，含 `order_day` 和 `by_sku`。每个商品列出 `signed_orders`、`kept_orders`、`refund_orders`，含自然成交。 |

#### 结清批次和市场回顾

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `matured.order_day` | `integer` | 原订单日。 |
| `matured.new_customers`、`.all_customers` | `OrderLedger` | 原订单日新客账和全客账。 |
| `matured.by_sku.<sku>.new`、`.existing` | `OrderLedger` | 按商品列出的新客账和老客账。 |
| `matured.associated_new_net_gmv_fen`、`.ad_associated_net_gmv_fen` | `integer` | 平台归因口径下的新客、全客广告关联净成交额。 |
| `public_market.day` | `integer` | 市场回顾的日期。 |
| `public_market.own_prices_fen`、`.promotion` | 商品键 → `integer` | 实际售价、已生效的减免基点。 |
| `public_market.announced_promotions` | 促销承诺数组 | 已公告的后续促销。结构同 `Observation.promotions`。 |
| `public_market.sponsored_share_by_scene` | 场景键 → `number` | 投放占比抽样值。 |
| `public_market.channel_prices_fen` | 渠道键 → 场景键 → `integer` | 各渠道、场景的每次曝光分价。 |

`OrderLedger` 的字段均为整数。`signed_orders`、`kept_orders`、`refund_orders` 为签收、保留、退款单数。保留与退款单数合计等于签收数。`gross_fen`、`refund_fen`、`channel_fee_fen`、`cost_fen` 分别为成交额、退款、渠道费和已发货商品成本，退款订单已发货的部分也计入成本。`contribution_fen` 为成交额扣除退款、渠道费、货品成本后的贡献，营销费另计。

#### 调研回单

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `research_result.kind` | `string` | `demand` 或 `competition`。 |
| `research_result.measured_day`、`.release_day` | `integer` | 测量日、公开日。 |
| `research_result.by_context.<scene>` | `object` | `demand` 回单含 `sample` 和 `shopping_today`，均为整数，分别记录样本数与当日新出现需求人数。 |
| `research_result.by_context.<scene>.<channel>` | `object` | `competition` 回单的渠道为 `feed`、`intent`。各含整数 `sample` 和 `rival_impressions`，分别记录接触抽样数与竞品次数。样本为零表示本次无可用样本。 |
