# 坚果礼盒工作台 API 参考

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

无新增安排的请求示例。当天采用动作默认值，已承诺的装配、配送和长约继续履行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | — | 如有下一经营日，开盘的 `recent` 列出装盒、店铺成交、上游成交和财务发生额，转销及改签回单随 `contract` 更新。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录，未列出全部字段。

```json
{
  "round": 2,
  "recent": {
    "day": 1,
    "packed": 0
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 折扣、报价与长约动作 | 商品优惠与折扣必须成对符合动作表。各资源只按实际获配数量和本方报价成交，扣款不得超过当时剩余的采购金。转销窗口、首日改签资格、可用量和现金按 `Observation.contract` 核验。填写分批改签对象时不得同时填写总改签量。`assign_lots: null` 与省略分批改签等效。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `prices_fen` | `object` | 否 | 商品键 → 当日标价，非负整数分，允许零价。未列商品用常规价。最高为 JSON 可精确交换的整数 9,007,199,254,740,991 分。 |
| `price_band` | `string` | 否 | 预设报价，`value`、`standard`、`premium` 分别对应常规标价的 92%、100%、124%。不得与 `prices_fen` 同时填写。 |
| `feature` | `string` | 否 | 主推商品 `snack`、`family` 或 `gift`，默认 `snack`。 |
| `promotions` | `object` | 否 | 商品键 → 含 `discount_pct`（1–100 整数）及可选 `audience`（默认 `all`）的优惠对象。可同时为多款设置。不得与单款优惠字段并用。 |
| `offer` | `string` | 否 | 单款优惠字段。 `none`、`snack`、`family` 或 `gift`，默认 `none`。 |
| `discount_pct` | `integer` | 否 | 0 至 100 的整数百分比，默认 0。折后价按标价乘以剩余百分比，再舍去不足一分。优惠商品与正折扣同时设置。无优惠使用 `none` 和 0。 |
| `audience` | `string` | 否 | `all`、`snack`、`family` 或 `gift`，默认 `all`。 |
| `box_run` | `integer` | 否 | 申报非负整数盒数，默认 0。实际投产受当日装配工位、原料和包材约束，成品最早次日可售。 |
| `delivery` | `string` | 否 | `standard` 普通配送或 `express` 加急，默认 `standard`。 |
| `reserve` | `object` | 否 | 可对 `raw`、`shell`、`freight` 分别提交资源报价。 |
| `reserve_priority` | `array` | 否 | 按优先顺序列出互异的资源键，未列资源随后按果仁、空盒、运力次序处理。 |
| `postseason` | `object` | 否 | 仅第 35 天受理，含可选 `prices_fen` 与 `promotions`，规则同日常货架。执行于第 36–42 天，省略的商品按常规价且无优惠。 |
| `survey` | `boolean` | 否 | 是否委托抽样，默认 `false`。 |
| `forward_units` | `integer` | 否 | 批发转销申报份数，默认 0。仅出现 `contract.offer` 的日期可申报正数。 |
| `wholesale_floor_fen` | `integer` | 否 | 非负整数分，默认 0。仅出现 `contract.offer` 的日期可填正数。 |
| `assign_units` | `integer` | 否 | 首日总改签申报份数，默认 0。使用分批对象时须省略此字段。 |
| `assign_lots` | `object` 或 `null` | 否 | 交割日字符串 → 批次申报份数。`null` 与省略等效。 |
| `assign_bid_fen` | `integer` | 否 | 首日每份改签手续费。只在提交正申报量时填写非零报价，最低报价和开单费用见 `contract.assignment_offer`。 |

当天动作当日生效。`postseason` 排定第 36–42 天的货架，已发生的装配、配送和委托可跨日延续。

#### 资源报价

`reserve` 的键是 `raw`、`shell` 或 `freight`，各项均可省略。每个资源对象只包含 `units`（申报数量）和 `bid_fen`（单位出价，分），均为非负整数。申报量可超过市场挂牌量。按本期挂牌量、双方报价和剩余采购金成交。每项最多以可负担的整份数成交。报价低于底价时，该项无成交。已购买的运力在交付日选择 `express` 时启用。

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`、`rounds`、`day` | `integer` | 轮次从 1 开始，经营期共 35 轮。day 是当天的自然日序号 |
| `cash_fen`、`reserved_freight` | `integer` | 本店剩余上游采购金（分）、当天可用保时名额（次），均为开盘值 |
| `inbound` | `object` | 已竞得资源按未来交付日字符串分组，同日到货的 `raw`、`shell` 和 `freight` 各自合计。今日到货已并入库存或到期运力。长约散果见 `contract.remaining_deliveries` |
| `market.origin_panel` | `object` | 仅第 1 天提供。键为 7 天集货期的首日字符串（`"1"`、`"8"`、`"15"`、`"22"`、`"29"`），值为受访产地供货商报告的计划可供量指数，非负整数。100 表示常态，可超过 100。供货计划不承诺实际数量或价格 |
| `market.routine_pipeline_index` | `integer` | 按家庭样本中的 D+3 至 D+8 天日常采购打算折算的指数点 |
| `market.list_price_fen` | `object` | 三款商品的常规标价在 `standard` 下，另外两项列出预设报价 |
| `market.substitute_index` | `integer` | 当前同类商品比价和曝光压力的有噪声指标，0–160。 |
| `market.raw_dispatch_status` | `string` | 散果集货当天状态，normal 或 tight。报价和数量见 market.exchange。 |
| `market.exchange` | `object` | `raw`、`shell`、`freight` 分别列出当批可竞数量 `units`、单位底价 `floor_fen`（分）和交付日序号 `due_day`。成交时锁定该日。果仁为当日加 2 至 6 天，空盒和运力均为当日加 3 天 |
| `market.gift_pipeline_index` | `integer` | 按家庭样本中的 D+3 至 D+8 天礼赠打算折算的指数点，临近送礼日只覆盖截止日前的部分 |
| `recent.auction` | `object` | 昨日三项竞标各自的本店成交数量 won、实付总金额 paid_fen 和双方合计中标数量 market_taken |
| `stock` | `object` | 当天可用库存。raw_units 是散果份数，gift_boxes 是已装好的礼盒数，shells 是空盒套数 |
| `market.gift_interest_index` | `integer` | 按家庭样本中的 D−2 至 D+3 天礼赠意向折算的热度指数点，限定在经营起始日至送礼截止日前 |
| `market.standard_days`、`market.holiday_delivery_day` | `integer` | 从今天起普通配送的预计天数，以及送礼截止日序号 |
| `market.rival_offer`、`market.rival_discount_pct` | `string / integer` | 同行当前公布活动的品类及减价百分比。none 表示未发布活动 |
| `recent` | `object` | 上个经营日的店铺回单，首次开盘为空对象。day 是发生日，orders 是各规格实际下单件数，packed 是当日实际投产的盒数，finance_fen 是当日财务科目的发生额，单位为分 |
| `research`、`survey_busy` | `object / boolean` | 最近一份已发布的调查报告，以及是否仍有调查在途。没有报告时 research 为空对象 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `contract` | `object` | 当前长约、改签和批发转销资料，字段见下文。 |
| `market` | `object` | 当期商品、报价或客群热度等公开市场信息。字段见下文。 |

`market.household_panel` 是开盘到达的当日问询样本。 `survey_day` 为调查日，`respondents` 为每日受访户数，`gift_recent`、`gift_tentative` 和 `routine_tentative` 依次给出 D−2 至 D+3 天的送礼意向、D+3 至 D+8 天的送礼意向和 D+3 至 D+8 天的日常采购意向户数。窗口可能重叠，同一户可有不同类型的打算。指数以样本覆盖率折算，约每 20 户全店折算意向为 1 点。计划可取消、变更时间或转到其他渠道。

委托调查每次 650 元，在当日从 24,000 户中抽取 300 户，两天后开盘可见。在上一份调查仍在途时请求会跳过，也不会再次收费。field_day、available_day、sample 分别是调查日、可读取日、样本户数。gift_within_week 是样本中近期有送礼需求的户数，deal_waiters 是样本中表示倾向等待优惠的户数。报告保留到下一份发布。

缺省动作采用常规标价、主推小包、没有优惠、面向全体、不装新盒、普通配送、不做调查。`market.assembly_capacity` 为当日装配工位可完成的盒数。装盒申请可高于该数量，实际装盒量以回单为准。

#### 长约和批发转销

`contract` 每日给出自留长约份数 `units`、每份合同价 `unit_fen`、全季合同额 `payable_fen`、期末每份剩余长约散果加工回购单价 `recovery_fen`、累计实际批发收款 `wholesale_received_fen`，以及按未来交付日列出的尚归本店的普通批次 `remaining_deliveries`。当批到货时，开盘 `stock.raw_units` 已扣除直接转销的部分。货款在当天交割后更新。

第 6、13、20、27 天才有 `contract.offer`。其中 `units` 是本店这次可申报的来货份数，`delivery_day` 是交付日，`high_capacity`、`low_capacity` 是两档双方共用的收货名额（份），`high_fen`、`low_fen` 是每份批发净收购价（人民币分）。该日可在原有动作上加 `forward_units`（转销申报上限，0 到本店该批份数的整数）和 `wholesale_floor_fen`（接受的每份最低净价，非负整数分）。省略时分别为 0 份、0 分。其他日期两字段仅允许省略或填 0。

竞配后，`contract.last_trade` 从次日开盘起保留最近一次结果，含决策日、交付日、两档净价与公开容量，以及本店两档获配数 `brand_high`、`brand_low`、合计获配 `brand_units`、交割应收金额（分） `brand_receivable_fen` 和全场两档成交量 `market_high`、`market_low`。每日 `recent.finance_fen` 的 `ingredient_fen` 在第一天列整季承购成本，`wholesale_fen` 列当日实际转销货款。

#### 第一日改签

`contract.assignment_offer` 只在第一日开盘提供。`capacity` 和 `lot_capacity` 分别是加工厂全季共享上限和第 1、8、15、22、29 天的分批上限。`eligible_lots` 是本店各批有权申报的份数。 `min_bid_fen` 是每份手续费的最低报价，`fixed_fee_fen` 是一旦成交需付的开单费，`processor_unit_payable_fen` 是加工厂付给原供应商的每份合同价。`processor_interest_band` 是开盘发布的同行询价热度档，取 0–3。`tight_lot_day` 指出加工厂在本场公告中标注为产能紧张的交割日。开盘可见各批的挂牌容量和询价信号，参与方的密封出价与申报数量在成交前保密。

第一日可同时提交 `assign_units` 和 `assign_bid_fen`，单位分别为散果份数与每份手续费的人民币分。份数不得超过本店可改签的总货权。申报量可以高于厂方挂牌容量。当日采购金须能覆盖开单费及按挂牌容量估计的最大获配费用。也可用 `assign_lots` 代替 `assign_units` 指定改签批次。键为交割日字符串，值为该批申请份数，上限为该批本店可改签的货权，未列批次申请量为 0。填总量时按可承接批次容量比例分摊，整数余数按从大到小补足，同余先给早批次。每批先受本店货权及厂方挂牌量限制，再按出价优先分配加工容量，同价同行优先。只有实际获配份数按自己的报价计费，未获配仍按本店长约履行。不开单时数量和出价均省略或填 0，仅第一日允许非零。

`market.late_panel` 仅第一日可见，给出访谈数 `interviewed` 和有意在后半季下单的受访者数 `tentative_orders`。该调查为团购买方意向样本。

改签在首日装盒和零售前完成。随后 `contract.assignment_result` 保留本方申请量 `requested_units`、实际获配 `accepted_units`、本方报价 `own_bid_fen`、实际费用 `fee_fen` 和双方合计承接量 `market_units`。合同每日显示 `original_units`、`assigned_units`、`assigned_by_lot`、`assignment_fee_fen`、`units` 和 `payable_fen`。开盘库存、未来交割及批发可售量均按实际货权计算。初始 400 个成品礼盒继续归本店。

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的自然日，两端均含）、`published_period`（可读的自然日）和 `index`（抽样指数）。这里的自然日编号从 1 开始。

### Receipt

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `recent` | `object` | 上个经营日的零售、装盒、竞标和财务回单，首日为 `{}`。 |
| `recent.returning_orders` | `integer` | 上日订单中，来自此前在本店有过留单记录的家庭的订单数，非负整数。此前尚未结完售后的订单不计作留单。按本次下单时的记录归类，之后不回溯修改 |
| `contract.last_trade` | `object` | 最近一次已发布的批发转销结果。 |
| `contract.assignment_result` | `object` | 首日改签的实际获配和费用回单。 |

`recent.list_prices_fen` 是上日各款实际标价。`recent.promotions` 按商品列出实际生效的折扣和适用客群。`recent.promotion` 记录单款优惠字段，采用多款优惠对象时该字段保留单款接口默认值。`recent.orders` 按商品统计下单量。`recent.returning_orders` 是上述下单量中老客订单的合计数。
