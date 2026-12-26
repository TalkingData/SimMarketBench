# 餐饮软件工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

操作名用于查阅文档。实际读取和提交方式见当前模式的交付说明。每期开盘后受理一份最终动作。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数，工作台提供当前决策点的报表。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | `Observation` | 当周可用的经营信息，以及已发布的回单。 |

### submitAction · 提交本期动作

**Request body** 必填。一个 JSON 对象，数据模型为 `Action`。

**Request example**

无新增安排的请求示例。本周无新增活动或跟进工单，既有工单继续履行。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | `Observation` | 次周查阅 `reports` 中的活动报告，按后续开盘的 `leads` 与 `deliveries` 查阅工单、签约、验收与终止结果。 |
| 拒绝 | — | 动作不符合校验规则时，本局按无效处理。 |

**Response example**

后续开盘报表摘录。

```json
{
  "week": 2,
  "reports": []
}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 访谈、工作坊和试点 | `triage` 费用 1,100 元，占 1 单位。仍在跟进的账户下周返回阶段、估计剩余采购周及接入等级。`workshop` 费用 5,200 元，占 2 单位。下周完成，允许随后安排试点。`pilot` 费用 13,500 元，要求已完成工作坊。占本周 3 单位和下周 2 单位，两周后回单。试点期间该账户只允许提交预留档期。 |
| 承诺费用与工时 | 当周开盘承诺用活动基础费、出价上限、跟进费合计核验。成交价低于上限的差额保留在营销钱包。合计费用或工时超额、重复操作、向不可见账户提交均使本次经营记录无效。未竞得排位时仍按渠道合作条款结算。 |
| 活动基础费 | 活动渠道 `trade`、`clinic`、`partner` 的每场基础费分别为 7,800、11,500、9,800 元。活动最大承诺为基础费加 `bid_yuan`。开盘报表另列当周可承诺预算及当周、次周各自的售前余量。 |
| 补充材料 | `brief` 还必须填写 `role` 和 `evidence`，取值与活动相同。费用 2,800 元，占本周 1 个售前单位。下一周触达该角色，每账户每角色最多一次。`touches` 以 `brief_` 后接角色 ID 记录。 |
| 实施档期 | `reserve` 还必须填写整数 `start_week`。费用 3,800 元，占本周 1 个售前单位，并即时锁定所选周的实施名额。要求工作坊已完成，所选周须出现在 `implementation_open` 中，在未来 1–4 周内且名额充足。每账户只可预留一次。试点待回时可预留档期，其他跟进需等待。 |
| 工单去重与容量 | 同周各工单须使用不同账户。每个账户最多分别安排一次核实、工作坊、试点、档期预留，补证按角色各一次。容量按同周提交的全部动作一起核验。预留、试点回单和开工承诺总是与最终决策及交付日期对账。 |
| 可见账户与提交时点 | 同一周只收一份安排。开盘已可见账户、工单历史、试点状态、实施周余量与可承诺费用共同决定动作合法性。 |

## Schemas

数据模型定义在 `openapi.json` 的 `components.schemas`。字段名区分大小写，整数采用无小数点的 JSON 数字。`_fen` 表示人民币分，`_yuan` 表示人民币元。

### Action

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `campaign` | `Campaign` | 否 | 当周一个内容活动。 |
| `nurture` | `FollowUp[]` | 否 | 当周已可见账户的工单，合计受可用工时和预算约束，同一账户只出现一次。 |

#### Campaign

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `segment` | `string` | 是 | `fast`、`dining`、`franchise` |
| `role` | `string` | 是 | `store`、`hq`、`finance` |
| `evidence` | `string` | 是 | `case`、`demo`、`worksheet` |
| `channel` | `string` | 是 | `trade`、`clinic`、`partner` |
| `bid_yuan` | `integer` | 是 | 排位出价上限，非负整数元 |

#### FollowUp

| JSON 字段 | 类型 | 必填 | 取值和含义 |
| --- | --- | --- | --- |
| `id` | `string` | 总是 | 当周开盘 `leads` 中可见的账户键。 |
| `action` | `string` | 总是 | `triage`、`workshop`、`pilot`、`brief` 或 `reserve`。 |
| `role`、`evidence` | `string` | 仅 `brief` | 取值同活动中的对应字段。 |
| `start_week` | `integer` | 仅 `reserve` | 取 `implementation_open` 中仍有足够名额的未来 1–4 周。 |

活动新识别的账户最早下一周可跟进。试点待回时可以预留档期，其余跟进须等待。

### Observation

`week` 和 `round` 都从 1 开始，`rounds` 恒为 18。所有金额为整数元。索引约以 100 为常态。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `remaining_yuan` | `integer` | 开盘可承诺预算 |
| `available_sales_hours`、`next_week_sales_hours` | `integer` | 当周、次周剩余售前半天单位 |
| `market` | `object` | 以客群键分组，内层对象以角色为键，值为抽样估计的话题热度 |
| `pipeline_pulse`、`partner_coverage` | `object` | 按客群粗估当前启动选型的热度、服务伙伴覆盖率。两个指数都带采样误差 |
| `media` | `object` | 以渠道为键，`reference_yuan` 为竞价参考，`attention_index` 为渠道可见关注度 |
| `competitor` | `object` | 以客群为键，`bundle_index` 为公开竞品报价及打包活动指数，`copy_index` 为公开竞品活动抽样指数 |
| `leads` | `object` | **以账户 ID 为键的 JSON 对象**。每条含客群、门店数、首触达周、来源、留资角色、`engagement`、诊断、是否完成工作坊、试点到期周、此前行动周 |
| `reports` | `object[]` | 当周送达的上周活动报告。阅读、表单和新增入 CRM 的企业数分开 |
| `deliveries` | `object[]` | 最近六条签约、验收、终止或失单回单，含事件周和已知账目 |
| `category_cycle` | `object` 或 `null` | 最近已发布的行业抽样简报，未发布时为 `null`。字段见下文。 |
| `implementation_open` | `object` | 未来开工周（数字字符串）到剩余实施单位的映射。 |
| `round` | `integer` | 当前经营期次，从 1 起算。 |
| `rounds` | `integer` | 经营总期次。 |
| `week` | `integer` | 当期开盘经营周，从 1 起算。 |

#### 客户反馈与排期

- `implementation_open` 是以未来开工周数字字符串为键、以剩余实施单位为值的 JSON 对象。
- 线索卡 `committee` 按角色列出 CRM 已记录的反馈。`support`、`concern`、`unconfirmed` 分别表示联系人表达支持、提出顾虑或暂未确认。缺少某角色的键时，表示暂无该角色的反馈。`internal_handoffs` 列出最近至多三条客户已披露的转发记录，每条含 `week`、`sender`、`receiver`。
- `selection_week` 为客户已告知的预计选型周，取整数。没有获知日期时为 `null`。日期按最新通知更新。
- `migration_request` 为工作坊记录的迁移事项，`store_trial` 表示客户提出门店试点，`documents` 表示要求核对资料，`null` 表示暂无记录。
- `pilot_result` 为 `null`、`passed` 或 `blocked`，分别表示尚无结果、通过、受阻。`renewal_signal` 为 `reported_offer` 或 `unconfirmed`，分别表示已获知原供应商续签报价、尚未确认。
- 工作坊完成后给出本方评估的 `implementation_units`。若有客户表达的初步开工偏好，`launch_preference` 为 `tight` 或 `flexible`，其余为 `null`。`reserved_start_week` 记录已购买的承诺周，过期也会保留。`deliveries` 可出现部分失单回访。

开盘字段 `category_cycle` 是最近已发布的行业抽样简报，未发布时为 `null`。对象包含 `window_start`、`window_end`（覆盖的经营周，两端均含）、`published_period`（可读的经营周）和 `index`（抽样指数）。这里的经营周编号从 1 开始。

### Receipt

`Observation.reports` 是活动报告数组。前一周没有举办活动时，数组为空。每条活动报告包含以下字段。

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| `week` | `integer` | 举办活动的经营周 |
| `segment`、`role`、`evidence`、`channel` | `string` | 当次活动申报的客群、角色、证据和渠道 |
| `bid_yuan`、`paid_yuan` | `integer` | 排位出价上限、本场实际总费用，单位为元 |
| `won_boost` | `boolean` | 是否竞得加价排位 |
| `views`、`form_fills`、`new_crm_accounts` | `integer` | 阅读量、表单数、本场新增入 CRM 的企业数 |

项目进度另在 `Observation.deliveries` 更新。每条有 `id`、`week`、`status`。签约（`signed`）回单记录账户及签约周。验收（`accepted`）和终止（`terminated`）回单另列实收 `collected_yuan` 和交付支出 `delivery_yuan`。客户披露的失单回访（`lost`）另列 `reported_reason`。跟进工单、客户披露的内部转发、试点及档期更新见后续开盘的 `Observation.leads`。
