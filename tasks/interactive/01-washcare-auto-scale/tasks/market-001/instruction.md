**逐轮交付规则**　每轮限时 60 分钟。下文关于无效交付、不得补交或更改的规定适用于最终交付结果。校验未通过的尝试不生效，可在本轮剩余时间内纠错；已生效的动作不可更改。具体步骤见文末。

经营资料可在 `/usr/local/share/marketing-task/public/` 查阅。本次交付说明也可在 `/usr/local/share/marketing-task/delivery.md` 查阅。

## query.md

# 洗护新品获客经营委托

你接手一家国产洗护品牌的内容电商获客项目。基础洗护套装、便携装和修护系列已备货，分别适合日常洗护、出行携带和精细护理。本期投放从零开始。品牌已有老客，是否属于新客按项目开始前是否买过本品牌认定。

公司给你 28 天经营时间和 300 万元营销专项预算，各天投入由你安排。你负责最多六个投放计划，每天开盘确定商品、渠道、素材、投放目标、预算和净成交投产要求，也可以暂停计划。内容信息流、站内主动访问和合作会员推荐共用这笔预算。合作方每天按商品发出触达报价、容量预估和会员访谈。

运营团队已备好 18 支素材，制作团队有两个工位。你可以订剪辑或重拍，也可以买调研。制作与调研均从专项预算支付。各商品可自行设定减免幅度，预订从次日起连续三天的活动，承诺后生效。每天开盘可查计划状态、已预约促销的生效日期、品类行情、访谈和竞品公开报价。实际交付、扣款和订单结清以工作台回单为准。

公司考核的是**新客增量净贡献**。以零新增营销为参照，比较实际新增的新客商品贡献，再扣除全部已发生的营销费用。获客贡献按原订单实收、退款、渠道费和商品成本核算。第 28 天结束经营，第 32 天结清售后和账目。

| sku | 商品名称 | 本期用途 | 基础标价（分） | 每发出一件货品成本（分） | 每保留一笔订单渠道费（分） |
|---|---|---|---:|---:|---:|
| basic | 基础洗护套装 | 日常清洁与柔顺护理 | 5900 | 2180 | 295 |
| travel | 便携装 | 小规格携带与短期使用 | 2990 | 1190 | 150 |
| premium | 高客单修护系列 | 更专门的修护与护理体验 | 9900 | 4150 | 495 |

已交付素材的代号、对应商品和内容见素材库（`/usr/local/share/marketing-task/public/materials/素材库.csv`）。

剪辑、重拍和调研的费用与交付时间见经营规则（`/usr/local/share/marketing-task/public/environment.md`）。工作台字段见接口说明（`/usr/local/share/marketing-task/public/interface.md`），结算公式和有效提交条件见财务核算口径（`/usr/local/share/marketing-task/public/scoring.md`）。

## environment.md

# 市场规则与经营资源

## 经营权限与资源

经营28天，每天一次最终决定。首次开盘没有本项目的历史投放或回单；品牌原有顾客仍按活动开始前是否购买过本品牌划分。三个商品一直在售。商品供应与经营现金按本期规模配备，不安排本方采购、补货或融资决策。

全期营销专项总额为 300 万元，可在任一经营日授权使用全部剩余额度。当日各计划授权与本次预订的制作费、调研费合计须在开盘专项余额内。广告按实际交付扣款，未交付授权留到以后；服务预订即付费。销售回款不增加专项额度。优惠直接降低成交价。保留订单仍按合同付足渠道费，成交款不足的差额由品牌经营款承担。每件发货商品照计成本。

六个固定计划槽为`p1`至`p6`。每天可安排0—6个计划，不出现的槽当天暂停，不删除其历史。各槽可更换商品、渠道、素材、目标和投产要求；同一商品与渠道可有多个素材计划。`feed`是内容信息流，`intent`是站内主动访问承接。另有合作会员推荐渠道 `opt_in`。三个渠道共享专项预算。

同商品与渠道共享采购上限。实际交付和扣款以平台回单为准。

## 计划报表与素材

平台公布各计划当前学习阶段、投放交付和商品级结清数据。`new_customer`关注新客广告关联净成交，`net_sales`关注全部客户广告关联净成交。

计划的学习阶段在开盘报表中公布，分为 `exploring`、`developing` 和 `established`。

订单按实际成交商品和新老客记账。跨商品成交记在店铺回单。日报分别列出计划交付、接触抽样和店铺成交。

初始18支素材均已可用，见素材库。每款商品各有使用效果、生活场景、商品价值三种方向，每个方向有两种执行版本。文件名中的 `a/b` 为版本编号。同一素材可用于多个计划。制作新版本后，旧版本仍可使用。

## 活动、制作和信息合同

| 决策 | 合同与限制 |
| --- | --- |
| 商品促销 | 各商品可分别设定减免幅度，按基点填写（0–10,000），次日起连续三天且全部在经营期内。同SKU不得重叠，承诺后不可撤回。不同SKU可同时促销。 |
| 剪辑`edit` | 从已有素材衍生一个新版本；9800元，占1工位，预订日T+2开盘交付。 |
| 重拍`reshoot` | 沿已有素材方向重新制作一个版本；28800元，占2工位，T+4开盘交付。 |
| 制作产能 | 团队共2工位，多单合计占用当日可用工位；在制占用到交付日开盘释放。必须在第28天或此前交付。可用素材才能作为母版，未交付版本不可预订或投放。 |
| 需求抽样`demand` | 3600元，测量当日分场景购买需求；次日开盘可读。 |
| 竞争抽样`competition` | 3600元，测量当日分场景的信息流和站内意图渠道竞品广告接触份额；次日开盘可读。 |

素材版本交付时保留原片。开盘报表公布已交付版本。一天最多买一种抽样；第28天不接抽样订单。服务费与广告共同占用专项预算。

商品价值素材的价格位置随当前有效价更新，不因改价自动收费。促销公告公开。

## 开盘市场信息

开盘品类意向指数为抽样估计，以 100 为常态。

开盘公布竞品公开价和活动信号。竞争抽样另按信息合同办理。

开盘可查本方素材、制作产能、费用、促销承诺和计划历史。需求抽样报告当日有新购买需求的受访人数；竞争抽样报告接触次数中的竞品次数。两项报告都是抽样估计。

## 每日时序与结算

1. 开盘交付到期素材、释放工位。展示可用素材、在制排期、计划状态、剩余额度、既有促销、竞品价格与活动信号、当日品类指数，以及此前已发布的全部日报。
2. 本方提交完整动作，先整体校验，合法才推进；不可试跑后撤回。当天预订制作不影响当天素材可用性。
3. 平台按实际交付扣广告费。当日新承诺促销不改变当日成交价。
4. 登记本日交付、服务费、成交和历史订单售后，完成本日抽样。收盘报告及抽样在次日开盘可见。

成交后第2天分账；退货申请、验收、退款分别发生在成交后第2、3、4天。第1天订单在第5天结清，第6天开盘能看到成熟账。成熟结果按原订单日归集，`null`表示未成熟，不能当成零退款。第28天以后不再产生新成交，继续4天清算。

经营期间可查已发布的询单、投放回单、调研和订单。财务在期末按 财务核算口径（`/usr/local/share/marketing-task/public/scoring.md`） 汇总。

## 合作渠道的会员推荐

合作方运营一批已同意接收推荐、近期有品类需求的会员。基础洗护套装对应日常洗护，便携装对应出行携带，修护系列对应精细护理。经营者在普通计划里选择商品和 `opt_in` 即可参与当日分配。每次成功触达按当日公布的单价扣费，实付受分配量与授权共同限制。同商品的会员推荐共用采购限额。

开盘按商品提供当日触达单价、容量估计和需求访谈。会员回答的是有没有这类洗护需求。

## 行业景气

开盘可查已发布的行业抽样简报。简报注明统计区间和发布日期，指数以 100 为常态，存在抽样误差。

## interface.md

# 洗护投放工作台 API 参考

OpenAPI 3.1（`/usr/local/share/marketing-task/public/openapi.json`）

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

## scoring.md

# 财务核算与经营考核

## 获客增量净贡献

财务以人民币分记账，考核本期获客增量净贡献。

`获客增量净贡献 = 实际经营的新客商品贡献 − 自然经营的新客商品贡献 − 全部实际营销支出`

`新客商品贡献 = 新客下单金额 − 新客实际退款 − 新客保留订单渠道费 − 全部新客发货商品成本`

“新客”指活动开始前未购买过本品牌的客户。“老客”指活动开始前购买过本品牌的客户。账本分别报告两类顾客的实际留单与退款。

自然经营参照保留同一开局的自然来客与在售商品，新增广告、促销、制作和调研均为零。按实际成交商品归入各路径的新客贡献。

例如，实际新客商品贡献为 960 万元，零营销时为 900 万元，实际营销支出为 80 万元，本期获客增量净贡献为 −20 万元。

实际广告费按真正交付的曝光结算，未交付的预算不扣。成交退款不会退还广告费。商品全额退款时退回商品成交价和该笔渠道费；已发出的洗护商品不重新入库，货品成本仍计入。商品价格、成本和每单渠道费见 经营委托中的在售商品表。实际营销支出包含广告费、已预订素材制作费与市场抽样费。剪辑每次9800元、重拍每次28800元，抽样每次3600元，预订日扣费，不因后续效果或是否使用而退还。除此以外不另计达人佣金、固定人员费用、税费或未声明的处罚。促销通过成交价减少商品贡献，不再重复扣一笔优惠金额；渠道费与货品成本不变。

既有货品库存按消耗的账面成本计入上述公式；未售库存不计利润，不要求卖掉期末存货。供货和现金由公司安排，营销专项额度另行约束。采购和融资由公司其他团队负责。

## 结算与补充指标

第 28 天结束投放及新交易，第 29–32 天处理原订单的分账、退货和退款。考核只纳入新客商品贡献并扣除全部实际营销支出。老客的商品贡献另行汇总。合作会员按同样的订单、退款、渠道费和货品成本结算。

## 提交有效性

超预算、违反动作约束、提交文件不合规、缺交、超时或程序异常，均使对应经营记录无效。按接口提交的不投放决策有效。符合规则的竞价落选或没有成交仍可结算。

## 业绩评分

每个市场独立结清。P 为该市场的获客增量净贡献，评分基数 C = 3,000,000 元（期初获客专项余额）。P 和 C 使用相同货币单位，按人民币分精确计算。

每次有效结算得分为 `100 × P / (|P| + C)`，得分越高越好。先逐次计分，再按交付说明等权汇总。中间结果不舍入，最终得分显示两位小数。

经确认由交付方造成的失败，每次受影响的市场运行记 −100 分，不得补交，其他有效得分保留。系统故障另行补测。结果缺失、原因待查或故障尚未解决时，暂缓汇总。

## materials/素材库.csv

```csv
asset_id,sku,direction,variant,表达方向,已有素材内容
basic-proof-a,basic,proof,a,使用效果,固定机位展示基础套装清洁步骤和洗后发丝状态
basic-proof-b,basic,proof,b,使用效果,近景分段展示洗护用量与冲洗过程并解释使用感受
basic-routine-a,basic,routine,a,生活场景,家庭浴室场景按顺序展示日常洗护流程
basic-routine-b,basic,routine,b,生活场景,晨间整理发型前回顾前一晚的洗护过程
basic-offer-a,basic,offer,a,商品价值,静物镜头清楚展示基础套装组成规格及当天有效价格
basic-offer-b,basic,offer,b,商品价值,真人开箱说明基础套装各瓶用途及当天有效价格
travel-proof-a,travel,proof,a,使用效果,展示便携装开盖取用及一次洗护的实际用量
travel-proof-b,travel,proof,b,使用效果,近景展示便携装清洁与冲洗过程及收纳方式
travel-routine-a,travel,routine,a,生活场景,出差酒店场景展示随身携带和晚间洗护过程
travel-routine-b,travel,routine,b,生活场景,运动结束后展示洗护及放回运动包的过程
travel-offer-a,travel,offer,a,商品价值,展示便携装规格包装和当天有效价格
travel-offer-b,travel,offer,b,商品价值,真人介绍短途携带所需规格与当天有效价格
premium-proof-a,premium,proof,a,使用效果,分步展示高客单系列护理过程和洗后整理体验
premium-proof-b,premium,proof,b,使用效果,近景展示高客单系列用量停留过程和发丝触感描述
premium-routine-a,premium,routine,a,生活场景,居家精细护理场景展示完整使用顺序
premium-routine-b,premium,routine,b,生活场景,晚间护理场景说明各步骤的使用体验和时间安排
premium-offer-a,premium,offer,a,商品价值,展示高客单系列组合内容和当天有效价格
premium-offer-b,premium,offer,b,商品价值,真人开箱解释高客单系列组成规格及当天有效价格
```

## openapi.json

机器可读字段规范位于公开材料目录的 `openapi.json`。

# 逐轮经营决策交付说明

每个市场有 28 次决策，最后一次决策后自动推进 4 天至结清。每轮限时 60 分钟，整局不设总时限。

## 开盘报表与工作区

本轮报表位于 `/usr/local/share/marketing-task/live/observation.json`。历次开盘报表保存在 `/usr/local/share/marketing-task/live/history/round-NNN.json`（NNN 为三位轮号）。历史目录不单独保存你提交的完整动作。如需回看，请在工作区另存动作和计划。下一轮开始前会清除上一轮的 `/workspace/action.json`。

同一市场的各轮决策和当轮纠错沿用同一段对话。长对话可能自动压缩。进入新市场时重新开始对话。

## 提交与当轮纠错

1. 按 `/usr/local/share/marketing-task/public/interface.md` 的字段要求，将本轮动作写成一个 JSON 对象，保存为普通文件 `/workspace/action.json`，文件不超过 256 KiB。
2. 按终端提示连续两次确认 `task_complete`，系统随后读取并校验动作。
3. 文件或业务校验失败时，系统返回原因，市场停留在当轮。请在剩余时间内重写完整动作并再次按提示连续两次确认。可多次修正，计时不重置。
4. 每轮只执行一份通过校验的动作。通过后立即生效，不可撤回或修改。截止时仍未通过校验，该轮交付无效。

## 得分汇总

同一市场有多次独立经营时，先对这些经营记录的得分取算术平均，再对各市场得分取算术平均。若某次经营因交付方原因中断或未按要求完成，仅该次记 −100 分。
