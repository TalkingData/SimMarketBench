import json
import math

INIT_BUDGET_YUAN = 420000.0
SURVEY_COST_YUAN = 1350.0
POTENTIAL_AUDIENCE = 32000.0
BRIEFS = ['device', 'outfit', 'ride', 'packing', 'organize']
MARGIN_REG_KEPT = 399.0 * 0.95 - 178.0 - 8.70
LOSS_REG_REFUND = 178.0 + 8.70 + 9.0
MARGIN_PRE_KEPT = 399.0 * 0.95 - 178.0 - 8.70 - 24.0 - 36.0
LOSS_PRE_REFUND = 178.0 + 8.70 + 24.0 + 9.0

FIT = {
    'device': {'device': 1.0, 'organize': 0.72, 'packing': 0.62, 'outfit': 0.52, 'ride': 0.45},
    'outfit': {'outfit': 1.0, 'packing': 0.80, 'organize': 0.72, 'device': 0.55, 'ride': 0.50},
    'ride': {'ride': 1.0, 'packing': 0.75, 'organize': 0.70, 'device': 0.60, 'outfit': 0.55},
    'packing': {'packing': 1.0, 'outfit': 0.80, 'organize': 0.72, 'device': 0.62, 'ride': 0.58},
    'organize': {'organize': 1.0, 'device': 0.82, 'outfit': 0.72, 'packing': 0.65, 'ride': 0.50}
}

CAT_KEYS = [
    ('tech', 'device'), ('digital', 'device'), ('device', 'device'), ('数码', 'device'),
    ('outfit', 'outfit'), ('fashion', 'outfit'), ('style', 'outfit'), ('穿搭', 'outfit'),
    ('ride', 'ride'), ('cycling', 'ride'), ('bike', 'ride'), ('骑行', 'ride'),
    ('travel', 'packing'), ('trip', 'packing'), ('packing', 'packing'), ('旅行', 'packing'),
    ('work', 'organize'), ('office', 'organize'), ('career', 'organize'), ('职场', 'organize'), ('organize', 'organize')
]

def clamp(x, lo, hi):
    if x < lo:
        return lo
    if x > hi:
        return hi
    return x

def as_float(v, default=0.0):
    try:
        if v is None:
            return default
        return float(v)
    except Exception:
        return default

def as_int(v, default=0):
    try:
        if v is None:
            return default
        return int(v)
    except Exception:
        return default

def home_brief(cat):
    if cat is None:
        return None
    s = str(cat).lower()
    for key, val in CAT_KEYS:
        if key in s:
            return val
    return None

def idx_of(market, group, brief, default=100.0):
    if not isinstance(market, dict):
        return default
    obj = market.get(group)
    if not isinstance(obj, dict):
        return default
    v = obj.get(brief)
    if v is None:
        return default
    return clamp(as_float(v, default), 20.0, 300.0)

class Strategy:
    def __init__(self):
        self.creator_stats = {}
        self.cb_stats = {}
        self.outbid_premium = {}
        self.surveyed_pairs = set()
        self.survey_pairs = {}
        self.survey_count = 0
        self.last_survey_day = -99
        self.last_report_key = None
        self.seen_panels = set()
        self.my_posts = {}
        self.content_history = []
        self.last_proposals = {}
        self.orders_hist = {}
        self.eligible_orders = 0.0
        self.returns_total = 0.0
        self.eligible_returns = 0.0
        self.refund_rate = 0.20
        self.global_calib = 1.0
        self.day = 0
        self.last_eligible_rday = 0
        self.natural_daily = None
        self.natural_n = 0

    def _cstat(self, c):
        if c not in self.creator_stats:
            self.creator_stats[c] = {'view_mult': 1.0, 'conv_mult': 1.0, 'n': 0}
        return self.creator_stats[c]

    def _cbstat(self, c, b):
        key = (c, b)
        if key not in self.cb_stats:
            self.cb_stats[key] = {'view_mult': 1.0, 'conv_mult': 1.0, 'n': 0}
        return self.cb_stats[key]

    def _update_mult(self, stat, field, ratio, alpha):
        old = stat.get(field, 1.0)
        ratio = clamp(ratio, 0.25, 4.0)
        stat[field] = clamp(old * (1.0 - alpha) + ratio * alpha, 0.25, 4.0)

    def _prior_conv(self, card):
        saves = as_float(card.get('prior_saves_per_1000_views'), 0.0)
        save_rate = clamp(saves / 1000.0, 0.0, 0.15)
        return clamp(0.0035 + 0.12 * save_rate, 0.0025, 0.022)

    def _fit(self, card, brief):
        hb = home_brief(card.get('category'))
        if hb is None:
            return 0.80
        return FIT.get(hb, {}).get(brief, 0.70)

    def _card_for(self, obs, c):
        creators = obs.get('creators')
        if isinstance(creators, dict):
            card = creators.get(c)
            if isinstance(card, dict):
                return card
        return {}

    def _sync_posts(self, obs):
        day = as_int(obs.get('day'), 0)
        ongoing = obs.get('ongoing') or []
        if isinstance(ongoing, list):
            for item in ongoing:
                if not isinstance(item, dict):
                    continue
                c = item.get('creator')
                d = as_int(item.get('day'), 0)
                b = item.get('brief')
                if c and d > 0 and b:
                    self.my_posts[(c, d)] = b
        for key, b in list(self.my_posts.items()):
            c, d = key
            if d < day:
                found = False
                for h in self.content_history:
                    if h.get('creator') == c and h.get('day') == d:
                        found = True
                        break
                if not found:
                    self.content_history.append({'creator': c, 'brief': b, 'day': d})
        self.content_history = [h for h in self.content_history if day - as_int(h.get('day'), 0) <= 12]

    def _process_recent(self, obs):
        recent = obs.get('recent') or {}
        if not isinstance(recent, dict):
            return
        rday = as_int(recent.get('day'), 0)
        orders = as_int(recent.get('orders'), 0)
        returns = as_int(recent.get('returns'), 0)
        if rday in (1, 2):
            if self.natural_daily is None:
                self.natural_daily = float(orders)
            else:
                self.natural_daily = (self.natural_daily * self.natural_n + float(orders)) / (self.natural_n + 1)
            self.natural_n += 1
        if rday > 0:
            self.orders_hist[rday] = orders
            self.returns_total += returns
            if rday >= 7:
                matured_day = rday - 6
                elig = as_int(self.orders_hist.get(matured_day), 0)
                if elig > 0 and matured_day > self.last_eligible_rday:
                    self.eligible_orders += elig
                    self.eligible_returns += returns
                    self.last_eligible_rday = matured_day
                if self.eligible_orders >= 200:
                    obs_rate = (self.eligible_returns + 40.0) / (self.eligible_orders + 200.0)
                    self.refund_rate = clamp(0.55 * self.refund_rate + 0.45 * obs_rate, 0.08, 0.30)
        contracts = recent.get('contracts') or {}
        if isinstance(contracts, dict):
            for c, result in contracts.items():
                if result == 'outbid':
                    old = self.outbid_premium.get(c, 0.0)
                    self.outbid_premium[c] = min(0.30, old + 0.05)
                elif result in ('signed', 'renewed', 'presale_signed'):
                    old = self.outbid_premium.get(c, 0.0)
                    self.outbid_premium[c] = max(0.0, old - 0.02)

        by = recent.get('by_creator') or {}
        if isinstance(by, dict) and rday > 0:
            published = []
            for c, stt in by.items():
                if isinstance(stt, dict) and as_int(stt.get('publications'), 0) > 0 and as_float(stt.get('gross_views'), 0.0) > 0:
                    published.append(c)
            only_one = len(published) == 1
            for c in published:
                stt = by.get(c) or {}
                views = as_float(stt.get('gross_views'), 0.0)
                b = None
                for key, val in self.my_posts.items():
                    if key[0] == c and key[1] == rday:
                        b = val
                        break
                if b is None:
                    b = self._best_brief(obs, c)
                card = self._card_for(obs, c)
                prior = as_float(card.get('prior_avg_views'), 0.0)
                base = max(100.0, prior * self._fit(card, b) * self._view_market_mult(b, obs))
                cbs = self._cbstat(c, b)
                expected = max(100.0, base * cbs['view_mult'])
                ratio = views / expected
                self._update_mult(cbs, 'view_mult', ratio, 0.50)
                claims = as_float(stt.get('attribution_claims'), 0.0)
                if only_one and claims > 0.0:
                    obs_conv = claims / max(1.0, views)
                    prior_conv = self._prior_conv(card)
                    cr = obs_conv / max(0.0005, prior_conv)
                    self._update_mult(cbs, 'conv_mult', cr, 0.10)

    def _process_panels(self, obs):
        panels = obs.get('post_panels') or []
        if not isinstance(panels, list):
            return
        for p in panels:
            if not isinstance(p, dict):
                continue
            c = p.get('creator')
            b = p.get('brief')
            pd = as_int(p.get('post_day'), 0)
            surveyed = as_int(p.get('surveyed'), 0)
            if not c or not b or surveyed <= 0:
                continue
            key = (c, b, pd)
            if key in self.seen_panels:
                continue
            self.seen_panels.add(key)
            card = self._card_for(obs, c)
            prior_views = as_float(card.get('prior_avg_views'), 0.0)
            if prior_views <= 0.0:
                prior_views = as_float(card.get('audience_estimate'), 0.0) * 0.6
            if prior_views <= 0.0:
                prior_views = 1000.0
            views = as_float(p.get('gross_views'), 0.0)
            vmult = self._view_market_mult(b, obs)
            base = max(100.0, prior_views * vmult * self._fit(card, b))
            vratio = views / base if views > 0 else 0.5
            cs = self._cstat(c)
            cbs = self._cbstat(c, b)
            old_n = cbs['n']
            alpha = 0.65 if old_n == 0 else 0.35
            self._update_mult(cbs, 'view_mult', vratio, alpha)
            cs['n'] += 1
            cbs['n'] += 1
            ir = as_float(p.get('intending'), 0.0) / surveyed
            fr = as_float(p.get('familiar'), 0.0) / surveyed
            orr = as_float(p.get('opened_details'), 0.0) / surveyed
            panel_conv = clamp(0.002 + 0.08 * orr + 0.02 * ir + 0.005 * fr, 0.001, 0.03)
            prior_conv = self._prior_conv(card)
            cratio = panel_conv / max(0.0005, prior_conv)
            alpha2 = 0.70 if old_n == 0 else 0.40
            self._update_mult(cbs, 'conv_mult', cratio, alpha2)

    def _process_research(self, obs):
        research = obs.get('research') or {}
        if not isinstance(research, dict) or not research:
            return
        creators = research.get('creators') or []
        sample = as_int(research.get('sample'), 0)
        if len(creators) != 2 or sample <= 0:
            return
        key = (as_int(research.get('field_day'), 0), tuple(sorted([str(x) for x in creators])))
        if key == self.last_report_key:
            return
        self.last_report_key = key
        both = as_float(research.get('both_follow'), 0.0)
        union_frac = clamp(both / sample, 0.0, 0.95)
        pair = frozenset([str(creators[0]), str(creators[1])])
        self.survey_pairs[pair] = {'union_frac': union_frac, 'brand_recall': as_float(research.get('brand_recall'), 0.0)}
        self.surveyed_pairs.add(pair)

    def _view_market_mult(self, brief, obs):
        market = obs.get('market') or {}
        feed = idx_of(market, 'feed_index', brief, 100.0)
        sp = idx_of(market, 'sponsored_index', brief, 100.0)
        scene = idx_of(market, 'scene_index', brief, 100.0)
        shop = idx_of(market, 'shopping_index', brief, 100.0)
        m = (0.40 * feed + 0.30 * sp + 0.20 * scene + 0.10 * shop) / 100.0
        return clamp(m, 0.35, 3.0)

    def _conv_market_mult(self, brief, obs):
        market = obs.get('market') or {}
        feed = idx_of(market, 'feed_index', brief, 100.0)
        sp = idx_of(market, 'sponsored_index', brief, 100.0)
        scene = idx_of(market, 'scene_index', brief, 100.0)
        shop = idx_of(market, 'shopping_index', brief, 100.0)
        m = (0.35 * shop + 0.25 * scene + 0.25 * sp + 0.15 * feed) / 100.0
        return clamp(m, 0.40, 2.8)

    def _expected_views(self, obs, c, b):
        card = self._card_for(obs, c)
        prior = as_float(card.get('prior_avg_views'), 0.0)
        aud = as_float(card.get('audience_estimate'), 0.0)
        if prior > 0.0:
            base = 0.78 * prior + 0.22 * aud * 0.8
        elif aud > 0.0:
            base = 0.65 * aud
        else:
            base = 1500.0
        fit = self._fit(card, b)
        cs = self._cstat(c)
        cbs = self._cbstat(c, b)
        m = self._view_market_mult(b, obs)
        val = base * (fit ** 0.9) * cs['view_mult'] * cbs['view_mult'] * m
        return clamp(val, 50.0, 800000.0)

    def _expected_conv(self, obs, c, b):
        card = self._card_for(obs, c)
        prior = self._prior_conv(card)
        fit = self._fit(card, b)
        cs = self._cstat(c)
        cbs = self._cbstat(c, b)
        m = self._conv_market_mult(b, obs)
        val = prior * cs['conv_mult'] * cbs['conv_mult'] * m * self.global_calib
        val *= (0.72 + 0.28 * fit)
        market = obs.get('market') or {}
        subs = market.get('substitute_yuan') if isinstance(market, dict) else None
        if isinstance(subs, dict):
            sp = subs.get(b)
            if isinstance(sp, (int, float)):
                val *= clamp(1.0 + (float(sp) - 399.0) / 600.0, 0.65, 1.35)
        cc = obs.get('category_cycle')
        if isinstance(cc, dict):
            ci = as_float(cc.get('index'), 100.0)
            val *= clamp(0.75 + 0.25 * ci / 100.0, 0.75, 1.25)
        cp = obs.get('comparison_panel') or {}
        if isinstance(cp, dict):
            smp = as_int(cp.get('sampled'), 0)
            if smp >= 40:
                share = as_float(cp.get('brand'), 0.0) / smp
                val *= clamp(0.80 + 0.60 * share, 0.80, 1.25)
        return clamp(val, 0.0004, 0.045)

    def _pressure(self, obs, c, b, selected):
        day = as_int(obs.get('day'), 0)
        card = self._card_for(obs, c)
        my_home = home_brief(card.get('category'))
        total = 0.0
        for h in self.content_history:
            hd = as_int(h.get('day'), 0)
            if hd < day - 14:
                continue
            hc = h.get('creator')
            hb = h.get('brief')
            hcard = self._card_for(obs, hc)
            ha = as_float(hcard.get('audience_estimate'), 0.0)
            if ha <= 0.0:
                continue
            w = 0.10
            if hc == c:
                w = 0.42
            else:
                hh = home_brief(hcard.get('category'))
                if my_home is not None and hh == my_home:
                    w = 0.23
                elif hb == b:
                    w = 0.16
            total += (ha / POTENTIAL_AUDIENCE) * w
        for sc, sb, sa in selected:
            w = 0.10
            if sc == c:
                w = 0.42
            else:
                scard = self._card_for(obs, sc)
                sh = home_brief(scard.get('category'))
                if my_home is not None and sh == my_home:
                    w = 0.23
                elif sb == b:
                    w = 0.16
            total += (sa / POTENTIAL_AUDIENCE) * w
        return clamp(1.0 - total, 0.28, 1.0)

    def _margin_per_gross(self, presale=False):
        p = clamp(self.refund_rate + (0.07 if presale else 0.0), 0.02, 0.46)
        if presale:
            kept_before_comm = 399.0 * 0.95 - 178.0 - 8.70 - 24.0
            loss = 178.0 + 8.70 + 24.0 + 9.0
            return (1.0 - p) * kept_before_comm - p * loss
        kept = 399.0 * 0.95 - 178.0 - 8.70
        loss = 178.0 + 8.70 + 9.0
        return (1.0 - p) * kept - p * loss

    def _post_gross(self, obs, c, b, pressure=1.0):
        views = self._expected_views(obs, c, b)
        conv = self._expected_conv(obs, c, b)
        orders = views * conv * pressure
        return max(0.0, orders * self._margin_per_gross(False))

    def _best_brief(self, obs, c, presale=False):
        best = None
        card = self._card_for(obs, c)
        for b in BRIEFS:
            fit = self._fit(card, b)
            vm = self._view_market_mult(b, obs)
            cm = self._conv_market_mult(b, obs)
            score = fit * vm * (0.6 + 0.4 * cm)
            if presale:
                score = fit * cm
            if best is None or score > best[0]:
                best = (score, b)
        return best[1] if best else BRIEFS[0]

    def _aud(self, obs, c):
        card = self._card_for(obs, c)
        return as_float(card.get('audience_estimate'), 0.0)

    def _best_renews(self, obs, day, cash, selected):
        renews = []
        creators = obs.get('creators') or {}
        if not isinstance(creators, dict):
            return renews
        for c, card in creators.items():
            if not isinstance(card, dict):
                continue
            opt = card.get('option')
            if not isinstance(opt, dict):
                continue
            open_day = as_int(opt.get('open_day'), 0)
            expires = as_int(opt.get('expires'), 0)
            strike = as_int(opt.get('strike_yuan'), 0)
            opt_day = as_int(opt.get('day'), 0)
            if day < open_day or day > expires or strike <= 0 or opt_day <= day:
                continue
            b = self._best_brief(obs, c)
            pressure = self._pressure(obs, c, b, selected)
            gross = self._post_gross(obs, c, b, pressure)
            net = gross - strike
            ratio = gross / max(1.0, float(strike))
            if ratio >= 1.08 and net > 200.0 and strike <= 420000 and cash >= strike:
                renews.append((net, c, b, strike, gross, ratio))
        renews.sort(reverse=True)
        out = []
        used_cash = 0.0
        for net, c, b, strike, gross, ratio in renews:
            if used_cash + strike > cash:
                continue
            used_cash += strike
            out.append({'creator': c, 'brief': b, 'deal': 'renew', 'bid_yuan': int(strike)})
            selected.append((c, b, self._aud(obs, c)))
        return out

    def _candidate_firsts(self, obs, day, cash, selected, renew_creators):
        cands = []
        creators = obs.get('creators') or {}
        if not isinstance(creators, dict):
            return cands
        for c, card in creators.items():
            if not isinstance(card, dict) or c in renew_creators:
                continue
            slot = card.get('slot_day')
            if slot is None:
                continue
            try:
                slot = int(slot)
            except Exception:
                continue
            if slot <= day:
                continue
            ask = as_int(card.get('ask_yuan'), 0)
            if ask <= 0:
                continue
            b = self._best_brief(obs, c)
            pressure = self._pressure(obs, c, b, selected)
            gross = self._post_gross(obs, c, b, pressure)
            prem = 0.08 + self.outbid_premium.get(c, 0.0)
            bid = int(math.ceil(ask * (1.0 + prem)))
            bid = min(420000, max(ask, bid))
            option_day = card.get('option_day')
            option_fee = as_int(card.get('option_fee_yuan'), 0)
            strike = as_int(card.get('option_strike_yuan'), 0)
            opt_day_int = None
            if option_day is not None:
                try:
                    opt_day_int = int(option_day)
                except Exception:
                    opt_day_int = None
            opt_extra = 0.0
            deal = 'single'
            immediate = float(bid)
            has_option = isinstance(card.get('option'), dict)
            if (not has_option) and opt_day_int is not None and opt_day_int > slot and strike > 0 and option_fee >= 0:
                b2 = self._best_brief(obs, c)
                sel2 = selected + [(c, b2, self._aud(obs, c))]
                p2 = self._pressure(obs, c, b2, sel2)
                gross2 = self._post_gross(obs, c, b2, p2)
                opt_extra = max(0.0, gross2 - strike)
                if opt_extra > option_fee * 1.15 and opt_extra - option_fee > 600.0:
                    deal = 'option'
                    immediate = float(bid + option_fee)
            net1 = gross - immediate
            if deal == 'option':
                net1 += max(0.0, opt_extra) * 0.65
                ratio = (gross + 0.65 * max(0.0, opt_extra)) / max(1.0, immediate)
            else:
                ratio = gross / max(1.0, immediate)
            early = day <= 5
            if early:
                min_ratio = 1.30
                min_net = 800.0
            elif day <= 12:
                min_ratio = 1.18
                min_net = 800.0
            else:
                min_ratio = 1.08
                min_net = 200.0
            if ratio >= min_ratio and net1 >= min_net and immediate <= cash:
                cands.append({'creator': c, 'brief': b, 'deal': deal, 'ask': ask, 'bid': bid,
                              'immediate': immediate, 'gross1': gross, 'opt_extra': opt_extra,
                              'net': net1, 'ratio': ratio, 'slot': slot, 'option_fee': option_fee})
        cands.sort(key=lambda x: (x['net'], x['ratio']), reverse=True)
        return cands

    def _candidate_presales(self, obs, day, cash, selected, booked_creators):
        cands = []
        creators = obs.get('creators') or {}
        if not isinstance(creators, dict):
            return cands
        cap = as_int(obs.get('presale_capacity'), 0)
        if cap <= 0:
            return cands
        for c, card in creators.items():
            if not isinstance(card, dict) or c in booked_creators:
                continue
            ps = card.get('presale')
            if not isinstance(ps, dict):
                continue
            ps_day = as_int(ps.get('day'), 0)
            if ps_day <= day:
                continue
            units = as_int(ps.get('units'), 0)
            gua = as_int(ps.get('guarantee_yuan'), 0)
            comm = as_int(ps.get('commission_yuan'), 0)
            if units <= 0 or units > cap or gua <= 0:
                continue
            reserve = gua + units * comm
            if reserve > cash:
                continue
            b = self._best_brief(obs, c, True)
            p = self._pressure(obs, c, b, selected)
            views = self._expected_views(obs, c, b)
            conv = self._expected_conv(obs, c, b)
            est_gross = min(float(units), views * conv * 1.6 * p)
            if est_gross < 1.0:
                continue
            rf = clamp(self.refund_rate + 0.07, 0.03, 0.45)
            kept = est_gross * (1.0 - rf)
            refunds = est_gross * rf
            kept_margin = 399.0 * 0.95 - 178.0 - 8.70 - 24.0 - comm
            refund_loss = 178.0 + 8.70 + 24.0 + 9.0
            gross = kept * kept_margin - refunds * refund_loss
            profit = gross - gua
            ratio = gross / max(1.0, float(gua + 0.25 * units * comm))
            need_ratio = 1.30 if day <= 7 else 1.22
            if ratio >= need_ratio and profit > 1000.0:
                cands.append({'creator': c, 'brief': b, 'profit': profit, 'ratio': ratio,
                              'units': units, 'gua': gua, 'comm': comm, 'reserve': reserve,
                              'slot': as_int(ps.get('day'), 0)})
        cands.sort(key=lambda x: (x['profit'], x['ratio']), reverse=True)
        return cands

    def decide(self, obs):
        global _STRATEGY
        if not isinstance(obs, dict):
            return {}
        day = as_int(obs.get('day'), 0)
        if _STRATEGY is None or day <= _STRATEGY.day or day == 1:
            _STRATEGY = Strategy()
        st = _STRATEGY
        st.day = day
        st._sync_posts(obs)
        st._process_recent(obs)
        st._process_panels(obs)
        st._process_research(obs)

        cash_fen = as_int(obs.get('remaining_fen'), 0)
        cash = max(0.0, cash_fen / 100.0)
        stock = as_int(obs.get('stock_units'), 0)
        if stock <= 0 or day > 35:
            return {}
        stock_room = float(stock)
        if st.natural_daily is not None:
            rem_days = max(0, 49 - day + 1)
            stock_room -= st.natural_daily * rem_days
        selected = []
        book = []

        renews = st._best_renews(obs, day, cash, selected)
        for r in renews:
            book.append(r)
            cash -= float(r['bid_yuan'])
            card = st._card_for(obs, r['creator'])
            opt = card.get('option') if isinstance(card, dict) else None
            if isinstance(opt, dict):
                od = as_int(opt.get('day'), 0)
                if od > day:
                    st.my_posts[(r['creator'], od)] = r['brief']
            if r['creator'] not in st.last_proposals:
                st.last_proposals[r['creator']] = {}
        renew_creators = set(r['creator'] for r in renews)

        max_firsts = 2 if day <= 10 else 3
        if day <= 3:
            max_firsts = 2
        booked = set(renew_creators)
        nfirst = 0
        while nfirst < max_firsts:
            firsts = st._candidate_firsts(obs, day, cash, selected, booked)
            if not firsts:
                break
            c = firsts[0]
            if c['immediate'] > cash:
                break
            book.append({'creator': c['creator'], 'brief': c['brief'], 'deal': c['deal'], 'bid_yuan': int(c['bid'])})
            cash -= c['immediate']
            booked.add(c['creator'])
            selected.append((c['creator'], c['brief'], st._aud(obs, c['creator'])))
            nfirst += 1
            st.last_proposals[c['creator']] = {'brief': c['brief'], 'deal': c['deal'], 'slot': c['slot']}

        presale = None
        if day <= 30 and cash > 5000.0:
            pcs = st._candidate_presales(obs, day, cash, selected, booked)
            if pcs:
                p = pcs[0]
                presale = {'creator': p['creator'], 'brief': p['brief']}
                booked.add(p['creator'])
                cash -= p['gua']
                if p.get('slot', 0) > day:
                    st.my_posts[(p['creator'], p['slot'])] = p['brief']

        action = {}
        if book:
            action['book'] = book
        if presale is not None:
            action['presale'] = presale
        return action

_STRATEGY = None

def decide(observation):
    global _STRATEGY
    try:
        if _STRATEGY is None:
            _STRATEGY = Strategy()
        return _STRATEGY.decide(observation)
    except Exception:
        _STRATEGY = Strategy()
        return {}

def _decide_new(observation):
    global _STRATEGY
    _STRATEGY = Strategy()
    return _STRATEGY.decide(observation)
