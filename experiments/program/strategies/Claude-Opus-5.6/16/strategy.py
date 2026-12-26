# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Tuple


# ---------------------------------------------------------------------------
# 城市招商策略
#
# 设计原则：
# 1. 目标是最大化增量净贡献 P = 增量服务费(8/单) - 增量配送费(3/单)
#    - 逐单补贴 - 专项合同款 - 拜访/接入/奖金/驻店/支援/转岗/班次费用。
# 2. 已付专项合同款 90,000 元是沉没成本；新增决策只考虑新增收益。
# 3. 每单基础增量贡献 = 8 - 3 = 5 元 = 500 分（未含补贴）。
# 4. 商家报名毛利 unit_margin_fen 是商家侧收益；平台侧只读用于判断
#    商家经营可持续性（上架/履约倾向），不直接计入平台 P。
# 5. 逐单补贴会直接减少 P；因此报价应尽量低，但需保证签约和履约。
# ---------------------------------------------------------------------------

DISTRICTS = [f"D{i:02d}" for i in range(1, 19)]
CATEGORIES = ["grocery", "fresh", "beverage", "care", "home", "pet"]


def _i(x: Any, default: int = 0) -> int:
    try:
        return int(x)
    except Exception:
        return default


def _mid(band: Any) -> float:
    """区间中点。"""
    if isinstance(band, list) and len(band) == 2:
        return 0.5 * (_i(band[0]) + _i(band[1]))
    return 0.0


def _low(band: Any) -> float:
    if isinstance(band, list) and len(band) >= 1:
        return float(_i(band[0]))
    return 0.0


def _high(band: Any) -> float:
    if isinstance(band, list) and len(band) == 2:
        return float(_i(band[1]))
    return 0.0


class Strategy:
    def __init__(self, obs: Dict[str, Any]) -> None:
        self.round = _i(obs.get("round"), 1)
        self.rounds = _i(obs.get("rounds"), 12)
        self.cash_fen = _i(obs.get("cash_fen"), 0)
        self.avail_fen = _i(obs.get("available_cash_fen"), 0)
        self.held_fen = _i(obs.get("held_fen"), 0)
        self.receivable_fen = _i(obs.get("receivable_fen"), 0)
        self.field_hours = max(0, _i(obs.get("field_hours"), 960))
        self.dispatch_shifts = max(0, _i(obs.get("dispatch_shifts"), 80))
        self.staffing = [_i(x) for x in obs.get("staffing", [320, 320, 320])]
        while len(self.staffing) < 3:
            self.staffing.append(0)
        self.cells = obs.get("cells", [])
        self.merchants = obs.get("merchants", [])
        self.receipt = obs.get("last_receipt", {}) or {}
        self.by_id = {_i(m.get("id")): m for m in self.merchants}
        self.cell_map: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for c in self.cells:
            self.cell_map[(str(c.get("district")), str(c.get("slot")))] = c

    # ------------------------------------------------------------------
    # 基本预测
    # ------------------------------------------------------------------
    def cell_key(self, m: Dict[str, Any]) -> Tuple[str, str]:
        return (str(m.get("district")), str(m.get("slot")))

    def cell(self, m: Dict[str, Any]) -> Dict[str, Any]:
        return self.cell_map.get(self.cell_key(m), {})

    def category_stats(self, m: Dict[str, Any]) -> Dict[str, Any]:
        c = self.cell(m)
        cat = str(m.get("category"))
        for x in c.get("categories", []):
            if str(x.get("category")) == cat:
                return x
        return {}

    def district_index(self, district: str) -> int:
        try:
            n = int(str(district)[1:])
            return max(0, min(2, (n - 1) // 6))
        except Exception:
            return 0

    def merchant_likely_orders(self, m: Dict[str, Any]) -> float:
        """预估招募后该店每周在本平台可产生的送达单量。"""
        cap = max(0, _i(m.get("weekly_capacity")))
        if cap <= 0:
            return 0.0
        # 商家在其他平台的总量区间，反映其整体活跃度；本平台只能分到一部分。
        rival_mid = _mid(m.get("rival_orders_band"))
        reserved_mid = _mid(m.get("reserved_band"))
        last_orders = _i(m.get("last_orders"))
        lifetime = _i(m.get("lifetime_orders"))
        last_listed = _i(m.get("last_listed_units"))
        # 商家各自平台共享周承接上限。活跃商家通常会把一部分给本平台。
        if rival_mid > 0:
            # 估算在其他平台每周总量；本平台可争取约 1/3 左右，但上限受周容量限制。
            demand = 0.40 * rival_mid + 0.12 * reserved_mid
        elif reserved_mid > 0:
            demand = 0.35 * reserved_mid + 2.0
        elif last_orders > 0:
            demand = max(float(last_orders), 0.35 * cap)
        elif last_listed > 0:
            demand = 0.35 * min(cap, last_listed)
        elif lifetime > 0:
            demand = max(3.0, 0.20 * cap)
        else:
            demand = max(2.0, 0.22 * cap)
        # 对手约单越多，本平台越难拿到量。
        demand *= 0.85
        # 门店周容量是硬上限。
        demand = min(demand, float(cap))
        # 分类别/网格供需可能进一步限制；这里用 0.9 的保守系数。
        demand *= 0.90
        return max(0.0, demand)

    def service_value(self, m: Dict[str, Any]) -> float:
        """驻店带来的额外毛利估计（分/周）。"""
        if m.get("status") not in ("onboarding", "active", "dormant"):
            return 0.0
        base = self.merchant_likely_orders(m)
        # 驻店通常能提升上架与履约；这里只按较小幅度估值。
        gain = base * 0.08 * 500.0  # 每单平台增量约 500 分，提升 8%
        return gain

    def per_order_upper_for_negative(self, m: Dict[str, Any]) -> int:
        """若希望该报价本身不直接造成亏损，可接受的最高每单补贴。"""
        # 平台每单净 = 500 - per_order*100；再加上驻店/获客摊销。
        # 报价上限主要受平台每单净贡献限制，这里留出获客/驻店摊销。
        base = 500.0
        orders = self.merchant_likely_orders(m)
        if orders <= 0:
            return 0
        # 获客成本摊销：拜访 8000 + 接入 20000 + 奖金；按 8 周有效生命周期。
        bonus = _i(m.get("requested_bonus_yuan"))
        acquisition = 8000.0 + 20000.0 + bonus * 100.0
        amort = acquisition / max(1.0, orders * 8.0)
        max_per_order = max(0.0, base - amort - 120.0)  # 再留 120 分/单安全边际
        return int(max(0.0, min(max_per_order / 100.0, 4.0)))

    def bonus_offer_for(self, m: Dict[str, Any], per_order: int) -> int:
        """给定每单补贴，给出合理奖金。"""
        req = m.get("requested_bonus_yuan")
        if req is None:
            # 没有意向信息：小额奖金即可，避免浪费。
            return 0
        req_i = max(0, _i(req))
        # 意向奖金是按每单补贴 1 元询价的。如果实际补贴更高，可适当上浮；
        # 如果更低，则按比例压低，但仍给一定诚意。
        if per_order <= 0:
            return 0
        factor = 0.75 + 0.25 * min(2.0, per_order / 1.0)
        b = int(round(req_i * factor))
        # 不超过该商家预计收益的合理比例。
        orders = self.merchant_likely_orders(m)
        max_bonus = int(max(0.0, orders * 8 * 500.0 * 0.15 / 100.0))
        if max_bonus > 0:
            b = min(b, max_bonus)
        return max(0, min(b, 5000))

    def score_merchant(self, m: Dict[str, Any], round_no: int) -> float:
        """可招募性净现值评分。"""
        if m.get("joined") or m.get("status") != "prospect":
            return -1e18
        cap = max(0, _i(m.get("weekly_capacity")))
        if cap <= 0:
            return -1e18
        orders = self.merchant_likely_orders(m)
        if orders <= 0:
            return -1e18
        per = self.per_order_upper_for_negative(m)
        # 报价取保守值但至少 0；如果无法形成正贡献则放弃。
        per = max(0, min(3, per))
        unit = 500.0 - 100.0 * per
        if unit <= 0:
            return -1e18
        bonus = self.bonus_offer_for(m, per)
        acq = 8000.0 + 20000.0 + bonus * 100.0
        # 补贴预留也占用现金，但未实际发生不进入 P；这里用现金机会成本轻扣。
        held = 0.0
        if round_no <= 10:
            held = per * cap * 2 * 100.0
        elif round_no == 11:
            held = per * cap * 100.0
        # 有效周期：签约次周上线，合同基本期4周；第12周后停止新增。
        if round_no <= 10:
            active_weeks = min(4.0, max(1.0, 12.0 - round_no - 1.0))
        elif round_no == 11:
            active_weeks = 1.0
        else:
            active_weeks = 0.0
        if active_weeks <= 0:
            return -1e18
        gross = orders * active_weeks * unit
        npv = gross - acq - 0.02 * held
        if npv <= 0:
            return -1e18
        # 对高毛利、高活跃、明确服务需求给予轻度优先。
        if _i(m.get("unit_margin_fen")) > 0:
            npv += min(2000.0, _i(m.get("unit_margin_fen")) * 0.5)
        if m.get("service_request") not in (None, "none"):
            npv += 1000.0
        if _i(m.get("lifetime_orders")) > 0:
            npv += 300.0
        # 小容量获客成本摊销高，惩罚。
        npv -= 4000.0 / max(1.0, orders)
        return npv

    def _visit_reserve(self, m: Dict[str, Any], per: int, bonus: int) -> Tuple[int, int, int]:
        """返回（现金预留, 工时, 预估跨区支援费）。"""
        wh = max(1, _i(m.get("visit_hours"), 1))
        cap = max(0, _i(m.get("weekly_capacity")))
        if self.round <= 10:
            w = 2
        elif self.round == 11:
            w = 1
        else:
            w = 0
        cash = 8000 + 20000 + max(0, bonus) * 100 + max(0, per) * cap * w * 100
        return cash, wh, 0

    def _support_reserve(self, m: Dict[str, Any], extra_support: bool = False) -> Tuple[int, int, int]:
        """驻店（或同周邀约驻店）的现金预留与工时。"""
        sh = max(1, _i(m.get("support_hours"), 1))
        cost = 10000
        h = sh
        if extra_support:
            h += max(1, _i(m.get("visit_hours"), 1))
            cost += 8000 + 20000
            cap = max(0, _i(m.get("weekly_capacity")))
            w = 2 if self.round <= 10 else (1 if self.round == 11 else 0)
            per = self.per_order_upper_for_negative(m)
            cost += max(0, per) * cap * w * 100
        return cost, h, 0

    def decide(self) -> Dict[str, Any]:
        r = self.round
        if r >= 12:
            return self.decide_last_week()

        action: Dict[str, Any] = {}
        # 现金安全垫：避免把所有现金压在预留上。
        # 预留机动班次与可能的转岗费，避免最大资金校验超限。
        dispatch_reserve = 6000 * max(0, self.dispatch_shifts)
        transfer_reserve = 300 * 960
        budget = max(0, self.avail_fen - 30000 - dispatch_reserve - transfer_reserve)
        district_hours = list(self.staffing)
        total_cap = min(self.field_hours, 960)
        hours_used = [0, 0, 0]
        recruit: List[Dict[str, Any]] = []
        support_ids: List[int] = []
        service_list: List[Dict[str, Any]] = []
        # 预估邀请带来的跨区支援费：动作校验按全签成工时预留，但实际拜访时即发生。
        support_cost_est = 0

        prospects = [m for m in self.merchants if m.get("status") == "prospect" and not m.get("joined")]
        scored = sorted(((self.score_merchant(m, r), m) for m in prospects), key=lambda x: x[0], reverse=True)
        for score, m in scored:
            if score <= 0:
                continue
            mid = _i(m.get("id"))
            di = self.district_index(str(m.get("district")))
            per = max(0, min(3, self.per_order_upper_for_negative(m)))
            bonus = self.bonus_offer_for(m, per)
            cash, vh, _ = self._visit_reserve(m, per, bonus)
            if sum(hours_used) + vh > total_cap:
                continue
            # 每区允许适度支援，但过多会侵蚀利润。
            if hours_used[di] + vh > district_hours[di] + 120:
                continue
            # 跨区支援成本校验。
            over = max(0, hours_used[di] + vh - district_hours[di])
            if support_cost_est + over * 2000 > 50000:
                continue
            if cash > budget:
                continue
            budget -= cash + over * 2000
            support_cost_est += over * 2000
            hours_used[di] += vh
            recruit.append({"merchant": mid, "bonus_yuan": int(bonus), "per_order_yuan": int(per)})
            if len(recruit) >= 30:
                break

        # 驻店服务：只有明确需求、暂停恢复、待上线无单或高预估收益才做。
        support_candidates = []
        for m in self.merchants:
            st = m.get("status")
            if st not in ("onboarding", "active", "dormant"):
                continue
            req = m.get("service_request")
            last = _i(m.get("last_support_week"))
            # 避免对同一店频繁驻店；高价值明确需求可例外。
            if last == r - 1 and req == "none":
                continue
            if last == r - 2 and req == "none":
                continue
            val = self.service_value(m)
            if req in ("assortment", "picking"):
                val += 6000.0
            if st == "dormant":
                val += 4000.0
            if st == "onboarding" and _i(m.get("last_orders")) == 0:
                val += 5000.0
            # 100 元成本 + 工时占用；只有预估价值明显高于成本才做。
            support_candidates.append((val, m))
        support_candidates.sort(key=lambda x: x[0], reverse=True)
        support_cap = 25 if r <= 8 else 15
        for val, m in support_candidates:
            if len(support_ids) + len(service_list) >= support_cap:
                break
            if val <= 3500:
                continue
            mid = _i(m.get("id"))
            di = self.district_index(str(m.get("district")))
            sh = max(1, _i(m.get("support_hours"), 1))
            if sum(hours_used) + sh > total_cap:
                continue
            if hours_used[di] + sh > district_hours[di] + 160:
                continue
            over = max(0, hours_used[di] + sh - district_hours[di])
            cost = 10000 + over * 2000
            if cost > budget:
                continue
            budget -= cost
            support_cost_est += over * 2000
            hours_used[di] += sh
            req = m.get("service_request")
            if req in ("assortment", "picking"):
                service_list.append({"merchant": mid, "kind": req})
            else:
                support_ids.append(mid)

        if recruit:
            action["recruit"] = recruit
        if support_ids:
            action["support"] = support_ids
        if service_list:
            action["service"] = service_list
        dispatch = self.plan_dispatch(recruit)
        if dispatch:
            action["dispatch"] = dispatch
        if r < 12:
            action["staffing"] = self.plan_next_staffing(hours_used)
        return action

    def decide_last_week(self) -> Dict[str, Any]:
        """第12周：不再招募/驻店，仅保留能带来增量回款的配送。"""
        action: Dict[str, Any] = {}
        dispatch = self.plan_dispatch([])
        if dispatch:
            action["dispatch"] = dispatch
        # 第12周 staffing 只做格式校验，不执行；归一化到合计960。
        st = [max(0, _i(x)) for x in self.staffing]
        if len(st) < 3:
            st += [0] * (3 - len(st))
        st = st[:3]
        diff = 960 - sum(st)
        if diff:
            st[max(range(3), key=lambda i: st[i])] += diff
        if min(st) < 0:
            st = [320, 320, 320]
        action["staffing"] = [int(x) for x in st]
        return action

    def plan_next_staffing(self, hours_used: List[int]) -> List[int]:
        """下周排班：按本周实际/预计工时平滑调整，控制转岗费用。"""
        total = 960
        cur = [max(0, _i(x)) for x in self.staffing]
        # 目标按工时使用比例分配；每区保底 80 人时。
        target = [80, 80, 80]
        rem = total - 240
        w = [max(1.0, float(hours_used[i])) for i in range(3)]
        sw = sum(w)
        for i in range(3):
            target[i] += int(rem * w[i] / sw)
        diff = total - sum(target)
        if diff:
            target[max(range(3), key=lambda i: w[i])] += diff
        # 只调整一半，减少转岗费（3元/人时），余量在下周继续。
        out = [int(cur[i] + (target[i] - cur[i]) * 0.5) for i in range(3)]
        diff = total - sum(out)
        if diff:
            out[max(range(3), key=lambda i: w[i])] += diff
        for i in range(3):
            if out[i] < 0:
                out[i] = 0
        diff = total - sum(out)
        if diff:
            out[min(range(3), key=lambda i: out[i])] += diff
        return [int(x) for x in out]

    def plan_dispatch(self, recruit: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按网格供需缺口分配机动班次；每班增加20单能力，成本60元。"""
        if self.dispatch_shifts <= 0:
            return []
        recruit_by_cell: Dict[Tuple[str, str], float] = {}
        for o in recruit:
            m = self.by_id.get(_i(o.get("merchant")))
            if m:
                k = self.cell_key(m)
                recruit_by_cell[k] = recruit_by_cell.get(k, 0.0) + self.merchant_likely_orders(m)
        scores: List[Tuple[float, str, str]] = []
        for c in self.cells:
            d = str(c.get("district"))
            slot = str(c.get("slot"))
            sched = _i(c.get("scheduled_riders"))
            reqs = 0.0
            misses = 0.0
            for x in c.get("categories", []):
                reqs += _i(x.get("requests"))
                misses += _i(x.get("rider_misses"))
            extra = recruit_by_cell.get((d, slot), 0.0)
            # 缺口优先看上周运力不足；没有运力不足时，招募增量也需要运力。
            gap = misses * 0.9 + extra
            if reqs > sched:
                gap = max(gap, reqs - sched)
            # 排班已覆盖且无新增量，则不安排。
            if sched >= reqs + extra + misses:
                gap *= 0.1
            if slot == "night":
                gap *= 1.05
            scores.append((gap, d, slot))
        scores.sort(reverse=True)
        result: List[Dict[str, Any]] = []
        remaining = self.dispatch_shifts
        for gap, d, slot in scores:
            if remaining <= 0:
                break
            # 至少约6单缺口才值得花60元班次费（另加3元/单配送费）。
            if gap < 6.0:
                continue
            shifts = int(math.ceil(min(gap, remaining * 20.0) / 20.0))
            shifts = max(0, min(shifts, remaining))
            if shifts:
                result.append({"district": d, "slot": slot, "shifts": shifts})
                remaining -= shifts
        return result


# ---------------------------------------------------------------------------
# 跨周记忆：从回单学习签约率、单量、驻店效果，供后续轮次校准。
# ---------------------------------------------------------------------------
_MEMORY: Dict[str, Any] = {
    "prev_action": {},
    "rounds": [],
    "recruit_conversion": [],
    "support_effect": [],
    "last_obs_round": 0,
}


def _update_memory(obs: Dict[str, Any]) -> None:
    r = _i(obs.get("round"), 0)
    if _MEMORY.get("last_obs_round") == r:
        return
    _MEMORY["last_obs_round"] = r
    rec = obs.get("last_receipt") or {}
    prev = _MEMORY.get("prev_action") or {}
    if rec and isinstance(rec, dict) and rec.get("week"):
        # 预估签约率：上周邀约数 vs 实际 joined。
        offers = prev.get("recruit") or []
        joined = _i(rec.get("joined"))
        if offers:
            _MEMORY["recruit_conversion"].append((len(offers), joined))
        # 记录每轮关键汇总。
        _MEMORY["rounds"].append({
            "week": _i(rec.get("week")),
            "orders": _i(rec.get("orders")),
            "joined": joined,
            "visits": _i(rec.get("visits")),
            "supported": _i(rec.get("supported")),
        })


def decide(observation: Dict[str, Any]) -> Dict[str, Any]:
    """工作台每周期调用一次。返回当期 Action JSON 对象。"""
    try:
        _update_memory(observation)
        st = Strategy(observation)
        action = st.decide()
        # 清理空字段，降低动作体积。
        clean: Dict[str, Any] = {}
        for k in ("recruit", "support", "service", "dispatch", "staffing"):
            v = action.get(k)
            if k in action and v is not None:
                clean[k] = v
        _MEMORY["prev_action"] = clean
        return clean
    except Exception:
        # 任何异常下保证返回合法动作，避免整市场无效。
        try:
            r = _i(observation.get("round"), 1)
            if r < 12:
                return {"staffing": list(observation.get("staffing", [320, 320, 320]))}
            return {}
        except Exception:
            return {}
