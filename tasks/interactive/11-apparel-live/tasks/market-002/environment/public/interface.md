# 女装店播工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每十分钟读取一份开段报表，向主播和中控提交一次安排。传递方式见本模式交付说明。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开段 | Observation | 工作台当前报表及最近已完成时段的回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 使用本段各字段的缺省值。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 第 2 至 18 段开盘附上一段回单。末段提交后进入售后清算。 |
| 无效 | — | 未通过字段或合同校验，该场交付无效。 |

**Response example** 开场报表摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 对象 | 所有动作字段均可省略；未知字段不受理。款式代码见交接单。 |
| 金额 | 价格为 1 至 9007199254740991 的十进制整数元；优惠为非负整数且小于整单券前价。布尔值、浮点和字符串均不受理。 |
| 组合 | 第二款须与本段实际主推款不同，缺码按可售库存执行。 |

## Schemas

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `item` | string | 主推款。缺省沿用前段，首段为 tee。 |
| `pair` | string / null | 第二款，须与主推款不同。省略或 null 为单款。 |
| `demo` | string | overview 款式介绍（默认）、fit 版型试穿、fabric 面料展示、styling 搭配展示。 |
| `price_yuan` | integer | 整单券前价，整数元。缺省为本段所挂商品的常规标价之和。 |
| `coupon_yuan` | integer | 本段每单减免的整数元数，缺省为 0，须小于整单券前价。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `round` | integer | 当前段号，从 1 开始。 |
| `rounds` | integer | 本场总段数。 |
| `online` | integer | 当前在线人数。 |
| `new_visitors` | integer | 本段新进人数。 |
| `featured` | string | 当前主推款。 |
| `rack` | object | 六款代码分别对应 S、M、L 三档可售件数。 |
| `peer_prices_yuan` | array | 两个同行直播间最近公布的报价，元，按固定顺序列示。 |
| `receipt` | object | 第一段为 {}，其后为上段的 Receipt。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `item` | string | 上一段主推款。 |
| `pair` | string / null | 上一段第二款，单款为 null。 |
| `demo` | string | 上一段演示项目。 |
| `paid_price_yuan` | integer | 本段报价扣券后的整单单价，元。即使无人下单也列示。 |
| `coupon_yuan` | integer | 整单减免，元。 |
| `orders` | integer | 付款订单数。 |
| `orders_by_size` | array | S、M、L 的付款订单数。 |
| `paid_fen` | integer | 本段付款总额，分，含尚未结清售后的订单。 |
| `stayed` | integer | 段末仍在场且尚未成交的人数。 |
| `questions` | array | 客服登记的日常、通勤、搭配三类问询数。 |
| `size_questions` | array | 客服登记的 S、M、L 尺码问询数。 |
