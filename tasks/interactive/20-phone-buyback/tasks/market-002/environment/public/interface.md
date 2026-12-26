# 回收业务工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每天读取一份开盘报表，提交一份收机安排。传递方式见交付说明。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 当天可用资金、名额、行情及已发布的回单。 |

### submitAction · 提交本期动作

**Request body** 当天的 Action 对象。

**Request example** 空对象表示当天不新增推广、预核验和报价。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Observation | 提交时不返回经营数据，下一天开盘报表的 receipt 字段附上本日 Receipt。第 28 天后直接进入结清。 |
| 无效 | — | 字段、报价或资金校验失败，当场交付无效。 |

**Response example** 首日开盘摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 字段 | 各对象仅使用所列字段。各入口独立，省略该行等同空对象。 |
| 金额与数量 | 非负整数，单个输入和每档实付均不超过 9,007,199,254,740,991。布尔值不表示整数。 |
| 当日授权 | 六行的推广预算合计加全部申请预核验份数乘 9 元，不超过 `available_yuan`。实际位置、报告和预约按合同处理。 |

## Schemas

### Action

下列六个键也规定报表六行的固定顺序。编号从 0 开始。后缀 1 表示常用款，2 表示高配款。

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `desk1`、`desk2` | Instruction | 否 | 0、1，换新柜台。 |
| `visit1`、`visit2` | Instruction | 否 | 2、3，上门。 |
| `mail1`、`mail2` | Instruction | 否 | 4、5，寄送。 |

### Instruction

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `budget` | integer | 否 | 当日推广预算，元。默认 0。 |
| `checks` | integer | 否 | 当日申请预核验份数，默认 0。 |
| `limit` | integer | 否 | 该行所有价表合计的当日预约上限。省略表示不另限数量。 |
| `direct` | integer[3] 或 null | 否 | 基础价表。依次填保底、A 档加价、B 档加价，均为元。缺省或 null 不报价。 |
| `clear`、`review`、`missing` | integer[3] 或 null | 否 | 给前日预核验报告为未见异常、需复核、资料不足且仍可联系者的价表。各自缺省沿用当日 direct，显式 null 不向该组报价。 |

三项均为零的价表不接单。各价表仅适用于当日新预约。未报价不撤销既有合同，推广和预核验仍按申请执行。

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`、`rounds` | integer | 当日序号 1–28、总经营天数 28。 |
| `available_yuan` | integer | 当日可授权额，取整到元。 |
| `held_fen`、`receivable_fen`、`remitted_fen` | integer | 当前冻结款、未到账净应收、累计已到账净款，分。 |
| `stock` | integer[6] | 按六行顺序列已收购待出货台数。 |
| `inspection_slots` | integer[3] | 明天、后天、大后天可用的终检名额。 |
| `wholesale` | integer[2][3] | 常用款、高配款各一行，各行按 A、B、C 档列每台参考转售价，元。 |
| `remittance_days` | integer[3] | 今日起连续三天常规出货各自的到账天数。 |
| `channels` | object | 六个入口型号键各对应一份 Channel。 |
| `receipt` | Receipt | 上一日回单。首日为空对象。 |

### Channel

| JSON 字段 | 类型 | 含义 |
| --- | --- | --- |
| `contact_yuan`、`positions` | integer | 每个推广位置单价（元）、当日供应总量。 |
| `peer_yuan` | integer[2][3] | 两家同行最近公开价，每行按 A、B、C 档列实付总额，元。 |

### Receipt

金额字段以标记的单位为准，数组列号从 0 开始。未注明累计的列均为当日发生额。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day` | integer | 回单所属经营日。 |
| `panel` | integer[6][15] | 六行推广、预核验和预约回单。 |
| `panel[i][0..3]` | integer | 依次为推广获配数、当日新联系去重人数、同意预核验数、完成报告数。 |
| `panel[i][4]` | integer | 首选本店的申请数。 |
| `panel[i][5..7]` | integer | 依次为未见异常、需复核、资料不足的报告份数。 |
| `panel[i][8..10]` | integer | 同一报告顺序，各组次日仍可联系人数。 |
| `panel[i][11..14]` | integer | 含转入在内的受理数、因本行上限、终检排满、可用现金不足未受理数。 |
| `flow` | integer[6][13] | 六行业务流水。依次为实检 A 台数、B 台数、C 台数、异价待本人确认新增数、拒绝退回数、已收购台数、已付收机款（元）、交接及实检费（元）、已出货台数、转售毛额（元）、出货中复核有额外折价事项台数、收尾合同出货台数、实检设备对应的初始估价合计（元）。 |
| `lots` | integer[][16] | 有发生额的受理批次。每行前三项为原预约日、入口型号编号、报价组编号（0 基础、1 未见异常、2 需复核、3 资料不足）。其后 13 项依次与 flow 相同。无发生额为空数组。 |
| `spent_fen` | object | 本项目累计支出，分。fixed 固定合同，promotion 推广，checks 预核验，intake 交接与终检，returned 退回，purchase 收机，shipping 出货。未出现的费用为零。服务费已从下游货款中扣除。 |
