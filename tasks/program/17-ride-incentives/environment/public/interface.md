# 城市运营工作台 API 参考

[OpenAPI 3.1](openapi.json) 描述两项工作台操作。数据为 JSON，金额均为人民币分。读取与交付文件的位置见本次交付说明。

## Operations

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 当天可用资金、专项激励余额、合同费率、分区分时看板和最近一份回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 当天无活动。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 次日开盘可读上日回单。第 14 次提交后进入清算。 |
| 无效 | — | 字段、数值、区段或资金承诺不符合合同，该市场交付无效。 |

**Response example** 首日开盘报表摘录。

```json
{"round":1,"rounds":14,"last_receipt":null}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 结构 | 动作须为 JSON 对象。可省略 `offers`，缺省为空列表。表内每行须指定片区和时段，金额和名额均可省略。仅接受列明字段。 |
| 区段 | 每天最多九个不同的片区与时段组合，同一组合只能出现一次。 |
| 数字 | 动作金额及名额须写为 0 至 9,007,199,254,740,991 的 JSON 整数，不接受小数、指数记法或布尔值。每张乘客券不得超过合同车费 3,200 分。 |
| 资金 | 各行的 `coupon_fen × coupon_count + bonus_fen × bonus_count` 相加不得超过 `available_fen`。两项活动分别计名额。 |
| 审批 | 申请总额超过 `incentive_balance_fen` 仍可受理，按下列规则折算名额。 |

当天申请总额超过专项余额时，按各项申请金额占比分配专项余额。依早、午、晚排序，同一时段依居住区、商务区、交通枢纽排序，同一区段先乘客券后司机奖。各项累计申请金额乘以专项余额再除以申请总额，四舍五入到分。与前一项累计值之差为该项份额，首项从零起算。份额除以面额向下取整即为批准名额。未超额时正面额活动按申请数批准。零面额批准零份。

## Schemas

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `offers` | array | 否 | 当天的区域时段活动列表。默认空列表。 |
| `offers[].zone` | string | 是 | 上车区。居住区 `residential`、商务区 `business`、交通枢纽 `hub`。 |
| `offers[].slot` | string | 是 | 早间 `morning`、午间 `midday`、晚间 `evening`。 |
| `offers[].coupon_fen` | integer | 否 | 每笔合资格完单的乘客券面额，分/单。默认 0。 |
| `offers[].coupon_count` | integer | 否 | 该区段当日乘客券申请名额，张。默认 0。 |
| `offers[].bonus_fen` | integer | 否 | 每笔合资格完单额外付给司机的奖励，分/单。默认 0。 |
| `offers[].bonus_count` | integer | 否 | 该区段当日司机奖励申请名额，笔。默认 0。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`, `rounds` | integer | 当前经营日（1 至 14）与总经营日数（14）。 |
| `available_fen` | integer | 当天开盘可用资金，分。全城申请总额的上限。 |
| `incentive_balance_fen` | integer | 开盘专项激励余额，分。两项活动共用，每日按实际兑付扣减，车费回款不增加额度。 |
| `tariff` | object | 当前项目合同费率。 |
| `tariff.fare_fen`, `tariff.driver_base_fen`, `tariff.service_cost_fen` | integer | 每笔完单的基本车费、司机基础结算款和履约服务费，分/单。 |
| `tariff.daily_project_fee_fen`, `tariff.settlement_lag_days` | integer | 每日专项值守费（分/天），以及每笔完单的应收差额隔多少天到账。 |
| `board` | array | 九个片区和时段组合的开盘数据，按片区和时段识别。 |
| `board[].zone`, `board[].slot` | string | 片区和时段，取值同 Action。 |
| `board[].recent_requests`, `board[].recent_completed` | integer | 上日同格本平台叫车请求数、完成行程数，首日为交接记录。 |
| `board[].recent_online`, `board[].recent_cancelled` | integer | 上日同格本平台可接单司机人数（区段内去重）、配车后接驾阶段取消的单数，首日为交接记录。 |
| `board[].search_index` | integer | 该区段当天开盘前的出行相关搜索热度指数。各区段统一以历史基准 100 计。 |
| `board[].driver_plans` | integer | 开盘前在本平台申报有意在该区段接单的司机人数，包含多平台司机，意向可更改。 |
| `board[].notice` | string | 该格当天的公开交通通告。常规 `routine`、地铁服务调整 `metro_service_change`、铁路到站 `rail_arrivals`、道路施工 `roadworks`。 |
| `board[].rival_coupon_fen`, `board[].rival_bonus_fen` | integer | 同行在该区段当日公开的乘客券和司机奖励，分/单。 |
| `last_receipt` | Receipt 或 null | 上日已公布的回单，首日为 null。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day`, `completed` | integer | 发生业务的经营日与全城该日完单数。 |
| `coupon_cost_fen`, `bonus_cost_fen` | integer | 全城当日实付乘客券和司机奖励总额，分。 |
| `service_cost_fen`, `daily_project_fee_fen` | integer | 全城当日履约服务费和值守费总额，分。 |
| `cells` | array | 九个片区和时段组合的当日明细。 |
| `cells[].zone`, `cells[].slot` | string | 片区、时段，取值同 Action。 |
| `cells[].requests`, `cells[].online` | integer | 本平台在该区段收到的叫车请求数、可接单司机人数（区段内去重）。 |
| `cells[].completed`, `cells[].unmatched`, `cells[].cancelled` | integer | 按上车区统计的完单、未能配到车、配车后接驾阶段取消的单数，合计为本平台该格请求数。 |
| `cells[].mean_pickup_minutes` | number | 本平台该格已配车请求的平均预计接驾时间（分钟），包含配车后取消的请求。无配车时为 0。 |
| `cells[].arrivals`, `cells[].empty_departures` | integer | 该时段本平台载客完单到达该区的车次（按目的区），以及本平台在线司机从该区跨区空驶的车次（按出发区）。 |
| `cells[].coupon_approved`, `cells[].bonus_approved` | integer | 该区段当日批准的乘客券名额（张）与司机奖励名额（笔）。 |
| `cells[].coupon_reached`, `cells[].bonus_reached` | integer | 本平台在该格实际发出正面额乘客券、司机奖励通知各自触达的人数。 |
| `cells[].coupon_count`, `cells[].bonus_count` | integer | 本平台该格实际兑付的乘客券张数、司机奖励笔数。 |
| `cells[].coupon_cost_fen`, `cells[].bonus_cost_fen` | integer | 该格实付乘客券、司机奖励，分。 |
