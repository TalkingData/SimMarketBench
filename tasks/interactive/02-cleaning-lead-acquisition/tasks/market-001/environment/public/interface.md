# 家电清洗工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

操作名用于查阅文档。实际读取和提交方式见当前模式的交付说明。每期开盘后受理一份最终动作。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数，工作台提供当前决策点的报表。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | `Observation` | 当期可用的经营信息，以及已发布的回单。 |

### submitAction · 提交本期动作

**Request body** 必填。一个 JSON 对象，数据模型为 `Action`。

**Request example**

无新增安排的请求示例。不新增广告授权、售券、用工申请、物业投标或调研。已承诺业务继续履行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | 无即时返回值 | 下一期开盘的 `regions.<片区>.recent` 列出上期业务发生额。`finance` 列出最新账目，`audits` 列出已发布的调研。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "regions": {
    "north": {
      "recent": {
        "spend_fen_platform": 0
      }
    }
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 动作结构与四周用工 | 顶层为空对象时适用于所有期。否则四区都须提交完整计划。签约轮的 `staff` 须为三个整数，`[0, 0, 0]` 表示不申请。非签约轮必须显式填 `null`。可选字段按表中规则省略，须遵守其类型。 |
| 日授权与调研费用 | 推广授权由经营方安排。实际扣款受扣款当时的可用现金、剩余推广余额及成交供给约束。所有地区的调研费合计不得超过开盘 `finance.available_fen`。 |
| 物业投标与进场费 | `property_bid_fen` 只在自然日 1、15、29 等两周首日可填正数，其他日期只能填 0 或省略。实际发生的进场费从现金和半年推广余额单列扣款。标日中标且授权集中招募时，物业可开展付费招募，费用见 `property_recruiting.recruiting_fee_fen`。 |
| 开盘状态 | 报表与动作各有独立的结构。签约标记、招标日和调研付款能力须结合本期开盘报表校验。动作受理后，实际成交、出量和费用以回单为准。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。名称中独立的 `fen` 表示人民币分，`yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `north` | `DistrictPlan` | 非空动作时 | 北区计划。 |
| `east` | `DistrictPlan` | 非空动作时 | 东区计划。 |
| `south` | `DistrictPlan` | 非空动作时 | 南区计划。 |
| `west` | `DistrictPlan` | 非空动作时 | 西区计划。 |

顶层提交 `{}` 或四区完整计划。空动作不新增广告授权、售券、调研、物业投标或用工申请，已签合同、已约订单及已售券继续履行。各区沿用上期的服务、两种报价、券期、计件档和周末提前开放比例。首期空动作采用 `ac`、两个基准价、14 天券期、计件档 0 和提前开放比例 0。

#### DistrictPlan

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `budget` | `object` | 是 | `platform`、`voucher`、`community`、`crm` 四个键，值为各入口每日授权的整数人民币分。取非负整数。实际成交扣款以余额、现金、渠道供给和回单为准。 |
| `service` | `string` | 是 | 主推服务，取 `ac`、`hood` 或 `home`。 |
| `quote`、`voucher_quote` | `integer` | 是 | 平台、社区及老客服务报价（`quote`）与团购券报价（`voucher_quote`），以基点表示基准价乘数。各取非负整数，10000 表示基准价。实际报价（分）为服务基准价（分）乘以报价基点再除以 10000，舍去不足一分的部分。 |
| `valid_days` | `integer` | 是 | 券有效期，取 7、14 或 21 天。 |
| `cap` | `integer` | 是 | 片区每日售券上限，取非负整数张。 |
| `early` | `integer` | 是 | 允许提前锁定周末档期的家庭百分比，取 0–100。服务日前一天开放剩余空位。 |
| `pay` | `integer` | 是 | 计件档，取 0、1 或 2。 |
| `staff` | `integer[]` 或 `null` | 是 | `monthly` 为真时，填写三个整数组成的数组，依次为固定技师申请数、合作师傅申请数（均为非负整数）、保证报酬档 0–2。竞争和现金决定实际签约数。其他轮次必须填 `null`。 |

##### DistrictPlan 可选字段

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `audit` | `boolean` | 否 | 布尔值，默认 `false`。每区申请即扣 18,000 分，从此前七天内抽取去重后最多 80 户，答复在随后公布的调研回单查看。 |
| `products` | `object` | 否 | 渠道到主推服务的对象，键取 `platform`、`voucher`、`community`、`crm`，值取 `ac`、`hood` 或 `home`。仅填写需要单独指定服务的渠道，其他渠道沿用 `service`。 |
| `voucher_days` | `string` | 否 | `weekday`、`weekend` 或 `any`，默认 `any`；券售出后沿用该限制。 |
| `community_event` | `object` | 否 | 对象须同时填写 `site`（0–74）、`lead_days`（1–7）、`minimum`、`slots`（均为非负整数）四个整数。分别表示小区、上门日距当天的天数、最低意向登记户数、预约上限。省略则采用物业当天的默认活动安排。普通活动达到最低登记后才可接单，预约须有可用班段。中标后日常社区活动按主小区和合同周六安排，付费集中招募按物业合同另行安排。 |
| `max_cpm_fen` | `object` | 否 | 对象可分别填写 `platform` 和 `voucher` 的每千次广告出价上限，每项为非负整数分，未指定渠道默认 18,000 分。 |
| `audience` | `string` | 否 | `broad` 或 `intent`，默认 `broad`。意向包按平台合同约定的采购曝光三分之二交付，实际曝光倒算的千次费用可高于采购出价。 |
| `property_bid_fen` | `integer` | 否 | 物业投标报价，非负整数分。仅在物业开放投标时可报正数，当日现金或推广余额不足时该报价不参与评选。省略为 0。 |
| `property_recruitment` | `boolean` | 否 | 是否授权本次中标日支付集中招募费用。省略时正额的社区日常授权同时授权集中招募。该费用与社区日常授权、进场费分别结算。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`、`rounds`、`day` | `integer` | 整数，分别为当期期号、总期数和当期开盘自然日。 |
| `monthly` | `boolean` | 布尔值，表示本期是否开放四周用工申请。 |
| `media_remaining_fen` | `integer` | 整数，剩余推广余额。 |
| `finance` | `object` | 资金对象。`cash_fen` 为现金，`available_fen` 为可用余额，`held_fen` 为冻结金额，`receivable_fen` 为未收款项。`gross_completed_fen`、`paid_out_fen`、`posted_refund_fen` 为累计完工金额、已拨款和已入账退款。`costs_fen` 按费用科目列示，`due_by_day_fen` 按自然日列示待结款金额。`current_lag_days` 为当前账期，`notices` 列出已公告账期及公告日、生效日和条款版本。 |
| `audits` | `object[]` | 已发布的调研数组，最多六条。`region` 为片区，`published_day` 为发布日，`sampled` 为抽样户数，`reasons` 按原因给出收到的答复数。空数组表示当前没有已发布的调研。 |
| `category_cycle` | `object` 或 `null` | 最近一期行业抽样简报，含覆盖首末日 `window_start`、`window_end`、发布日期 `published_period` 和抽样指数 `index`。尚无已发布简报时为 `null`。 |
| `regions` | `object` | 以 `north`、`east`、`south`、`west` 为键的四区对象。 |

#### 片区字段

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `heat`、`rival_quote`、`reputation` | `integer / integer / number` | 本区公开热度、同行普通服务报价（基点）、本店口碑。 |
| `staff`、`customers`、`vouchers` | `array / integer / integer` | 固定与合作技师人数数组（固定班组按 28 天、合作团队按四周的 4 个周六签约）、累计服务客户数、待预约券数。 |
| `free_weekend_units` | `integer` | 未来 14 天（含当天）已签约或已获配的固定、合作及机动技师周末剩余半小时数。 |
| `shared_roster` | `object` | 自然日字符串对应从本期开盘日开始的 14 天排班，每天按 0、1、2 号列出三个共享技师对象。`can_hood` 为布尔值，表示该技师是否能接油烟机及双机，否时仅接挂机。`other_units`、`cleaning_units` 分别为其他业务占用、清洗已预约的半小时数。`free_slots` 是八位字符串，从左到右对应八个半小时，`1` 表示空档。 |
| `shared_dispatch_fen_per_halfhour` | `integer` | 当前排班期每个共享半小时的内部调度加价。 |
| `tender_site`、`property_contract`、`reserved_saturdays` | `integer / object / object` | 当期标的小区、有效物业合同、已预留周六与小区的对应表。合同字段为 `owner`（0 本店、1 同行）、`site`、`until`（到期自然日）、`completed`（合同内已完工单数，含随后退款，覆盖主小区日常活动与三个小区的集中招募）。无有效合同时合同为 `{}`。共享名单中的 0 号技师在合同日还受合同用途约束。 |
| `property_recruiting` | `object` | `sites` 为集中招募的三个小区编号数组，含主小区 `tender_site`。公开估计包括 `households_estimate`、`ac_estimate`、`hood_estimate` 及招募费用 `recruiting_fee_fen`。两个品类的估计可包含同一户。 |
| `ad_offers` | `object` | 当期报价和供给。平台、团购的 `floor_cpm_fen` 是每千次曝光起价，`daily_impressions` 是每日可购曝光。社区、回访的 `daily_max_fen` 是当前开盘对应的每日可购金额。随客户池变动的额度以履约时供给为准。 |
| `recent` | `object` | 上期片区经营回单。字段见 Receipt。首期为 `{}`。 |

### Receipt

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `regions.<片区>.recent` | `object` | 片区经营回单，见下列计数及收支项。首期为 `{}`。 |

下文的渠道为 `platform`、`voucher`、`community`、`crm`，服务为 `ac`、`hood`、`home`，技师来源为 `shared`（共享）、`core`（固定）、`partner`（合作）、`flex`（机动）。

下一期开盘的 `regions.<片区>.recent` 带回上一期的计数和收支。各项为非负整数，零发生额字段可省略。财务回款与退款同时反映在 `finance`，调研另列在 `audits`。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `impressions_<渠道>`、`contacts_<渠道>`、`qualified_<渠道>` | `integer` | 实际曝光（仅平台、团购）、咨询、接受服务匹配或二次报价后的咨询。 |
| `area_views_platform`、`area_views_voucher` | `integer` | 分别为上期平台和团购实际曝光中打开服务范围页的次数。每次曝光最多记一次，同一家庭多次曝光可分别计数。 |
| `booked_<渠道或服务>`、`completed_<渠道>`、`no_slot_<渠道>` | `integer` | 确约、完工及未排到合适班次的次数。一个客户可有多次接触或档期尝试。 |
| `kept_<渠道>`、`refund_<渠道>`、`spend_fen_<渠道>` | `integer` | 已留存服务数、退款数、已扣推广费用（分）。 |
| `service_<服务>`、`jobs_<技师来源>`、`issued_voucher` | `integer` | 按品类完工、按技师来源履约、售出券数。 |
| `expired_voucher` | `integer` | 本期到期仍未能预约的团购券数。 |
| `rival_pay_signal` | `integer` | 上期末同行公开招聘的计件档信号，按 0、1、2 档列示。 |
| `property_recruiting_qualified`、`property_recruiting_booked`、`property_recruiting_fee_fen` | `integer` | 物业招募的咨询匹配数、确约数及已扣招募费（分，已计入社区支出）。物业合同及已预留日期可从下一期开盘的片区字段查看。 |
| `travel_units_<渠道>` | `integer` | 按完工日记的转场半小时数，含随后退款订单，不含空跑。 |
| `no_show_<渠道>` | `integer` | 本期空跑单数。 |
| `receipts_fen_<渠道>` | `integer` | 本期售后确认未退款的服务收入（分），在完工后第 3 天确认。实际回款日期见 `finance`。 |
| `cost_fen_<渠道>` | `integer` | 按上门日记的完工成本与空跑支出（分），包括材料、计件、转场、渠道服务费，不含推广、进场及保底。 |
| `core_guarantee_fen`、`partner_guarantee_fen` | `integer` | 本期签约时分别预付的固定与合作技师保底（分）。 |
| `property_won`、`property_entry_fen` | `integer` | 本期中标次数及实际支付的进场费（分）。 |
| `property_kept`、`property_receipts_fen` | `integer` | 仅集中招募订单，按完工后第 3 天确认的留单数及未退款收入（分）。已包含在社区对应项。 |
| `property_cost_fen` | `integer` | 仅集中招募订单，按上门日记的完工成本及空跑支出（分）。已包含在 `cost_fen_community`，不含保底、进场费及招募费。 |
