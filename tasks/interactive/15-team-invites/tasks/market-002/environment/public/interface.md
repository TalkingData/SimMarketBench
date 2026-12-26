# 团队运营工作台 API 参考

[OpenAPI 3.1](openapi.json)

## Operations

每周读取开盘报表，提交本周活动安排。传递方式见本模式交付说明。

### readOpeningObservation · 读取开盘报表

**Parameters** 无额外参数。

**Responses**

| 结果 | 数据模型 | 说明 |
| --- | --- | --- |
| 开盘 | Observation | 工作台当前报表及最近已完成时段的回单。 |

### submitAction · 提交本期动作

**Request body** 必填，一个 Action 对象。

**Request example** 使用本段各字段的缺省值。

```json
{}
```

**Responses**

| 结果 | 数据模型 | 可见时间与效果 |
| --- | --- | --- |
| 受理 | Receipt | 第 2 至 8 周开盘附上周回单，第八周提交后跟踪至第十二周。 |
| 无效 | — | 未通过字段或合同校验，该场交付无效。 |

**Response example** 开场报表摘录。

```json
{"round":1,"receipt":{}}
```

**Validation**

| 校验项 | 通过条件 |
| --- | --- |
| 格式 | 未知字段、无效编号及错误类型不予受理。整数输入使用 JSON 整数字面量，奖励范围 0 至 9007199254740991 元。 |
| 空间 | 同一空间在全部 batches 中最多出现一次。work 单独按项目和事项检查重复，可与 batches 使用同一项目。 |
| 资金 | 按合同的最大奖金承诺及各项服务费用核对可用资金。空对象为无专项安排。 |

## Schemas

### Action

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| batches | array | 可选的活动批次，默认空数组。 |
| batches[].teams | array | 必填的项目空间 ID 列表，1 至 480，可为空。 |
| batches[].audience | string | staff 内部成员（默认）、guest 外部协作者、all 两类联系人。 |
| batches[].trigger | string | join 当周加入（默认）、joint 当周加入且完成共同工作。 |
| batches[].reward_yuan | integer | 每名达标者的奖金，整数元，默认 0。 |
| batches[].workshop | boolean | 是否为批内每个空间预约当周辅导，默认 false。 |
| work | array | 可选，默认空数组。每行依次为项目 ID、事项、成员编号。handoff 指定项目内 1–5 号内部成员之一接手，review 为项目内 6–8 号外部成员之一开放评审。只可填写该项目实际存在的相应成员，每项目每种事项每周至多一次。 |

### Observation

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| round、rounds | integer | 经营周序和经营总周数。 |
| cash_fen | integer | 可用于下单的资金，单位分。 |
| competitor_offer | boolean | 替代工具本周是否公开提供推广权益。 |
| teams | array | 每行依次为项目 ID、通讯录人数、交付周、累计加入人数、上周内部活跃人数、上周外部活跃人数、上周新加入人数、参与共同工作人数、连续共同工作周数、已签约标志（0/1）、通讯录内外部协作者总数。 |
| projects | array | 480 个项目的 Project 记录，按项目 ID 与 teams 对应。 |
| receipt | object | 首周为空对象，随后为上一周汇总回单。 |

### Project

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| id、kind、due | integer、string、integer | 项目 ID、项目类型和交付周。 |
| file、version、stage | string、integer、string | 文件名、当前版本和办理状态。stage 取值为待接手、待评审、退回在途、待重新接手或已交付。 |
| author、editor、reviewer | integer、integer、integer 或 null | 原作者、初始接手人和初始外部评审对接人的项目内编号。reviewer 为 null 表示无需外部评审。 |
| members | array | 该项目的联系人记录，逐行格式见下表。 |
| history | array | 交接前的历史，每行依次为周、成员编号、操作、文件名或指派对象编号。 |
| events | array | 活动以来的累计流水，每行依次为周、办理或收件成员编号、事项、文件版本、来源成员编号。登记“沿用原工具”后，本期不再购买本方席位，teams 中本方已签约标志仍为 0。项目可继续操作并按约计费。 |
| edited、complete | boolean | 当前是否已修订、项目是否已交付。 |
| review_access | array | 已获评审权限的外部成员编号。 |
| seats | integer | 已签约内部席位数。 |
| ledger | array | 三列依次为累计席位净回款、服务费、奖励，单位分。 |

**members 成员记录**

每行共八个非负整数，列号从 0 开始。首周交接时仅负责人已加入且活跃。

| 列号 | 含义 |
| --- | --- |
| 0 | 项目内成员编号。0 为负责人，1–5 为其余内部成员，6–8 为外部成员。 |
| 1 | 是否已加入，1 为是，0 为否。 |
| 2 | 上周是否活跃，1 为是，0 为否。 |
| 3 | 上周在本平台有共同工作的同伴人数。 |
| 4 | 活动前处理同类文件的次数。 |
| 5、6 | 本周、下周排期余量。内部成员按个人列示，1 为有可用时段，0 为无。外部成员列示所在机构公布的共享评审名额，尚未扣除本周申请。 |
| 7 | 外部评审机构编号。内部成员为 0，外部成员为正整数。不同项目中相同机构编号对应同一份排期。 |

### Receipt

| JSON 字段 | 类型 | 含义与空值 |
| --- | --- | --- |
| completed_projects | integer | 累计完成交付的项目数。 |
| messages | integer | 实发消息数。 |
| joins | integer | 新加入人数，含自行加入。 |
| joint_people | integer | 当周与其他人共同工作的人数。 |
| repeat_teams | integer | 已连续至少两周共同工作的空间数。 |
| contracts | integer | 当周新签项目数。 |
| seats | integer | 当周成交内部席位数。 |
| rewards_fen | integer | 实际奖金，分。 |
| service_fen | integer | 邀请消息、辅导、接手与评审安排费用合计，分。 |
| income_fen | integer | 席位净回款，分。 |
