# 城市招商工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 当周可用资金、人员与配送排班、原有门店供货计划、候选店名册和上周履约记录。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 本周无新增安排。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 第 2 至 12 周开盘提供上周回单。第 12 次提交后进入清算。 |
| 无效 | — | 字段、资金或排班不符合合同，该市场交付无效。 |

**Response example** 第一周开盘报表摘录。

```json
{"round":1,"rounds":12,"last_receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 数据格式 | 动作、邀约、专项服务、排班对象仅接受列明字段。整数须为 JSON 整数字面量，不接受小数或布尔值。 |
| 门店与报价 | 邀约名单中商家编号不可重复。常规驻店和专项服务合计每店最多一次。可同时给同一店提交邀约与一项驻店。报价 0 至 9,007,199,254,740,991 整元，并受可用资金约束。 |
| 地推 | 邀约已签门店或单独给未签门店申请驻店，该项跳过且不占用工时和资金。未签门店同时收到邀约和驻店申请时，按两项合计预留。 |
| 下周地推排班 | 提交 `staffing` 时，三项均为非负整数，合计 960。第 12 周提交时照常校验格式与总量，因无下周排班而不执行、不计费。 |
| 机动配送 | 网格与时段的组合不得重复。合计班次不得超过当周可用机动班次。 |
| 资源合计 | 当周可执行的拜访和驻店合计不超过 `field_hours`。拜访、接入、奖金、全期补贴、驻店、临时支援、转岗与机动班次费用按可能执行的最大金额合计，不超过 `available_cash_fen`。 |

## Schemas

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `recruit` | array | 否 | 当周邀约列表，默认空列表。 |
| `recruit[].merchant` | integer | 是 | 名册中的门店编号，1–648。 |
| `recruit[].bonus_yuan` | integer | 否 | 签约时发给商家的一次性奖金，整元，默认 0。 |
| `recruit[].per_order_yuan` | integer | 否 | 每笔合资格送达订单的补贴，整元，默认 0。 |
| `support` | array | 否 | 常规驻店的门店编号列表，每项为整数 1–648，默认空列表。 |
| `service` | array | 否 | 当周专项驻店列表，默认空列表。 |
| `service[].merchant` | integer | 是 | 门店编号，1–648。 |
| `service[].kind` | string | 是 | 商品梳理 assortment 或拣货支持 picking。 |
| `staffing` | array | 否 | 下周一区、二区、三区的地推人时，依次填 3 个非负整数。不填则沿用本周排班。 |
| `dispatch` | array | 否 | 当周机动配送排班列表，默认空列表。 |
| `dispatch[].district` | string | 是 | 配送网格，D01–D18。 |
| `dispatch[].slot` | string | 是 | 白天 day 或夜间 night。 |
| `dispatch[].shifts` | integer | 是 | 该网格该时段的班次数，非负。 |

### Observation

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`, `rounds` | integer | 当前经营周（1–12）与总经营周数（12）。 |
| `cash_fen`, `available_cash_fen` | integer | 当前现金余额和可供新安排使用的现金，分。前者含预留部分，可为负。 |
| `held_fen`, `receivable_fen` | integer | 未到期的逐单补贴承诺预留和已送达待回款的服务费合计，分。 |
| `field_hours`, `dispatch_shifts` | integer | 当周可排地推工时和机动配送班次数。 |
| `staffing` | array | 本周地推人时，依次对应一区 D01–D06、二区 D07–D12、三区 D13–D18。 |
| `cells` | array | 36 个网格与时段组合的本周排班与上周实绩。 |
| `cells[].district`, `merchants[].district` | string | 配送网格，D01–D18。 |
| `cells[].slot`, `merchants[].slot` | string | 白天 day 或夜间 night。 |
| `cells[].scheduled_riders` | integer | 该网格该时段本周预排的配送能力，单，不含本次申请的机动班次。 |
| `cells[].rider_capacity` | integer | 该网格该时段上周可配送总单数，含机动运力。 |
| `cells[].categories` | array | 该网格该时段本平台六个品类的供货计划和上周记录，每品类一条。 |
| `cells[].categories[].category`, `merchants[].category` | string | 食品杂货 grocery、生鲜 fresh、酒水饮料 beverage、个护 care、家居日用 home、宠物用品 pet。 |
| `cells[].categories[].scheduled_stock` | integer | 本周原有门店申报的上架计划，份，每份可供一单。 |
| `cells[].categories[].requests` | integer | 该品类上周购买请求数，单。 |
| `cells[].categories[].stockouts` | integer | 因门店可供量不足而未满足的请求数，单。 |
| `cells[].categories[].rider_misses` | integer | 因当班运力不足未能送达的请求数，单。 |
| `cells[].categories[].delivered` | integer | 上周已送达订单数，含原有门店和招募门店，单。 |
| `merchants` | array | 648 家候选店的名册，包括已签约和已退出的门店。 |
| `merchants[].id` | integer | 门店编号，1–648，同一市场内保持不变。 |
| `merchants[].weekly_capacity` | integer | 门店报备的周接单上限，单。 |
| `merchants[].unit_margin_fen` | integer | 门店报备的本平台每笔送达订单毛利，分，已扣货品和平台费用，补贴和每周经营费用另计。 |
| `merchants[].visit_hours`, `merchants[].support_hours` | integer | 本店一次拜访、一次驻店各需的地推工时。 |
| `merchants[].joined` | boolean | 本店当前是否已签约且未退出。 |
| `merchants[].status` | string | 待招募 prospect、待上线 onboarding、活跃 active、暂停接单 dormant、已退出 expired。 |
| `merchants[].activation_week`, `merchants[].contract_until` | integer | 本次合作的上线周、当前合同截止周（含续期）。当前无合同时均为 0。 |
| `merchants[].requested_bonus_yuan` | integer 或 null | 商家本周按每单补贴 1 元反馈的一次性意向奖金，整元。已签或未提供时为 null。 |
| `merchants[].service_request` | string | 本周反馈的专项服务需求。未提出 none、商品梳理 assortment、拣货支持 picking。 |
| `merchants[].reserved_band` | array 或 null | 商家本周在另外两家平台合计已约单量的闭区间。两个整数表示下限和上限，每档 5 单。未反馈时为 null。 |
| `merchants[].last_support_week` | integer | 本项目最近一次实际驻店的周次，从未执行为 0。 |
| `merchants[].last_listed_units` | integer | 上周该店在本平台实际上架的可供份数，含未售部分，一份可供一单。未上架为 0。 |
| `merchants[].last_orders`, `merchants[].lifetime_orders` | integer | 该店上周及本项目累计在本平台的送达单数，累计数包含历次合作。 |
| `merchants[].rival_orders_band` | array 或 null | 该店上周在另外两家平台合计送达单数的闭区间，用两个整数表示下限和上限。未反馈时为 null。 |
| `merchants[].last_own_profit_fen` | integer | 该店上周在本平台的估算经营贡献，分，可为负。 |
| `merchants[].consecutive_weeks` | integer | 截至上周末，该店在本平台连续有送达订单的周数。 |
| `last_receipt` | object | 上周项目回单，首周为空对象。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `week` | integer | 回单所属经营周。 |
| `visits`, `joined`, `supported` | integer | 该周实际拜访、新签约、实际驻店（含专项）的门店数。 |
| `matched_services` | integer | 该周实际执行且类型与开盘明示需求相同的专项驻店次数。 |
| `activated`, `dormant`, `expired` | integer | 该周上线（含恢复接单）、转为暂停接单、退出的门店数。 |
| `borrowed_hours`, `moved_hours` | integer | 该周各区实际超出本区排班的支援人时之和、为下周排班转岗的人时数。 |
| `staffing_cost_fen` | integer | 该周实际支付的临时支援费与转岗费合计，分。 |
| `shifts` | integer | 该周已安排的机动配送班次数。 |
| `orders`, `repeat_orders` | integer | 该周所有送达单数及其中的复购单数，含原有门店和招募门店。 |
| `platform_receipts_fen` | integer | 该周送达订单形成的应收服务费，分。 |
| `rider_cost_fen`, `dispatch_cost_fen` | integer | 该周按单支付的配送费和机动班次费，分。 |
| `recruit_cost_fen`, `setup_cost_fen` | integer | 该周实际发生的拜访费和目录接入费，分。 |
| `bonus_fen`, `order_incentive_fen`, `support_cost_fen` | integer | 该周实际支付的入驻奖金、逐单补贴和驻店费，分。 |
