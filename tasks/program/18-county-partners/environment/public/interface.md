# 县域服务商工作台 API 参考

[OpenAPI 3.1](openapi.json) 描述两项工作台操作。数据为 JSON，金额均以人民币分表示，100 分等于 1 元。文件位置见本次交付说明。

## Operations

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 当周可用资金、合同费率、导师人日、服务商与行业看板和上周回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 本周无新增安排，已生效的约定继续执行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 第 2 至 12 周开盘可读上周回单。第 12 次提交后不再开盘，继续跟踪两周营业，再用两周结清。 |
| 无效 | — | 字段、报价、名额、导师人日或资金承诺不符合合同，该市场交付无效。 |

**Response example** 第一周开盘报表摘录。

```json
{"round":1,"rounds":12,"last_receipt":null}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 结构 | 动作及每行安排须为 JSON 对象，只接受列明字段。每行必填服务商编号和行业，其余字段省略时取 0。 |
| 服务商与行业 | 每周最多 16 行，同一服务商与行业的组合至多出现一次。 |
| 数值 | 数值字段须写为 JSON 整数，不接受小数、指数记法或布尔值。奖励和名额可填 0 至 9,007,199,254,740,991 的整数。可约定零奖励。 |
| 导师 | 每行 `coach_days` 非负，合计不得超过开盘报表的 `coach_days`。可不填名额而单独安排导师。 |
| 资金 | 逐行计算 `places × (listing_fen + first_fen + retain_fen) + coach_days × coach_day_fen`，合计不超过开盘报表的 `available_fen`。 |

## Schemas

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `offers` | array | 否 | 本周安排，默认空列表。 |
| `offers[].partner_id` | integer | 是 | 服务商编号。县 1 对应 1、2，县 2 对应 3、4，县 3 对应 5、6，县 4 对应 7、8。 |
| `offers[].sector` | string | 是 | 行业。餐饮 dining、休闲 leisure。 |
| `offers[].places` | integer | 否 | 本周新增服务案名额，家。可含存量商户。默认 0。 |
| `offers[].listing_fen` | integer | 否 | 上架奖，分/家。上架验收当周末支付，默认 0。 |
| `offers[].first_fen` | integer | 否 | 首周核销奖，分/家。上架当周有核销即支付一次，默认 0。 |
| `offers[].retain_fen` | integer | 否 | 连续核销奖，分/家。从上架当周起连续三周均有核销，在第三周末支付一次，默认 0。 |
| `offers[].coach_days` | integer | 否 | 当周为该服务商在该行业安排的专项导师人日，默认 0。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | integer | 当前决策周，1 至 12。 |
| `rounds` | integer | 总决策周数，12。 |
| `available_fen` | integer | 当周开盘可用于新增安排的资金，分。已扣除预留。 |
| `held_fen` | integer | 未到期连续核销奖占用的预留款，分。 |
| `receivable_fen` | integer | 本平台已确认但尚未到账的服务费，分。 |
| `coach_days` | integer | 当周全项目可安排的专项导师人日。 |
| `coach_day_fen` | integer | 每个专项导师人日的费用，分/人日。 |
| `weekly_cost_fen` | integer | 当周固定项目费，分/周。 |
| `service_fee_fen` | integer | 每笔核销应收的服务费，分/笔。 |
| `order_cost_fen` | integer | 每笔核销应付的履约费，分/笔。 |
| `board` | array | 开盘看板，16 行。按服务商编号升序，每家先餐饮后休闲。同县同行业的搜索指数、同行平台新案数和本方上周经营总量在两家服务商名下重复展示。 |
| `last_receipt` | Receipt 或 null | 上周经营回单，第一周为 null。 |
| `board[].partner_id` | integer | 服务商编号，1 至 8。 |
| `board[].county_id` | integer | 所在县编号，1 至 4。 |
| `board[].sector` | string | 行业。餐饮 dining、休闲 leisure。 |
| `board[].declared_capacity` | integer | 该服务商自报的当周该行业可接案数，家。 |
| `board[].historical_cases` | integer | 交接前该服务商在该行业的样本案数，家。 |
| `board[].historical_retained` | integer | 交接前样本中连续三周都有核销的商户数，家。 |
| `board[].search_index` | integer | 本周该县该行业的搜索热度指数。 |
| `board[].rival_offer_fen` | integer | 同行向该服务商公布的当周该行业每案报酬，分/家。 |
| `board[].rival_listed` | integer | 上周同行平台在该县该行业新公布的服务案总数，家。第一周为 0。 |
| `board[].recent_orders` | integer | 上周本平台该县该行业的核销总笔数，第一周用交接数据。 |
| `board[].recent_active` | integer | 上周本平台该县该行业有核销的商户总数，家。第一周用交接数据。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `week` | integer | 回单所属周。 |
| `orders` | integer | 本平台四县当周核销总笔数，含未委托的商户。 |
| `active` | integer | 本平台四县当周有核销的商户总数，家。含未委托的商户。 |
| `listed` | integer | 四县当周新接案并上架的商户数，家。 |
| `first` | integer | 当周上架且当周有核销的商户数，家。 |
| `retained` | integer | 当周到期且达到连续三周核销条件的商户数，家。 |
| `listing_cost_fen` | integer | 当周支付的上架奖总额，分。 |
| `first_cost_fen` | integer | 当周支付的首周核销奖总额，分。 |
| `retain_cost_fen` | integer | 当周支付的连续核销奖总额，分。 |
| `coach_cost_fen` | integer | 当周支付的专项导师费总额，分。 |
| `office_cost_fen` | integer | 当周支付的固定项目费，分。 |
| `service_income_fen` | integer | 本平台当周核销形成的服务费应收款，分。两周后到账。 |
| `order_cost_fen` | integer | 本平台当周核销的履约费总额，分。 |
| `cells` | array | 当周服务商与行业明细，16 行，顺序与开盘看板一致。 |
| `cells[].partner_id` | integer | 服务商编号，1 至 8。 |
| `cells[].sector` | string | 行业。餐饮 dining、休闲 leisure。 |
| `cells[].listed` | integer | 当周新接案并上架的商户数，家。 |
| `cells[].existing` | integer | 当周上架商户中的存量商户数，家。 |
| `cells[].first` | integer | 当周上架且当周有核销的商户数，家。 |
| `cells[].first_orders` | integer | 当周上架商户在本平台当周的核销笔数。 |
| `cells[].due` | integer | 两周前上架且上架周有核销、本周到期的商户数，家。 |
| `cells[].retained` | integer | 本周到期商户中连续三周均有核销的商户数，家。 |
| `cells[].pending` | integer | 周末报送的下周待续营商户数，含再次报送，家。 |
| `cells[].pending_existing` | integer | 本行待续营商户中的存量商户数，家。 |
| `cells[].pending_active` | integer | 本行待续营商户中本周在本平台有核销的商户数，家。 |
| `cells[].pending_orders` | integer | 本行待续营商户本周在本平台的核销总笔数。 |
| `cells[].pending_paused` | integer | 本行待续营商户中周末暂停专项运营的商户数，家。 |
| `cells[].followed` | integer | 本周由服务商自行回访的本平台在保服务案商户数，家。仅接受导师辅导的商户不计入。 |
| `cells[].helped` | integer | 本周完成导师续营辅导的商户数，家。完成辅导后仍可能暂停。 |
| `cells[].paused` | integer | 周末暂停专项运营的商户数，家。 |
| `cells[].restored` | integer | 本周经辅导恢复专项运营的商户数，家。 |
| `cells[].managed_active` | integer | 本项目截至当周累计托管商户中，当周在本平台有核销的商户数，家。 |
| `cells[].managed_orders` | integer | 本项目截至当周累计托管商户在本平台的当周核销笔数。 |
| `cells[].listing_cost_fen` | integer | 当周实付上架奖，分。 |
| `cells[].first_cost_fen` | integer | 当周实付首周核销奖，分。 |
| `cells[].retain_cost_fen` | integer | 当周实付连续核销奖，分。按两周前该批上架时的报价结算。 |
| `cells[].coach_cost_fen` | integer | 当周实付专项导师费，分。 |
