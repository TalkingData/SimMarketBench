# 酒店销售工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每天读取一份开盘报表，提交一份操作。传递方法见交付说明。日期是从交接日开始连续编号的整数。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 当日开盘 | Observation | 今日可操作的询单、各入住夜的房态及上一营业日回单。 |

### submitAction · 提交本期动作

**Request body** 一个 Action 对象。

**Request example** 当天无新增安排。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 次日开盘可读。第 24 天后只出具结清结果。 |

**Response example** 交接日的回单字段摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 字段 | 空对象有效。未列出的输入字段不受理。整数不得用小数、字符串或布尔值代替。金额字段的整数精度上限为 9007199254740991。 |
| 询单 | 只能使用登记的项目编号，同一编号当天最多出现一次。间数数组与该团询单等长，每晚不超过当晚询量，至少一晚非零。 |
| 条款 | 0 ≤ 留房费 ≤ 订金 ≤ 房价。询单开始日 ≤ 报价有效期末日 ≤ 最晚签约日。有效期末日 ≤ 名单日 < 首个入住日。 |
| 营业状态 | 有效期已过、订单已关闭或原正式报价仍有效时，新方案不生效。房量不足不做部分承诺。挂牌只变更未过的入住日，已经过去的日期不再更新。 |

## Schemas

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `rates` | object | 否 | 键为入住日字符串 "15" 到 "24"，值为该夜散客价格，正整数元。未填的日期沿用原价。 |
| `offers` | Offer[] | 否 | 按顺序处理的报价清单。未填或空数组表示不发新方案。 |

### Offer

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `id` | string | 是 | 对应询单的项目编号。 |
| `firm` | boolean | 是 | true 正式报价并留房，false 意向报价。 |
| `rooms` | integer[] | 是 | 从首个入住日起逐晚所报间数，非负整数。 |
| `rate` | integer | 是 | 全部所报日期适用的每间夜房价，正整数元。 |
| `until` | integer | 是 | 报价有效期的最后一天，含当天。 |
| `release` | integer | 是 | 名单确认及未用房量释放日。 |
| `deposit` | integer | 是 | 签约时每间夜订金，非负整数元。 |
| `fee` | integer | 是 | 签约后释放每间夜所扣留房费，非负整数元。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round`、`rounds` | integer | 本日序号及总营业日数 24。 |
| `board` | Night[] | 当天及以后可经营的各入住夜。 |
| `inquiries` | Inquiry[] | 采购期内尚未结束的项目。没有项目时为空数组。 |
| `bulletin` | object | 差旅简报 issued 为发布日，index 为抽样指数，常态为 100。交接时提供一期，此后每四天更新。 |
| `receipt` | Receipt | 上一营业日回单。交接日为空对象。 |

### Night

| JSON 字段 | 类型 | 含义 |
| --- | --- | --- |
| `night` | integer | 入住日。 |
| `free`、`quoted`、`signed`、`sold` | integer | 本店该晚可售、正式报价保留、已签待名单、确定入住的间数，合计 500。 |
| `rate`、`peers` | integer / integer[] | 本店与另两家酒店最近已公布的散客价，元。两家酒店的排列顺序固定。 |

### Inquiry

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `id`、`kind` | string | 项目编号与采购方类别。organizer 会务方，exhibitor 参展企业，training 培训团队。 |
| `opened` | integer | 本项目开始接受报价的日期。 |
| `first`、`rooms` | integer / integer[] | 首个入住日，及其后连续各夜的询房量，数组首项对应 first。 |
| `target`、`close` | integer | 买方期望价，元／间夜。最晚签约日含当天。 |
| `held` | Offer / null | 仍有效的本店正式报价，没有则为 null。 |
| `reply` | Reply / null | 最近收到的买方答复，没有则为 null。 |

### Reply

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `status` | string | terms 要求重新协商条件，firm 要求正式报价，counter 提出具体条件。 |
| `rate`、`deposit` | integer | 买方提出的每间夜价格及订金，元。仅在 counter 中提供。 |
| `list_day`、`review_by` | integer | 买方提及的名单日和预计答复日。仅在 counter 中提供，属于商洽信息。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day`、`actions` | integer / Event[] | 回单所属营业日和当日事项，按发生次序登记。 |
| `pickup` | integer[] | 十项对应第 15 到 24 夜，当日新增散客订单的间夜数。 |
| `stayed`、`booked_fen` | integer | 当晚入住间数、按原价确认的全部已住房费（分）。第 15 天以前两项为零。 |
| `cash_fen`、`receivable_fen` | integer | 当日关账时的本店现金余额、尚未到账的房费，单位为分。 |

### Event

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `id`、`status` | string | 项目编号和事项类型。下列附加字段只在相应事项中出现。 |
| `night` | integer | unavailable 表示未能保留全部房量，列出首个缺房日。 |
| `reply` | Reply | reply 收到答复，revise 买方退回正式报价并解除占用。 |
| `offer` | Offer | signed 表示项目已签本店，列出原方案。 |
| `rooms`、`credit_fen`、`fee_fen`、`refund_fen` | integer[] / integer | confirmed 列出名单确认后的逐晚间数、订金抵房费、留房费和退回订金，金额按分。 |

其余事项只有编号和类型。sent 已发意向，held 已正式保留，reviewed 供应商审核完成，binding 旧报价仍生效，closed 不在有效期，released 报价到期解锁，elsewhere 转签别家，expired 项目未签约结束。
