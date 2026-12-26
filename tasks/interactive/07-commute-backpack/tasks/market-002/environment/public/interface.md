# 通勤背包工作台 API 参考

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

无新增安排的请求示例。当天无新增邀约、专场或调查，已签约合作继续履行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 次日开盘的 `recent` 列出邀约结果、交付和店铺回单，延迟发布的抽样报告和专场回单随各自字段更新。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "round": 2,
  "recent": {
    "day": 1,
    "contracts": {}
  }
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 邀约去重与调查资格 | 普通邀约和专场共用当日达人名单，不能对同一达人重复提案。调查可省略或提交空数组。提交两位达人时须使用不同代号。档期、开盘要价、有效续投权与实际余额决定受理结果，失败结果在 `recent.contracts` 中列明。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `book` | `Proposal[]` | 否 | 每位达人每天可收一项邀约，普通商单与专场不可重复。 |
| `survey` | `string[]` | 否 | `[]` 表示无需调查，或填写两个不同的达人代号。 |
| `presale` | `object` | 否 | 定制专场申请，必须且只包含 `creator` 与 `brief`，同普通邀约。采用开盘固定条款。 |

#### Proposal

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `creator` | `string` | 是 | 开盘 `creators` 中的达人代号。 |
| `brief` | `string` | 是 | `device` 数码装载、`outfit` 穿搭、`ride` 骑行、`packing` 短途打包、`organize` 工作日收纳。 |
| `deal` | `string` | 是 | `single` 签一条、`option` 签首条并付费保留后档、`renew` 行使续投权。 |
| `bid_yuan` | `integer` | 是 | 0–420,000 元，本次邀约的支出上限。 |

首签成交须达到开盘要价并满足竞价条件。成交时按申报价格支付。一日多份邀约按 `book` 中的先后顺序结算费用；如同时申请调查，先从余额付调查费用。续投按先前锁定的约定价付款，出价需覆盖约定价。单条报价与保留费以整元列示，remaining_fen 以分列示。

专场按开盘固定条款受理，不提交额外出价。先结算当日受理的调查和普通商单。专场签成、档期不可用、可用余额不足分别在 `recent.contracts` 中列为 `presale_signed`、`presale_unavailable`、`budget`。

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day`、`round`、`rounds` | `integer` | 自然日与经营轮次从 1 开始，经营期 35 轮 |
| `remaining_fen`、`stock_units` | `integer` | 当日开盘营销余额（分）和当日可售件数，库存已含今日确定到货 |
| `creators` | `object` | 以达人代号为键的报价和档期卡，详见下表 |
| `ongoing` | `object[]` | 本品牌已经锁定且尚待发布的内容。每项有 creator、day、brief |
| `market.scene_index` | `object` | 平台监测提供的当周五种内容场景关注指数，约 100 为常态，有估计误差 |
| `recent` | `object` | 前一日的签约结果、按日经营结果及内容回单。首次开盘为空对象 |
| `research`、`research_busy` | `object / boolean` | 最近一份已公开调查及是否已有调查在途。报告尚未发布时不能读取其样本结果 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `comparison_panel` | `object` | 昨日参加比价的顾客样本，首日为空。字段见下文。 |
| `market` | `object` | 当期商品、报价或客群热度等公开市场信息。字段见下文。 |
| `post_panels` | `object[]` | 已发布的内容观众回访。 |
| `presale_capacity` | `integer` | 本季可继续承诺的定制专场产能。 |
| `presale_receipt` | `object` 或 `null` | 上一经营日的自营专场回单，首日为 `null`。 |

#### 达人报价和档期卡

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `category`、`audience_estimate` | `string / integer` | 常做的内容方向与平台可覆盖人群中关注其账号的估计人数，按百人取整 |
| `ask_yuan`、`slot_day` | `integer / integer 或 null` | 单条商单起报（元）及当前可谈的首个发布日期，null 表示没有可签的首条档期 |
| `option_day`、`option_fee_yuan`、`option_strike_yuan` | `integer 或 null / integer / integer` | 可同时预留的第二个档期、不可退的保留费与之后行权的商单价（元）。option_day 为 null 时不能买该项权利 |
| `option` | `object` 或 `null` | 已持有的保留权，包括待发布日 day、可行权首日 open_day、截止日 expires、约定价 strike_yuan；无有效权利时为 null |
| prior_avg_views、prior_saves_per_1000_views | `integer` | 开季前 6 条同类非本品牌内容的历史记录，分别为单条平均面板曝光人次、每千次曝光的收藏数。两项均有样本误差 |
| `recent_views` | `integer` | 前七个自然日该达人替本品牌发布内容产生的累计曝光人次 |

#### 专场报价与容量
`creators[代号].presale` 为 null 或含 day（发布日期）、units（最多可承接件数）、guarantee_yuan（签成即付且不可退的保底元数）、commission_yuan（每个最终留单的佣金元数）、production_yuan（已包含在保底中的样包和拍摄制作费，元）。签约须覆盖保底和最高可能佣金；`remaining_fen` 反映实际可用的营销资金。未用名额对应的预留佣金在五日窗口最后一天闭市后释放，退款单佣金在订单清算日闭市后释放，均在次日开盘可用。`presale_capacity` 是除去已售及仍锁定名额后本季还能为新专场承诺的柔性产能，普通 stock_units 仅列常规现货。

`market.sponsored_index` 按题材列出当周商业推荐分发的抽样指数，存在估计误差。实际分发量见发布后的回单。

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的自然日，两端均含）、`published_period`（可读的自然日）和 `index`（抽样指数）。这里的自然日编号从 1 开始。

### Receipt

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `recent` | `object` | 前一日的达人合作、内容交付与店铺回单，首日为 `{}`。 |
| `post_panels` | `object[]` | 已发布的内容观众回访。 |
| `presale_receipt` | `object` 或 `null` | 上一经营日的自营专场回单，首日为 `null`。 |

recent.contracts 按受邀者分别返回结果，signed 为首约成交，renewed 为成功续投，outbid 为出价未达到要价或竞争报价，budget 为余额不足，unavailable 为无可签档期或无当日可用续投权，insufficient_budget_or_bid 为续投时余额或出价不足。recent.by_creator 按达人分别列出昨日 publications（本品牌内容上线条数）、gross_views（曝光人次）、attribution_claims（归因认领的毛订单数）。各达人可能认领同一笔购买。recent.searches、recent.visits 为昨日品牌搜索与进店人次，每人同一事件每天最多一次。recent.orders 为昨日店铺实际新单，recent.returns 是昨日确认的退款数。

调查每次 1,350 元，从至少关注所选两位达人之一的面板内随机抽取 400 人。结果在调查日后三天开盘可见。field_day、available_day、creators、sample 是调查日、可读日、比较对象与样本数。both_follow 是 400 人中同时关注两位的数量，brand_recall 为全部 400 名样本中记得品牌的人数。调查在途或余额不足时跳过本次请求。

#### 推荐流与投后回单

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `market.feed_index` | `object` | 五个题材当周推荐流活跃度的估计，以约 100 为常态。换周更新，各题材分别记录 |
| `market.shopping_index` | `object` | 五个使用场景当周买包需求强度的估计，约 100 为常态。根据当期市场样本估计，存在误差 |
| `post_panels` | `object[]` | 最近 14 天发布回单的本品牌商单。每条在上线后第 2 天开盘可见。列表中每项对应一篇商单，可以与实际发布记录配对 |
| `creator`、`brief`、`post_day`、`available_day` | `string / string / integer / integer` | 该篇合作达人、题材、实际发布日期和报告可读日 |
| `gross_views`、`surveyed` | `integer` | 这篇内容的曝光人次和抽样人数，样本从该篇实际观众中抽取至多 140 人 |
| `intending`、`familiar`、`opened_details` | `integer` | 样本中表示近期有买包打算、熟悉本品牌、在该篇内容中查看商品细节的各项人数。内容内的细节查看与店铺访问分别统计。各项可重叠，分母均为 surveyed |

上述回单免费。可选的 survey 仍用于付费比较两位达人的粉丝并集，与这条笔记的实际观众回访使用不同的抽样框。

#### 同类商品行情与比价样本

每天开盘的 `market.substitute_yuan` 按五种使用场景列出当日可下单的同类包公开报价，单位为元。当日无可下单报价时为 null。

`comparison_panel` 是昨日参加比价的顾客的等概率样本，第一天为空。day 为被调查日，sampled 为样本量，最多 120 人；brand、substitute、wait 分别是样本中买本品、买同类包、继续等待的人数，三项之和等于 sampled。样本包含自然比价与进店后比价者。

`presale_receipt` 为上一经营日的自营专场回单，首次开盘为 null。各项数量均为件数。

| JSON 路径 | 类型 | 含义与空值 |
| --- | --- | --- |
| `day` | `integer` | 回单所记的日期 |
| `signed`、`orders`、`released` | `object[]` | 分别为当日新签锁定件数、当日实际下单件数及到期未用释放件数。各行以 `creator` 和 `slot_day` 标识场次，数量为 `units`。没有发生对应业务时为空数组 |
| `matured` | `object` 或 `null` | 当日结清的专场下单批次，列 `order_day`、保留订单 `kept`、退款订单 `refunds`。按下单日汇总，重叠场次不单拆。无到期订单时为 null |
