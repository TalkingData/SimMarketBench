"""Weekly allocation of invitations, store service, field time and rider shifts.

All monetary values in the optimizer are yuan.  The feasibility ledger uses
integer yuan (including the entire possible subsidy liability).
"""
from math import log, log1p, exp, sqrt, erf, ceil
from operator import mul
from heapq import heappush, heappop


def clip(x, lo, hi):
    return lo if x < lo else hi if x > hi else x


def avg(xs, default=0.):
    return sum(xs)/len(xs) if xs else default


def sd(xs, default=0.):
    n = len(xs)
    if n < 2:
        return default
    a = sum(xs)/n
    return sqrt(sum((x-a)**2 for x in xs)/(n-1))


def mid(b):
    return (b[0]+b[1])*.5


def cdf(x):
    return .5+.5*erf(.7071067811865475*x)


def logistic(x):
    return 1/(1+exp(-clip(x,-35.,35.)))


def loss(x, s):
    """Normal first-order loss function E[(x+noise)+]."""
    if x >= 3.7*s:
        return x
    if x <= -3.7*s:
        return 0.
    z = x/s
    return x*cdf(z) + .39894228*s*exp(-.5*z*z)


class Fit:
    """Small, regularized least squares with coefficient-specific priors."""
    def __init__(self, prior, strength):
        n = len(prior)
        self.n = n
        self.a = [[0.]*n for i in range(n)]
        self.b = [0.]*n
        self.prior = list(prior)
        self.coef = list(prior)
        for i, p in enumerate(prior):
            v = strength[i] if type(strength) in (list,tuple) else strength
            self.a[i][i] = v
            self.b[i] = v*p

    def put(self, x, y, weight=1.):
        a, b = self.a, self.b
        for i, xi in enumerate(x):
            if xi:
                u = xi*weight
                b[i] += u*y
                row = a[i]
                for j in range(i+1):
                    row[j] += u*x[j]

    def solve(self):
        n = self.n
        a = [r[:] for r in self.a]
        b = self.b[:]
        for i in range(n):
            row = a[i]
            d = 1./max(row[i],1.e-10)
            for k in range(i+1,n):
                r = a[k]
                f = r[i]*d
                b[k] -= f*b[i]
                for j in range(i+1,k+1):
                    r[j] -= f*a[j][i]
        for i in range(n-1,-1,-1):
            b[i] /= max(a[i][i],1.e-10)
            for j in range(i):
                b[j] -= b[i]*a[i][j]
        self.coef = b
        return b

    def __call__(self,x):
        return sum(map(mul,self.coef,x))


class Info:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Store:
    def __init__(self,m,t):
        self.i = m['id']
        self.t = t
        self.c = t.c
        self.zone = t.c.zone
        self.u = m['weekly_capacity']
        self.vh = m['visit_hours']
        self.sh = m['support_hours']
        self.margin = .01*m['unit_margin_fen']
        self.rv = []
        self.res = []
        self.quotes = []
        self.bids = []
        self.sold = []
        self.start = -20
        self.sub = 0
        self.sv = 0.
        self.served = 0.
        self.sv0 = 0.
        self.signed = False
        self.fail = 0
        self.last = None
        self.rows = []
        self.lag = 0
        self.age = 0
        self.own = 0.
        self.z = 0.
        self.qual = 0.
        self.history = []

    def observe(self, m, w):
        self.m = m
        self.joined = m['joined']
        self.status = m['status']
        self.dorm = self.status=='dormant'
        self.on = m['activation_week']
        self.until = m['contract_until']
        self.active = self.joined and not self.dorm and w>=self.on
        self.req = m['service_request']
        self.match = self.req in ('assortment','picking')
        self.q = m['requested_bonus_yuan']
        if self.q is not None:
            self.quotes.append((w,self.q))
        self.r = self.resnow = self.rival = None
        if m['reserved_band'] is not None:
            self.r = self.resnow = min(1.,mid(m['reserved_band'])/max(self.u,1))
            self.res.append((w,self.r,self.joined))
        if m['rival_orders_band'] is not None:
            self.rival = min(1.,mid(m['rival_orders_band'])/max(self.u,1))
            self.rv.append((w,self.rival,self.start+1<w and self.joined))
        self.age = w-self.start
        self.p = self.sub if 0<self.age<=2 else 0
        self.served = self.sv
        self.sv = 0.
        self.bid = None
        self.perf = m['last_own_profit_fen']*.01/max(1,self.u)


def new_models(g):
    # Informative defaults are replaced, across stores, by the actual listing,
    # launch, conversion, retention and service outcomes in this market.
    g.listfit = Fit([.35,.57,.032,-.028,.012,.015,-.012,.0, .057,.0, .10,.08,.05,.036,.0,.0],
                    [3,2,6,3,6,5,8,7, 10,12, 4,5,6,7,7,7])
    g.lagfit = Fit([.59,.04,-.04,.0,.025,.15,.12,.0], [12,20,4,14,25,9,12,12])
    g.dormfit = Fit([.07,-.025,-.035,-.012,.11,-.03,-.016,-.015,.0,.0],
                    [22,32,16,25,10,25,30,23,36,24])
    g.exitfit = Fit([.13,-.04,-.04,-.02,.22,-.05,-.035,-.018,.0,.0],
                    [14,25,14,15,7,18,16,19,21,21])
    g.rsvfit = Fit([.42,.48,-.025,0.,0.,0.,0.,0.], [3,3,8,10,12,9,8,9])
    g.scorefit = Fit([1.,0.,0.,0.,0.,0.], [10,8,16,12,14,14])
    g.signup = []
    g.recover = [1.,10.]
    g.early = [1.,4.]
    g.rschange = [0.,12.]


def lagx(s,p,sv):
    return [1.,s.z,s.free-.55,s.logu,min(4,p)-1., float(sv>0),float(sv>1.),s.qual]


def riskx(s,profit,sv,prev,late=0.):
    return [1.,s.z,clip(profit-.32,-.65,.95),s.free-.55,float(profit<=.001),
            float(sv>0),float(sv>1),min(1.,prev),s.logu,late]


def listx(s, avail, p, sv, prev, early, age):
    # Effects measured as a share of weekly capacity.  Service is separated
    # into ordinary, matched and lagged components.
    a = avail-.55
    return [1.,a,s.z,s.riv-.55,s.logu,s.qual,float(s.resnow is None),float(s.match),
            min(4,p),min(4,p)*a,float(sv>0),float(sv>1.),min(1.,prev),max(0.,prev-1.),
            float(early), min(1.,(age-2)*.25)]


def result_week(g,obs):
    """Join last week's decision to this opening's realized records."""
    w = g.w
    for t in g.types:
        t.n = 0
        t.extra = 0
        t.matched = 0
    for m in obs['merchants']:
        s = g.ms[m['id']]
        t = s.t
        l = m['last_listed_units']
        if l>0:
            t.n += 1
            t.extra += l
            t.matched += int(s.sv>1.)
        if w>1:
            if s.bid is not None:
                b = s.bid
                b.ok = m['joined']
                s.bids.append(b)
                g.signup.append(b)
                if b.ok:
                    s.signed = True
                    s.start = w-1
                    s.sub = b.p
                    s.sv0 = s.sv
                    s.lag = m['activation_week']-s.start
                    s.fail = 0
                    g.lagfit.put(lagx(s,b.p,s.sv),float(s.lag<=1))
                else:
                    s.fail += 1
                    s.sv = 0.
            if s.joined:
                valid = s.active or (s.dorm and s.sv>0)
                if s.dorm and not s.sv:
                    g.recover[0] += int(l>0)
                    g.recover[1] += 1
                if not s.dorm and not s.active and s.sv:
                    g.early[0] += int(l>0)
                    g.early[1] += 1
                if (valid or l>0) and s.u:
                    x = listx(s,s.avail,s.p,s.sv,s.served,s.on==w-1,s.age)
                    y = min(l/s.u,1.)
                    g.listfit.put(x,y,1. if s.resnow is not None else .59)
                    s.rows.append((x,y,1. if s.resnow is not None else .6))
                    s.sold.append((w-1,l,m['last_orders'],s.sv))
                    prof = m['last_own_profit_fen']*.01/max(s.u,1)
                    rx = riskx(s,prof,s.sv,s.served,float(s.age>4))
                    if s.until<=w-1 or not m['joined']:
                        g.exitfit.put(rx,float(not m['joined']))
                    if m['joined']:
                        g.dormfit.put(rx,float(m['status']=='dormant'))
                    if l>=4:
                        t.merchant_sales.append((s,l,m['last_orders'],s.sv,s.p,s.z))
                if s.age==1 and m['reserved_band'] and s.res:
                    before = [r for a,r,j in s.res if not j]
                    if before:
                        g.rschange[0] += clip(mid(m['reserved_band'])/max(1,s.u)-avg(before),-.5,.5)
                        g.rschange[1] += 1
        s.observe(m,w)
    for model in (g.listfit,g.lagfit,g.dormfit,g.exitfit):
        model.solve()


def setup(obs):
    g = Info(ms={},cells=[],types=[],cs={},ts={},w=0,oldstaff=None)
    for d in obs['cells']:
        key = (d['district'],d['slot'])
        c = Info(key=key,zone=(int(key[0][1:])-1)//6,types=[],stores=[],history=[],rd=[],q=[])
        g.cs[key] = c
        g.cells.append(c)
        for item in d['categories']:
            k = item['category']
            t = Info(c=c,key=k,stores=[],history=[],base=[],merchant_sales=[])
            c.types.append(t)
            g.types.append(t)
            g.ts[key+(k,)] = t
    for m in obs['merchants']:
        t = g.ts[m['district'],m['slot'],m['category']]
        s = Store(m,t)
        t.stores.append(s)
        t.c.stores.append(s)
        g.ms[s.i] = s
    g.stores = list(g.ms.values())
    g.max_job = max((s.sh+s.vh for s in g.stores),default=0)
    g.cap = max(1.,avg([s.u for s in g.stores]))
    margins = [s.margin for s in g.stores]
    m0 = avg(margins)
    dev = max(.18,sd(margins))
    for s in g.stores:
        s.z = clip((s.margin-m0)/dev,-2.,2.)
        s.logu = clip(log((s.u+1)/(g.cap+1)),-1.7,1.7)
    new_models(g)
    return g


def quote_features(s):
    return [1.,s.logu,s.z,s.r0-.5,s.riv-.5,s.vlog,s.slog,float(s.c.key[1]=='night'),
            float(s.resnow is None),float(s.rival is None),s.logu**2,
            float(s.t.key=='fresh'),float(s.t.key=='grocery'),float(s.t.key=='care'),
            float(s.t.key=='beverage'),float(s.t.key=='pet')]


def estimates(g):
    """Free capacity and asking price. Fit in ratios/logs for scale invariance."""
    stores = g.stores
    w = g.w
    if w==1:
        g.mu_rv = avg([s.rival for s in stores if s.rival is not None],.51)
        g.mu_rs = avg([s.r for s in stores if s.r is not None],.39)
        g.vmean = avg([s.vh for s in stores],1)
        g.smean = avg([s.sh for s in stores],1)
        g.rsvfit.b[0] = g.mu_rs*3
        g.qscale = 0.
    mrv, mrs = g.mu_rv,g.mu_rs
    for s in stores:
        s.vlog = clip(log(s.vh/g.vmean),-1.2,1.2)
        s.slog = clip(log(s.sh/g.smean),-1.2,1.2)
        s.riv = avg([a[1] for a in s.rv if not a[2]],mrv)
        if s.rival is not None and not s.joined:
            s.riv = .57*s.riv+.43*s.rival
        if s.joined and not s.rv:
            s.riv = mrv
        x = [1.,s.riv-mrv,s.z,s.logu,float(s.joined),
             float(s.rival is None),s.vlog,s.slog]
        s.rx = x
        if s.r is not None:
            g.rsvfit.put(x,s.r,1./sqrt(len(s.res)))
    g.rsvfit.solve()
    for s in stores:
        r0 = clip(g.rsvfit(s.rx),.01,.98)
        if s.res:
            a = b = 0.
            for i,r,j in s.res:
                wt = (.89**(w-i))*(1 if j==s.joined else .6)
                a += wt*r
                b += wt
            r0 = (a+.33*r0)/(b+.33)
        s.r0 = r0
        s.avail = clip(1.-(s.r if s.r is not None else r0),0.,1.)
        s.free = clip(1.-r0-(0. if s.joined else g.rschange[0]/g.rschange[1]),.025,.99)
        if s.resnow is None and s.rows:
            s.free = max(s.free,.93*avg([v for x,v,b in s.rows]))
        s.qx = quote_features(s)
    qs = [s.q for s in stores if s.q is not None]
    old = g.qscale
    g.qscale = max(12.,avg(qs,old or max(150.,g.cap*2.)))
    if w==1:
        g.qpad = max(16.,g.qscale*.18)
        g.qbase = g.qscale
    pad = g.qpad
    qnow = g.qscale
    qfit = Fit([0.,.51,-.06,.2,.20,.0,.0,0.,0.,0.,.0]+[0.]*5,
               [1.,2.,6.,2.,2.,5.,5.,5.,8.,8.,5.]+[6.]*5)
    vals = []
    for s in stores:
        if s.quotes:
            xx = s.qx
            y = log((pad+(s.q if s.q is not None else avg([b for i,b in s.quotes])))/(pad+qnow))
            wt = 1. if s.q is not None else .45
            qfit.put(xx,clip(y,-1.9,1.9),wt)
            vals.append((s,xx,y,wt))
    qfit.solve()
    err = [clip(y-qfit(x),-1.4,1.4) for s,x,y,r in vals if r==1.]
    g.qerr = clip(sqrt((sum(e*e for e in err)+1.25)/(len(err)+5)),.075,.82)
    spread = []
    for s in stores:
        if len(s.quotes)>1:
            i,y = s.quotes[-1]
            j,z = s.quotes[-2]
            spread.append(clip(log((pad+y)/(pad+z)),-.8,.8)**2)
    g.qvar = clip(sqrt((sum(spread)+.36)/(len(spread)+8)*.63),.045,.46)
    for s in stores:
        lp = clip(qfit(s.qx),-2.,1.9)
        qmean = max(0.,(pad+qnow)*exp(lp)-pad)
        r = g.qerr
        if s.q is not None:
            s.ask = s.q
            r = 0.
        elif s.quotes:
            i,y = s.quotes[-1]
            y = .55*y+.45*avg([b for i,b in s.quotes[-4:]])
            r = min(g.qerr,g.qvar*(1.18+.11*(w-i)))
            a = min(.54,.055+.55*(r/g.qerr)**2)
            s.ask = y*(1-a)+a*qmean
        else:
            s.ask = qmean
            r = min(.81,sqrt(r*r+.09**2))
        s.unc = r*(s.ask+pad)
        s.qual = clip((qmean-s.ask)/((qmean+pad)*max(.2,g.qerr)),-1.65,1.65)
        if not s.res and not s.rv and s.quotes:
            # A cheap quote relative to observable peers is a weak spare-capacity signal.
            s.free = clip(s.free+.05*s.qual,.04,.98)
        s.own = 0.
        if s.rows:
            a = b = 0.
            for x,v,wt in s.rows:
                b = .79*b+wt
                a = .79*a+wt*clip(v-g.listfit(x),-.46,.46)
            s.own = a/(.73+b)
    # A band is an upper bound on supply unless observations prove otherwise.
    excess = [max(.0, y-x[1]-.55) for s in stores for x,y,wt in s.rows if wt==1.]
    g.over = min(.38,(.17+sum(excess)*2.45)/(6+len(excess)))
    g.missingrv = avg([s.free for s in stores],.55)
    g.sdlist = clip(sqrt((sum((y-g.listfit(x)-s.own)**2 for s in stores for x,y,k in s.rows)+.48)/
                         (sum(len(s.rows) for s in stores)+19)),.056,.28)
    g.gainp = clip(g.listfit.coef[8],0.,.175)
    g.gainp2 = clip(g.listfit.coef[9],-.22,.22)
    g.fade = clip(g.listfit.coef[12],-.03,.18)
    g.match_fade = clip(g.fade+g.listfit.coef[13],0.,.26)
    g.boost = clip(g.listfit.coef[10],0.,.27)
    g.match_boost = clip(g.listfit.coef[10]+g.listfit.coef[11],0.,.46)


def listed(g,s,avail,p,sv,prev,early,age):
    if not s.u:
        return 0.
    top = clip(avail+g.over+(.035 if s.resnow is None else 0.),.0,1.)
    f = g.listfit(listx(s,avail,0,0,0,early,age))+s.own
    add = clip(g.gainp+(avail-.55)*g.gainp2,.0,.18)*min(p,3.5)
    if sv:
        add += g.match_boost if sv>1 else g.boost
    if prev:
        add += g.match_fade if prev>1 else g.fade
    return s.u*clip(f+add,.0,top)


def market_data(g,obs):
    """Recover actual stock when censored by a stockout, and measure whether
    incumbent plans and the shared rider ceilings were in fact binding."""
    w = g.w
    if w==1:
        g.stockstat = [13.,13.,0.]
        g.riderstat = [8.,8.]
        g.stockerr = []
    for d in obs['cells']:
        c = g.cs[d['district'],d['slot']]
        c.rd.append(d['scheduled_riders'])
        c.rcap = d['scheduled_riders']
        c.actual = d['rider_capacity']
        if w==1:
            c.prev0 = c.actual
        c.last = c.lastf = 0
        for v in d['categories']:
            t = g.ts[c.key+(v['category'],)]
            r = v['requests']
            f = v['delivered']+v['rider_misses']
            o = v['stockouts']
            b = v['scheduled_stock']
            bp = (t.base[-1] if t.base else (f if o else max(b,f)))
            h = Info(r=r,f=f,b=bp,l=t.extra,n=t.n,sv=t.matched,done=v['delivered'],out=o)
            t.history.append(h)
            t.base.append(b)
            c.last += h.done
            c.lastf += f
            if w>1 and o>0 and bp>0:
                # With no lost sales one observes only a lower bound on supply.
                g.stockstat[0] += clip((f-t.extra)/bp,0.,1.5)
                g.stockstat[1] += 1.
                g.stockstat[2] += min(.65,abs(f-bp-t.extra)/bp)
            if w>1 and t.merchant_sales:
                util = min(1.,v['delivered']/max(1,f if o else bp+t.extra))
                for s,l,q,sv,p,z in t.merchant_sales:
                    if util>.1:
                        g.scorefit.put([util,util*(1-util),util*z,util*min(p,3),util*float(sv>0),util*float(sv>1)],q/l)
            t.merchant_sales.clear()
        if c.lastf>c.last and c.actual>0:
            g.riderstat[0] += clip(c.last/c.actual,.5,1.25)
            g.riderstat[1] += 1.
    g.scorefit.solve()
    g.sadj = clip(g.stockstat[0]/g.stockstat[1],.65,1.20)
    g.serr = g.stockstat[2]/g.stockstat[1]
    g.radj = clip(g.riderstat[0]/g.riderstat[1],.70,1.10)
    g.outfrac = sum(t.history[-1].out for t in g.types)/max(1,sum(t.history[-1].r for t in g.types))
    if w==1:
        g.initial_out = g.outfrac
        g.dsize = max(1.,avg([t.history[0].r for t in g.types]))
    for t in g.types:
        t.bmean = .72*avg(t.base)+.28*avg(t.base[-3:])
        opening = t.history[0]
        prior_weight = (.35 if opening.out else .20) / w
        t.bmean += prior_weight*(opening.b-t.bmean)
        dr = avg([h.r for h in t.history[:2]])
        ref = max(.065*g.dsize,6.,.80*dr+.2*t.bmean)
        t.ref = ref
        t.pad = max(2.,.032*ref)
        t.scale = max(5.,.65*ref+.35*t.bmean)
        prev = None
        for i,h in enumerate(t.history):
            h.x = log1p(h.l/t.scale)
            h.v = log1p(.25*h.n)
            h.m = .25*h.sv
            h.inv = log((h.b+.25*ref)/(t.bmean+.25*ref)) if i or h.out else 0.
            h.y = log((h.r+t.pad)/(ref+t.pad))
            h.lag = (.55*prev.x+.45*prev.v) if prev else 0.
            h.gap = min(.78, max(0.,min(prev.l, prev.f-prev.b)/ref)) if prev else 0.
            h.vec = [h.x,h.v,h.inv,h.m,h.lag,h.gap]
            prev = h


def variation_fit(g):
    # Within-product changes remove the enormous permanent market-size effects.
    # Net out common week shocks and use only the pre-decision demand residual
    # as a control for selection of temporarily hot markets.
    w = g.w
    scarce = clip((.105-g.initial_out)*8,0.,1.)
    f = Fit([.125+.065*scarce,.126+.055*scarce,.12,.018,.055,.073,-.49],
            [1.9,1.4,2.2,4.2,3.4,3.3,3.1])
    for i in range(1,w):
        rows = []
        tot = [0.]*7
        dy = 0.
        for t in g.types:
            h0 = t.history[i-1]
            h = t.history[i]
            x = [a-b for a,b in zip(h.vec,h0.vec)]
            if i==1 and h0.out==0:
                x[2] = 0.
            dev = 0.
            if i>=2:
                dev = h0.y - avg([p.y for p in t.history[max(0,i-4):i-1]])
                dev -= .16*(h0.x-t.history[i-2].x)+.12*(h0.v-t.history[i-2].v)
            x.append(clip(dev,-.75,.75))
            y = clip(h.y-h0.y,-.78,.78)
            for j,k in enumerate(x):
                tot[j] += k
            dy += y
            rows.append((x,y))
        y0 = dy/max(1,len(rows))
        mu = [k/max(1,len(rows)) for k in tot]
        for x,y in rows:
            f.put([a-b for a,b in zip(x,mu)],y-y0)
    a,b,c,d,e,h,j = f.solve()
    g.elastic = clip(a,0.,.78)
    g.variety = clip(b,0.,.85)
    g.stock_el = clip(c,-.07,.90)
    g.svc_el = clip(d,-.055,.44)
    g.echo = clip(e,-.065,.40)
    g.echo_gap = clip(h,-.04,.42)
    g.revert = clip(-j,.12,.83)
    # Stay cautious about demand created by assortment until new stores have
    # supplied enough data to estimate it in this market.
    exposure = sum(h.x*h.x+h.v*h.v for t in g.types for h in t.history[1:])
    g.lift_confidence = .67+.33*exposure/(4.+exposure)
    g.coef = f.coef
    g.elasticity = [g.elastic,g.variety,g.stock_el,g.svc_el,g.echo,g.echo_gap]
    dvols = []
    svols = []
    moves = [0.]*w
    for t in g.types:
        t.adj = ya = [h.y - sum(a*b for a,b in zip(g.elasticity,h.vec)) for h in t.history]
        t.jump = jumps = [clip(y-x,-.7,.7) for x,y in zip(ya,ya[1:])]
        dvols.extend(jumps)
        for i,k in enumerate(jumps):
            moves[i+1] += k/len(g.types)
        t.bsdev = [clip((x-y)/(t.bmean+.13*t.ref),-.7,.7) for x,y in zip(t.base,t.base[1:])]
        svols.extend(t.bsdev)
    g.moves = moves
    v = sum((x-avg(moves[1:]))**2 for x in dvols)
    g.vol = clip(sqrt((v*.58+.14**2*45)/(len(dvols)+45)),.045,.39)
    g.svol = clip(sqrt((sum(x*x for x in svols)*.54+.113**2*40)/(len(svols)+40)),.019,.34)
    rv = [clip((x-y)/max(1.,.5*(x+y)),-.5,.5) for c in g.cells for x,y in zip([c.prev0]+c.rd,c.rd)]
    g.rvol = clip(sqrt((sum(x*x for x in rv)*.52+.093**2*22)/(len(rv)+22)),.022,.30)
    g.trend = clip(.57*avg(moves[1:])+.43*avg(moves[-3:]),-.055,.058)


def forecast(g):
    w = g.w
    n = w-1
    peers = {}
    for t in g.types:
        peers.setdefault((t.c.key[1],t.key),[]).append(t.ref)
    peers = {key:avg(values) for key,values in peers.items()}
    for c in g.cells:
        expected = sum(peers[c.key[1],t.key] for t in c.types)
        relative_size = sum(t.ref for t in c.types)/max(1.,expected)
        rm = [.6*c.prev0]+c.rd
        c.r0 = c.rcap*g.radj
        c.r1 = g.radj*(.68*(sum(rm)/(len(c.rd)+.6))+.32*avg(c.rd[-2:]))
        c.r2 = .23*c.r1+.77*g.radj*avg(c.rd)
        c.rsd = sqrt((5*(c.r1*g.rvol)**2+len(c.rd)*sd([c.prev0]+c.rd)**2)/(5+len(c.rd)))
        for t in c.types:
            t.b0 = t.base[-1]*g.sadj
            t.b1 = (.76*t.bmean+.24*t.base[-1])*g.sadj
            t.b2 = t.bmean*g.sadj
            yd = t.adj[-1]
            ema = sum(a*.70**(n-i) for i,a in enumerate(t.adj))/sum(.70**i for i in range(w))
            # Use the cross-market trend as well as each product's own history.
            drift = g.trend
            residual = clip(yd-ema,-.38,.38)
            prior_demand = peers[c.key[1],t.key]*relative_size
            prior_level = log((prior_demand+t.pad)/(t.ref+t.pad))
            shrinkage = max(0.,.12-.035*n)
            ema += shrinkage*clip(prior_level-ema,-.55,.55)
            last = ema+residual*(1.-g.revert)
            yn = last + drift*.57
            y1 = .53*yn+.47*ema+drift*.84
            y2 = .76*ema+.24*avg(t.adj)+drift*1.43
            prev = t.history[-1]
            gap = clip(min(prev.l,prev.f-prev.b)/t.ref,0.,.78)
            bch = log((t.base[-1]+.25*t.ref)/(t.bmean+.25*t.ref))
            yn += g.stock_el*bch+g.echo*(.55*prev.x+.45*prev.v)+g.echo_gap*gap
            y1 += .14*g.stock_el*bch
            def level(y):
                return max(0.,(t.ref+t.pad)*exp(clip(y,-4.,2.7))-t.pad)
            t.d0,t.d1,t.d2 = level(yn),level(y1),level(y2)
            t.vd = sqrt((8*g.vol**2+.53*sum(x*x for x in t.jump))/(8+n))
            t.vb = sqrt((8*g.svol**2+.54*sum(x*x for x in t.bsdev))/(8+n))
            # Use a little extra dispersion for persistent, idiosyncratic drift.
            t.s0 = max(2.2,t.vd*t.d0*.98,.62*sqrt(t.d0))
            t.s1 = max(2.8,t.vd*t.d1*1.08,.74*sqrt(t.d1))
            t.s2 = max(3.,t.vd*t.d2*1.19,.75*sqrt(t.d2))


def demand_models(g,obs):
    market_data(g,obs)
    variation_fit(g)
    forecast(g)


def acceptance(bonus, p, ask, uncertainty, capacity, pad, trade, noise, spread):
    gap = bonus + (p-1)*trade*capacity - ask + .52
    width = sqrt(uncertainty**2 + (noise*(ask+pad))**2 +
                 (((p-1)*capacity)*spread)**2 + .32)
    return cdf(gap/width)


def learn_prices(g):
    if g.w == 1:
        trades = ((.05,.04),(.24,.15),(.43,.23),(.64,.27),(.87,.18),
                  (1.14,.09),(1.48,.03),(1.85,.01))
        errors = ((.003,.58),(.066,.29),(.225,.13))
        g.price_grid = [(t,n,wt*wn) for t,wt in trades for n,wn in errors]
        g.price_weights = [v for _,_,v in g.price_grid]
        g.price_seen = 0
    for b in g.signup[g.price_seen:]:
        weights = []
        for (trade,noise,prior),weight in zip(g.price_grid,g.price_weights):
            prob = acceptance(b.bonus,b.p,b.ask,b.unc,b.capacity,g.qpad,trade,noise,.085)
            likelihood = .035+.93*(prob if b.ok else (1-prob))
            weights.append((weight+.001*prior)*likelihood**(.86 if b.unc==0 else .48))
        total = sum(weights)
        g.price_weights = [weight/total for weight in weights]
    g.price_seen = len(g.signup)
    g.trade = sum(w*t for (t,_,_),w in zip(g.price_grid,g.price_weights))
    g.trade_sd = sqrt(sum(w*(t-g.trade)**2 for (t,_,_),w in zip(g.price_grid,g.price_weights))+.075**2)
    g.noise = []
    for noise in (.003,.066,.225):
        weight = sum(w for (_,n,_),w in zip(g.price_grid,g.price_weights) if n==noise)
        if weight>.008:
            g.noise.append((noise,weight))


def offer_prices(g,s,p,vis_hours):
    ask,unc = s.ask,s.unc
    if s.fail and s.q is None:
        failures = [b.bonus + (b.p-1)*g.trade*s.u for b in s.bids if not b.ok]
        if failures:
            ask = max(ask,.48*ask+.52*max(failures)+.15*unc)
    center = ask-(p-1)*g.trade*s.u
    noise_sd = sum(noise*wt for noise,wt in g.noise)
    spread = sqrt(unc**2 + (noise_sd*(ask+g.qpad))**2 + ((p-1)*g.trade_sd*s.u)**2)
    levels = (0.,.70,1.35,2.04) if spread>8 else (0.,.69,1.75)
    bonuses = {max(0,int(round(center+k*spread))) for k in levels}
    if center <= 1.33*spread:
        bonuses.add(0)
    if s.q is not None and p==1:
        bonuses.add(s.q)
    if all(b > g.cash for b in bonuses):
        return []
    possible = []
    for bonus in sorted(bonuses):
        reserve = 280+bonus+p*s.u*min(2,g.n-1)
        if reserve>g.cash or bonus>9007199254740991:
            continue
        pr = 0.
        for noise,weight in g.noise:
            pr += weight*acceptance(bonus,p,ask,unc,s.u,g.qpad,g.trade,noise,g.trade_sd)
        pr *= max(.71,1.-.08*s.fail)
        if pr>.13:
            possible.append(Info(p=p,bonus=bonus,ask=ask,unc=unc,capacity=s.u,
                                 reserve=reserve,pr=min(.994,pr),hours=vis_hours))
    return possible


def fill(t,d,units,stores):
    """Orders with enough stock, before applying shared rider capacity."""
    lift = t.elastic[d]*log1p(max(0.,units)/t.scale) + t.variety[d]*log1p(.25*max(0.,stores))
    demand = t.demand[d]*exp(min(.79,lift))
    stock = max(0.,t.stock[d]+units)
    return clip(demand-loss(demand-stock,t.sigma[d]),0.,min(stock,demand))


def rider_value(g,c,d,orders):
    """Value a cell's fillable orders with limited paid surge capacity."""
    overflow = loss(orders-c.rider[d],c.sigma[d])
    if g.flex[d]:
        beyond = loss(orders-c.rider[d]-g.flex_room,c.sigma[d])
        return 5.*(orders-overflow)+g.flex[d]*(overflow-beyond)
    return 5.*(orders-overflow)


def create_forecast(g):
    n = g.n
    for c in g.cells:
        c.rider = [c.r0]+[c.r1 if d<=2 else c.r2 for d in range(1,n)]
        c.total = [0.]*n
        c.sigma = [0.]*n
        c.err = [0.]*n
        c.version = 0
        for t in c.types:
            t.stock = [t.b0]+[t.b1 if d<=2 else t.b2 for d in range(1,n)]
            t.demand = [t.d0]+[t.d1 if d<=2 else t.d2 for d in range(1,n)]
            t.sigma = []
            t.elastic = []
            t.variety = []
            t.units = [0.]*n
            t.listings = [0.]*n
            t.supply = [0.]*n
            t.subsidized_stock = 0.
            t.sell = []
            for d,(stock,dem) in enumerate(zip(t.stock,t.demand)):
                sb = (max(.018,.72*g.serr) if d==0 else t.vb*.85)*stock
                sdemand = (t.s0 if d==0 else t.s1 if d<=2 else t.s2)
                t.sigma.append(sqrt(sb*sb+sdemand*sdemand))
                follow = 0. if d==0 else .35 if d==1 else .63
                t.elastic.append(g.lift_confidence*(g.elastic+follow*(.55*g.echo+.38*g.echo_gap)))
                t.variety.append(g.lift_confidence*(g.variety+follow*.45*g.echo))
                prior_units = min(.35*stock,t.extra*.68)
                ratio = dem/max(1.,stock+prior_units)
                t.sell.append(clip(ratio,.02,1.))
        for d in range(n):
            expected = sum(min(t.demand[d],t.stock[d]) for t in c.types)
            rider_share = clip(c.rider[d]/max(1.,expected),.11,1.)
            for t in c.types:
                t.sell[d] *= rider_share
    for s in g.stores:
        s.path_cache = {}
        if s.joined and s.u:
            s.base_profile,s.base_sub = store_profile(g,s,s.sub,0.,False)
            t = s.t
            for d,l,a in s.base_profile:
                t.units[d] += l
                t.listings[d] += a
                if d==0:
                    t.subsidized_stock += l*s.p
    for c in g.cells:
        for t in c.types:
            for d in range(n):
                units,stores = t.units[d],t.listings[d]
                f = t.supply[d] = fill(t,d,units,stores)
                c.total[d] += f
                stock = t.stock[d]+units
                use_demand = cdf((stock-t.demand[d])/t.sigma[d])
                ds = f*(t.vd*.77)*use_demand
                ss = (t.stock[d]*(max(.022,g.serr) if d==0 else t.vb*.77)+units*.11)*(1-use_demand)
                c.err[d] += ds*ds+ss*ss
        for d in range(n):
            rs = 0. if d==0 else c.rsd*.82
            c.sigma[d] = sqrt(c.err[d]+(.035*c.total[d])**2+rs*rs+2.4**2)
    g.flex_room = min(24,g.shifts)*20.
    g.flex = []
    for d in range(n):
        use = sum(loss(c.total[d]-c.rider[d],c.sigma[d]) for c in g.cells)
        capacity = max(1,20*g.shifts)
        g.flex.append(2.*clip((1.06-use/capacity)/.59,0.,1.) if g.shifts else 0.)
    g.discount = [.986**d for d in range(n)]


def store_profile(g,s,subsidy,service,recruit):
    """Expected units and open stores by week, conditional on the action."""
    w = g.w
    if recruit:
        quick = clip(g.lagfit(lagx(s,subsidy,service)),.05,.99)
        launch = {1:quick,2:1.-quick}
        active = asleep = 0.
        until = w+4
        first_age = 0
    else:
        launch = {max(0,s.on-w):1.} if not (s.active or s.dorm) else {}
        active = float(s.active or (s.dorm and service>0))
        asleep = float(s.dorm and not service)
        until = s.until
        first_age = s.age
    ordinary_return = clip(g.recover[0]/g.recover[1],.016,.45)
    result = []
    payments = 0.
    for d in range(g.n):
        active += launch.get(d,0.)
        returning = asleep*ordinary_return
        active += returning
        asleep -= returning
        age = first_age+d
        if active<.0005:
            continue
        p = subsidy if 0<age<=2 else 0
        sv = service if d==0 else 0.
        prev = (service if d==1 else (s.served if d==0 and not recruit else 0.))
        key = (d,p,sv,prev)
        cached = s.path_cache.get(key)
        if cached is None:
            available = s.avail if d==0 else s.free
            early = age<=2
            units = listed(g,s,available,p,sv,prev,early,age)
            sale = s.t.sell[d]
            if s.sold and not recruit and d<=3:
                recent = [(q+2*sale)/(l+2) for week,l,q,serv in s.sold[-3:] if l>=5]
                if recent:
                    blend = .57-.11*d
                    sale = clip((1-blend)*sale+blend*avg(recent),0.,1.)
            sale = clip(g.scorefit([sale,sale*(1-sale),sale*s.z,sale*min(p,3),
                                   sale*float(sv>0),sale*float(sv>1.)]),0.,1.)
            pro = (units*((s.margin+p)*sale-.4)-(2.5 if units else 0.))/max(1,s.u)
            x = riskx(s,pro,sv,prev,float(age>4))
            dormant = clip(g.dormfit(x),.008,.68)
            leave = clip(g.exitfit(x),.017,.80) if w+d>=until else 0.
            s.path_cache[key] = (units,sale,dormant,leave)
        else:
            units,sale,dormant,leave = cached
        if units>0:
            result.append((d,units*active,active*min(1.,units/5.)))
            payments += p*units*active*sale
        newly_asleep = active*dormant
        active = (active-newly_asleep)*(1.-leave)
        asleep = (asleep+newly_asleep)*(1.-min(.93,leave*1.35))
    return result,payments


def net_profile(base,other):
    old = {d:(l,a) for d,l,a in base}
    new = {d:(l,a) for d,l,a in other}
    delta = []
    for d in sorted(old.keys() | new.keys()):
        l0,a0 = old.get(d,(0.,0.))
        l1,a1 = new.get(d,(0.,0.))
        if abs(l1-l0) + abs(a1-a0) > .0001:
            delta.append((d,l1-l0,a1-a0))
    return delta


def gain(g,t,profile):
    c = t.c
    value = 0.
    for d,units,n in profile:
        before = c.total[d]
        add = fill(t,d,t.units[d]+units,t.listings[d]+n)-t.supply[d]
        value += g.discount[d]*(rider_value(g,c,d,before+add)-rider_value(g,c,d,before))
    return value


def add_profile(t,profile,probability):
    c = t.c
    for d,units,stores in profile:
        t.units[d] += units*probability
        t.listings[d] += stores*probability
        new = fill(t,d,t.units[d],t.listings[d])
        c.total[d] += new-t.supply[d]
        t.supply[d] = new
    c.version += 1


def field_choices(g,s):
    if not s.u:
        return []
    choices = []
    sv = 1.45 if s.match else 1.
    if s.joined:
        if s.sh<=g.hours and g.cash>=100:
            profile,sub = store_profile(g,s,s.sub,sv,False)
            delta = net_profile(s.base_profile,profile)
            if delta:
                choices.append(Info(recruit=False,s=s,service=sv,profile=delta,
                                    cost=100.+max(0.,sub-s.base_sub),hours=s.sh,reserve=100,pr=1.))
        return choices
    if g.n<=1 or s.vh>g.hours or g.cash<280 or (s.u*(g.n-1)<28 and g.variety<.10):
        return choices
    # Several subsidy rates let the market reveal the price of substituting
    # per-order incentives for an upfront bonus.  Each rate has one supply path.
    high = min(7,max(3,2+int(s.ask/max(1.,s.u*max(.35,g.trade)))))
    rates = sorted({0,1,2,3,high,max(2,high-2)})
    services = (0.,sv) if g.n>=3 and s.vh+s.sh<=g.hours else (0.,)
    for service in services:
        hours = s.vh+(s.sh if service else 0)
        for p in rates:
            prices = offer_prices(g,s,p,hours)
            if not prices:
                continue
            profile,sub = store_profile(g,s,p,service,True)
            if profile:
                choices.append(Info(recruit=True,s=s,service=service,profile=profile,
                                    cost=200.+sub+(100. if service else 0.),hours=hours,
                                    prices=prices))
    return choices


def choose_field(g,action):
    wallet = max(0,g.cash-min(g.shifts*60,g.cash//8))
    hours = g.hours
    used = [0,0,0]
    nodes = []
    sequence = 0
    selected = set()
    pool = []
    tier = [-1,-1,-1]
    potential = [0.,0.,0.]

    def choose(node):
        s = node.s
        z = s.zone
        if node.hours>hours:
            return None
        borrowing = max(0,used[z]+node.hours-g.staff[z])-max(0,used[z]-g.staff[z])
        cross = 20*borrowing
        if node.recruit and node.version==s.c.version:
            benefit = node.value
        else:
            benefit = gain(g,s.t,node.profile)
            node.version,node.value = s.c.version,benefit
        if not node.recruit:
            charge = node.reserve+cross
            value = benefit-node.cost-cross
            return (value,charge,None) if value>0 and charge<=wallet else None
        best = None
        cash_price = 0. if wallet>120000 else .018*max(0.,1.-wallet/120000)
        for b in node.prices:
            charge = b.reserve+cross+(100 if node.service else 0)
            if charge>wallet:
                continue
            value = b.pr*(benefit-node.cost-b.bonus)-80.-cross-cash_price*charge
            if s.fail:
                value -= min(35,8*s.fail)
            if value>0 and (best is None or value>best[0]):
                best = (value,charge,b)
        return best

    def push(node):
        nonlocal sequence
        best = choose(node)
        if best is not None:
            value,charge,offer = best
            sequence += 1
            priority = value/(node.hours+1.)**.64
            heappush(pool,(-priority,sequence,node,best,node.s.c.version,tier[node.s.zone]))

    for s in g.stores:
        for node in field_choices(g,s):
            node.version = -1
            node.value = 0.
            nodes.append(node)
            push(node)
    while pool and hours>0 and wallet>=80:
        key,order,node,best,version,zone_tier = heappop(pool)
        s = node.s
        zone = s.zone
        if s.i in selected:
            continue
        value,charge,b = best
        if version!=s.c.version or zone_tier!=tier[zone] or charge>wallet or node.hours>hours:
            push(node)
            continue
        selected.add(s.i)
        hours -= node.hours
        used[zone] += node.hours
        if used[zone]>=g.staff[zone]-g.max_job:
            tier[zone] = used[zone]
        wallet -= charge
        g.remaining -= charge
        pr = 1.
        if b is not None:
            pr = b.pr
            offer = {'merchant':s.i,'bonus_yuan':b.bonus,'per_order_yuan':b.p}
            action.setdefault('recruit',[]).append(offer)
            s.bid = b
        if node.service:
            if s.match:
                action.setdefault('service',[]).append({'merchant':s.i,'kind':s.req})
            else:
                action.setdefault('support',[]).append(s.i)
            s.sv = node.service
        add_profile(s.t,node.profile,pr)
        if b is None and s.p and node.profile and node.profile[0][0]==0:
            s.t.subsidized_stock += node.profile[0][1]*s.p
    for s in g.stores:
        if s.bid is not None:
            potential[s.zone] += s.vh*(1.-s.bid.pr)
    remaining = {}
    for node in nodes:
        s = node.s
        if s.i in selected:
            continue
        value = node.value-node.cost
        if node.recruit:
            value -= min(b.bonus for b in node.prices)+80.
        if value>0 and (s.i not in remaining or value>remaining[s.i][0]):
            remaining[s.i] = (value,node)
    g.next_field = (used,potential,list(remaining.values()))


def choose_dispatch(g,action):
    heap = []
    counts = [0]*len(g.cells)
    for c in g.cells:
        # Additional deliveries are apportioned across the currently listed
        # stock, including any subsidized orders under existing contracts.
        paid = sum(t.supply[0]*max(0.,t.subsidized_stock)/max(1.,t.stock[0]+t.units[0])
                   for t in c.types)
        c.order_margin = 5.-paid/max(1.,c.total[0])

    def value(c,k):
        q = c.total[0]-c.rider[0]-20*k
        return c.order_margin*(loss(q,c.sigma[0])-loss(q-20.,c.sigma[0]))-60.

    for i,c in enumerate(g.cells):
        v = value(c,0)
        if v>0:
            heappush(heap,(-v,i))
    available = min(g.shifts,g.remaining//60)
    for _ in range(available):
        if not heap:
            break
        _,i = heappop(heap)
        counts[i] += 1
        g.remaining -= 60
        v = value(g.cells[i],counts[i])
        if v>0:
            heappush(heap,(-v,i))
    for c,k in zip(g.cells,counts):
        if k:
            action.setdefault('dispatch',[]).append({'district':c.key[0],'slot':c.key[1],'shifts':k})


def choose_staffing(g,action):
    if g.n<=2 or g.hours!=960:
        return
    used,unsuccessful,options = g.next_field
    loads = unsuccessful[:]
    slots = max(0,960-int(sum(loads)))
    for value,node in sorted(options,key=lambda item:item[0]/(item[1].hours+1.)**.64,reverse=True):
        if slots<=0:
            break
        if value>.75*node.hours+25.:
            scale = .77 if node.recruit else .65
            loads[node.s.zone] += min(slots,node.hours)*scale
            slots -= node.hours
    goals = [min(960,int(1.00*loads[z]+.11*used[z]+37.)) for z in range(3)]
    staff = g.staff[:]
    for z in sorted(range(3),key=lambda z:goals[z]-staff[z],reverse=True):
        deficit = goals[z]-staff[z]
        if deficit<20:
            continue
        for source in sorted(range(3),key=lambda a:staff[a]-goals[a],reverse=True):
            if source==z:
                continue
            move = min(deficit,staff[source]-goals[source],g.remaining//3,160)
            if move>=16:
                staff[source] -= move
                staff[z] += move
                g.remaining -= 3*move
                deficit -= move
    if staff!=g.staff:
        action['staffing'] = staff


def action_is_feasible(obs,action):
    merchants = {m['id']:m for m in obs['merchants']}
    spend = 0
    hours = [0,0,0]
    invited = set()
    supported = set()
    subsidy_weeks = min(2,obs['rounds']-obs['round'])
    for b in action.get('recruit',()):
        i = b['merchant']
        m = merchants[i]
        if i in invited or m['joined'] or not 0<=b['bonus_yuan']<=9007199254740991:
            return False
        invited.add(i)
        spend += 280+b['bonus_yuan']+subsidy_weeks*b['per_order_yuan']*m['weekly_capacity']
        hours[(int(m['district'][1:])-1)//6] += m['visit_hours']
    service_ids = [b['merchant'] for b in action.get('service',())]
    for i in list(action.get('support',()))+service_ids:
        m = merchants[i]
        if i in supported or (not m['joined'] and i not in invited):
            return False
        supported.add(i)
        spend += 100
        hours[(int(m['district'][1:])-1)//6] += m['support_hours']
    shifts = action.get('dispatch',())
    if len({(d['district'],d['slot']) for d in shifts})!=len(shifts):
        return False
    shift_count = sum(d['shifts'] for d in shifts)
    if shift_count>obs['dispatch_shifts'] or sum(hours)>obs['field_hours']:
        return False
    staffing = obs['staffing']
    spend += 60*shift_count+20*sum(max(0,x-y) for x,y in zip(hours,staffing))
    if 'staffing' in action:
        future = action['staffing']
        if len(future)!=3 or sum(future)!=960 or min(future)<0:
            return False
        if obs['round']<obs['rounds']:
            spend += 3*sum(max(0,x-y) for x,y in zip(future,staffing))
    return spend*100 <= obs['available_cash_fen']


_market = None


def decide(observation):
    """Return the decisions for the current opening observation."""
    global _market
    week = observation['round']
    if week==1 or _market is None:
        _market = setup(observation)
    g = _market
    g.w = week
    g.n = observation['rounds']-week+1
    g.cash = g.remaining = observation['available_cash_fen']//100
    g.staff = list(observation['staffing'])
    g.hours = observation['field_hours']
    g.shifts = observation['dispatch_shifts']
    result_week(g,observation)
    estimates(g)
    learn_prices(g)
    demand_models(g,observation)
    create_forecast(g)
    action = {}
    choose_field(g,action)
    choose_dispatch(g,action)
    choose_staffing(g,action)
    if action_is_feasible(observation,action):
        return action
    for s in g.stores:
        s.bid = None
        s.sv = 0.
    return {}
