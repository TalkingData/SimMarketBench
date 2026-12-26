# 通勤鞋工作台 API 参考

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

无新增安排的请求示例。当天采用动作默认值，无新增调货、调研或付费首访。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 次日从 `recent` 查阅店铺、售后及临时工单回单，从 `discovery.last_market` 查阅实际获配首访与费用。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "recent": {
    "day": 1,
    "finance_fen": {
      "visit_fen": 0
    }
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 优惠券、调拨及费用 | 优惠额为 0–299 元（全店通用，最低标价 299 元）。调拨订单必须同时给出鞋款、整数尺码和数量，实际调拨以可供量及回单为准。临时工单和付费首访按公开出价、名额和可用金额处理。已有调查在途时跳过重复申请。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

每天开盘提交一个 JSON 对象。各字段的取值和缺省行为如下。

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `audience` | `string` | 否 | stand、walk、office。当天主推久站工作、步行通勤或办公室客群。 |
| `shoe` | `string` | 否 | flex、support。主推轻步鞋或稳撑鞋。 |
| `page` | `string` | 否 | look、fit、test。以造型图、楦型尺码说明或场景实穿为主的详情页。 |
| `guide` | `string` | 否 | none、chart、consult。无额外指引、提供尺码表或提供咨询。 |
| `coupon_yuan` | `integer` | 否 | 0–299。全店当日每双鞋的优惠额，单位元。 |
| `service` | `string` | 否 | refund、exchange。当天售后以退款为主，或优先协助换码。两种选择都允许退款及可行的换码。 |
| `restock` | `object` | 否 | 可省略；如申请，提供 shoe、size、pairs。指定鞋款、整数鞋码 36–43 和调入数量 至少 1 双，按实际供给交割。 |
| `research` | `boolean` | 否 | true、false。是否申请调查。 |
| `exchange_reserve_pct` | `integer` | 否 | 0–100 的整数百分比，默认 50。当天总名额中可优先用于换码的上限，余量在早交班日可转售前。 |
| `agency_slots` | `integer` | 否 | 非负整数工单数，默认 0。向共享服务供应商申请的次日临时名额。 |
| `agency_bid_yuan` | `integer` | 否 | 非负整数元／名额，默认 0。每个获配名额愿意实际支付的价格。 |
| `visit_bid_yuan` | `integer` | 否 | 非负整数元／首访，默认 0。对当前主推人群每一实际获配首访愿支付的报价。 |
| `visit_cap_yuan` | `integer` | 否 | 非负整数元，默认 0。当日可用于购买首访的最高金额；还受全季 28 万元推广额度的剩余金额约束。 |

各字段可省略，空对象 `{}` 表示当天主推办公室客群和轻步鞋，展示造型图，维持无额外导购、无券、以退款为主的售后方式，不调货、不调查。控制器拒绝未知字段、非法取值或结构不完整的调货对象。

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day`、`round`、`rounds` | `integer` | 当前自然日及轮次从 1 开始，共 42 轮 |
| `stock` | `object` | 当天可用于新单、换码的现货，已包含今日到货与已通过质检的退回商品。外层键为鞋款代号，内层键为字符串鞋码，值为双数 |
| `supply` | `object` | 供应商今天可供快速调拨的双数，按鞋款和鞋码列示。当日调拨与其他店共用这批供给 |
| `market.segment_heat` | `object` | 站班、步行、办公室三类客群的热度指数，约 100 为市场平均客流的标尺。依据近三日入场客群汇总，包含当前周需求变化 |
| market.store_rating_x100、rating_count | `integer` | 开盘前已入账的门店评分乘 100 及评价总数。例如 440 表示 4.40 分，期初有 100 条评价 |
| `market.rival_focus`、`rival_offer_yuan` | `string / integer` | 同行当前主推的鞋款类别及单笔优惠元数，0 表示无券 |
| `recent` | `object` | 昨日发生额，首次开盘为空对象。gross_orders 是新单，kept 是确认留下的原单，refunds 是全额退款单，exchanges 是新发生的换码次数 |
| recent 其他字段 | `object` | referred_orders、referred_kept 是推荐客户下单与确认留单数。outbound_pairs 含新单与换码出库，return_restock、damaged 分别为质检可再售和报损双数，consultations 是实接咨询数 |
| `recent.reasons`、`recent.finance_fen` | `object` | 当日售后原因次数分为 size 尺码、width 楦宽、use 场景、change 改变主意，含需要换码的申请。finance_fen 是当日财务科目发生额，单位分 |
| `research`、`research_busy` | `object / boolean` | 最新已发布研究与在途状态。没有报告时 research 为空对象。报告给出调查日 field_day、开盘发布日 available_day，以及 by_segment 中各组的 sample、wide_foot、long_walk 人数 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `channel` | `object` | 按客群公布的问询和当日与次日用工名额。字段见下文。 |
| `discovery` | `object` | 按客群列示的首访报价、公开意向及历史回单。字段见下文。 |
| `market` | `object` | 当期商品、报价或客群热度等公开市场信息。字段见下文。 |
| `season` | `object` | 采购合约与季末回购条款。字段见下文。 |

研究从基础客群中抽 150 人，三个组的样本数随抽样变化，不能用整个 150 当作每组分母。每份委托三天后开盘发布，已有研究在途时重复提交会跳过。

#### 客群问询与排班

channel.enquiries 按 stand、walk、office 列出过去三天新进入品类的潜客样本数，channel.inquiry_sample 为合计，最多 110 人。`channel.inquiry_purpose` 按相同客群给出同一批问询样本的主要问题。每组 `sample` 是本组分母，`fit_questions`（尺码／楦宽）、`wear_questions`（久站／走路体验）、`style_questions`（上班搭配）合计等于该组样本数。每位受访者只报告一个主要问题。channel.late_handover 为布尔值，表示当天是否晚交班。channel.aftercare_due 是今日需首次或再次结案的旧单数，既含最后留单也含可能退换。channel.permanent_slots 和 temp_slots 是今天可用的自有及已承诺临时工单名额。channel.tomorrow_agency 列出明天供双方争用的 pool_slots 和每个名额最低成交价 min_yuan_per_slot（元）。

#### 平台首访与季末余货

discovery.floor_yuan 列今日各客群的整数元起价；discovery.wallet_fen 为本店首访营销专项余额。任一首访字段为零都关闭当天的付费拉新。discovery.last_market 是上一销售日的回单，第一天为空对象。pool、brand、other 按 stand、walk、office 记符合条件的首访人数、本店获配及同行获配人数，差额为未售名额。paid_fen 记本店当日首访支出，store_orders 记当日按顾客分组的本店全部毛订单，包含自然与推荐订单。recent.finance_fen.visit_fen 也列同一笔媒体支出。

`discovery.intent_index` 给出各组当前购买意向的有噪声指数，数值越高代表样本显示的购买意向越强。

season.standard_cost_fen 按款式列每双采购价（分），season.tradein_fen 按款式及尺码列第 70 天优先档的净回购价（分），season.tradein_capacity 给出适用的双数，season.excess_tradein_fen 给出超过该档数量后的逐码净回购价，season.committed_regular 按款码提供五批常规订货合约的总双数，包含已经到货的批次。开盘 stock 已含当日实际到货。

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的自然日，两端均含）、`published_period`（可读的自然日）和 `index`（抽样指数）。这里的自然日编号从 1 开始。

### Receipt

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `recent` | `object` | 昨日的成交、售后、财务及用工回单，首日为 `{}`。 |
| `discovery.last_market` | `object` | 上一销售日的首访分配和费用回单，首日为 `{}`。 |

前一日经营回单见 `recent`；首访分配结果见 `discovery.last_market`。

recent.store_entries 是昨天进入本店、可直接选货或询单的潜客数，含仍需人工确认的人。recent.service_slots 逐项列出 permanent_slots、temp_slots、exchange_slots、consult_slots、checkout_slots、unused_slots，按一个自然日记录容量与用途。recent.agency_award 按 turn（竞买日）、for_day（服务日）、capacity（共享名额）、requested（达到底价的本店申请）、own、rival（获配数）、paid_fen（本店实付分）披露昨日竞价。recent.finance_fen.agency_fen 是临时名额费用。

#### 试穿处理明细

`recent.fittings` 按昨日已确认的处理结果汇总。第一天 `recent` 为空对象，之后无处理记录时明细为空数组。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `order_day` | integer | 原下单日，换码后不变 |
| `segment` | string | 顾客登记的使用场景，stand、walk 或 office |
| `shoe`、`size` | string、integer | 本次试穿的款式 flex 或 support，以及 36–43 码中的发出尺码 |
| `attempt` | integer | 0 为首次试穿，1 为换码后的试穿 |
| `outcome` | string | kept 留单、refunded 退款、exchanged 已换出待复核 |
| `reason` | string | 留单为空字符串。其他为 size 尺码、width 楦宽、use 使用场景或 change 改变主意 |
| `sent_size` | integer 或 null | 本次换出的新码，未换码时为 null |
| `pairs` | integer | 该行双数。同一订单若先换后留，分别在两次处理日各计一次 |
