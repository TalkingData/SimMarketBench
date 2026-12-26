# 户外装备店工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每个经营日读取一次开盘报表，提交一个动作对象。读取和提交方式见本次交付说明。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 已送达的报表、公开合同与本店回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 全部使用当天的默认值。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | — | 第 2–42 天开盘的 `receipt` 附前一天的回单。第 42 天提交后进入清算。 |
| 无效 | — | 未通过校验的交付记作无效市场。 |

**Response example** 首日开盘回单摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 类型 | 价格、金额、日期和件数须用十进制整数提交（如 `1`）。未知字段不受理。价格须为正且可用 JSON 安全整数精确表示。 |
| 现金 | 按可受理的数量预核常规采购、加急、内容与推广合计金额。 |
| 承诺 | 新排期在今天之后、42 天以内；取消须对应已有可撤场次；附限价须同时指定有效的未来场次。同一场限价只受理一次。当天实际售价取挂牌价与已公布上限两者中的较低值。 |

## Schemas

商品数量和价格的四列依次为家庭帐篷、轻量帐篷、地垫、营灯。订单与预约的四列依次为家庭帐篷单（可含灯）、轻量帐篷单、地垫单、单灯订单。按日期索引的对象用经营日的十进制字符串作键。

所有动作字段均可省略。`buy`、`rush`、`reserve` 缺省为四个零，`media` 缺省为零。

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `prices` | array | 持续有效的四件商品挂牌价，正整数元。 |
| `buy` | array | 常规申购件数，按可供量及当日条款确认。 |
| `rush` | array | 加急申购件数，受剩余货源和加急额度约束。 |
| `reserve` | array | 当天留货件数，最多执行至实际可售量。 |
| `live` | boolean | 是否开播，缺省按日历。 |
| `content` | boolean | 是否制作当天内容，缺省为否，单次 800 元。 |
| `bundle` | boolean | 家庭帐篷与营灯是否组套，默认是。 |
| `cancel` | integer | 撤销已排且未过期的场次，已承诺限价的场次不可撤销。0 为无操作。 |
| `announce` | integer | 公布未来一个营业日的场次，0 为无操作。 |
| `offer_prices` | array | 同时为 announce 指定该场当天四件商品的价格上限，限价一经公布不可改。 |
| `media` | integer | 当天付费推广金额，非负整数元。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | integer | 当前经营日，1–42。 |
| `rounds` | integer | 总经营日数。 |
| `cash_fen` | integer | 可用经营现金（分），负数表示待抵扣款项。 |
| `stock` | array | 四件商品的可新售数量，已经扣除锁货。 |
| `prices` | array | 四件商品的常规挂牌价（元）。 |
| `inbound` | array | 从明日起逐日七行已确认采购到仓件数。 |
| `payouts_fen` | array | 从明日起十三天预计到账净额，售后登记后更新。 |
| `media_quote_index` | integer | 当周推广报价指数，100 为基准。 |
| `supplier` | array | 今天供应商可受理的数量。 |
| `expedited` | array | 其中可加急数量。 |
| `lead_days` | integer | 今天常规采购到仓的自然日数。 |
| `sessions` | array | 本店从今天起已排的场次日期。 |
| `announced_prices` | object | 本店已对外承诺的当日商品价格上限，按日期索引。 |
| `settlement_days` | integer | 当天新单确认收货至到账的自然日数。 |
| `announcement` | string | 已送达的结算条款变更公告；无公告为空字符串。 |
| `reservations` | object | 各已公布场次的预约组数，按日期索引。 |
| `peer_sessions` | array | 四家同行各自已公布且尚未结束的场次日期。 |
| `peer_prices` | array | 最近开盘可查的四家同行挂牌价（元）。 |
| `weekend_outlook` | number | 周末出行景气预报指数，1 为基准。 |
| `receipt` | Receipt | 上一经营日的回单；首次开盘为空对象。 |
| `crew_hours` | integer | 本周演示与制作团队剩余可排工时。 |
| `prepared_hours` | integer | 开盘已备场的工时。 |
| `reservation_interest` | object | 按日期列各订单类别的预约组数，四列依订单类别顺序。未列出的日期没有已登记意向。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day` | integer | 回单所属经营日。 |
| `orders` | array | 按家庭帐篷单（可含灯）、轻量帐篷单、地垫单、单灯订单排列的支付单数。 |
| `refund_orders` | array | 当日登记退款的原订单数，同订单类别排列。 |
| `visits` | integer | 当天本店采购客群访问估计。 |
| `entry_visits` | array | 当天去重采购组访问，按货架、直播、内容推广入口排列。 |
| `entry_orders` | array | 上述访问形成的支付订单，按同一入口排列。 |
| `returning_estimate` | integer | 其中此前已访客群的回访估计。 |
| `paid_fen` | integer | 本日支付总额（分）。 |
| `reservation_arrivals` | integer | 当天预约到场总组数。 |
| `dispatched` | array | 实际发运的四类商品件数。 |
| `live` | boolean | 当天是否安排开播。实际开播工时见 live_hours。 |
| `held` | array | 当天执行的留货件数。 |
| `regular_confirmed` | array | 确认的常规采购件数。 |
| `rush_confirmed` | array | 确认的加急采购件数。 |
| `live_hours` | integer | 当天实际用于直播演示的工时。 |
| `content_hours` | integer | 当天实际用于内容制作的工时。 |
| `new_reservations` | integer | 当天各未来场次新增预约组数。 |
| `returning_reservations` | integer | 新增预约中此前到访的组数估计。 |
| `released_reservations` | integer | 当天释放的预约组数，含撤场、未能开播及顾客取消或未到场。 |
| `reservation_orders_estimate` | integer | 到场预约客群的支付订单数估计。 |
| `reservation_checkins` | array | 按订单意向类别列实际预约到场组数，合计为 reservation_arrivals。 |
| `session_sellout` | array | 四类订单收盘时是否已无可售数量。当天留货及套装缺件也会计入，非直播日照常列出。 |
| `unhosted_reservations` | integer | 当天因撤场或到期未开播而释放的预约组数，含直播工时为零的场次。已计入 released_reservations。 |
