"""Two-sided short-window ride service policy. No external dependencies.

The financial interface is in fen. Regression doses and the optimizer's
expected cash flows are in yuan. The final commitment check uses integers.
"""
from math import exp, log, log1p, sqrt, ceil
from statistics import median

ZONES = ('residential', 'business', 'hub')
SLOTS = ('morning', 'midday', 'evening')
KEYS = [(z, t) for t in SLOTS for z in ZONES]
I = range(9)
SIDES = ('coupon', 'bonus')


def clip(x, a, b):
    return a if x < a else (b if x > b else x)


def mean(a):
    return sum(a)/max(1, len(a))


def lg(x):
    return log(max(1., x))


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def solve(A, b):
    """Solve symmetric positive definite system by forward elimination."""
    n = len(b)
    for i in range(n):
        row = A[i]
        a = 1/row[i]
        for j in range(i+1,n):
            r = A[j]
            k = r[i]*a
            if k:
                b[j] -= k*b[i]
                for t in range(i+1, n):
                    r[t] -= k*row[t]
    for i in range(n-1,-1,-1):
        r = A[i]
        b[i] = (b[i] - sum(r[j]*b[j] for j in range(i+1,n)))/r[i]
    return b


def regress(rows, priors, robust=0):
    """Gaussian priors: data (features, response, precision), (mean, SD)."""
    n = len(priors)
    for it in range(robust+1):
        A = [[0.]*n for _ in range(n)]
        b = [0.]*n
        for i,(mu,sd) in enumerate(priors):
            A[i][i] = p = 1./sd**2
            b[i] = mu*p
        for x,y,w in rows:
            if it:
                w *= min(1.,2.1/(abs(y-dot(x,beta))*sqrt(w)+1e-8))
            nz = [(j,v) for j,v in enumerate(x) if v]
            for i,v in nz:
                a = v*w
                r = A[i]
                b[i] += a*y
                for j,u in nz:
                    r[j] += a*u
        beta = solve(A,b)
    return beta


def rms(values):
    return sqrt(mean([a*a for a in values]))


def ordered(data):
    by = {(a['zone'], a['slot']):a for a in data}
    return [by[key] for key in KEYS]


class Cell:
    def __init__(self, i, day, board=None, receipt=None):
        self.i, self.day = i, day
        self.t, self.z = divmod(i,3)
        self.wk = int(day>0 and ((day-1)%7>=5))
        self.price = [0.,0.]
        self.reach = [0,0]
        self.approved = [0,0]
        self.paid = [0,0]
        self.share = [0.,0.]
        self.full = [False,False]
        self.qty = [0,0]
        self.c = self.m = self.cancel = 0
        self.eta = self.arrive = self.empty = 0
        self.rival = [0.,0.]
        self.search, self.plans = 100,0
        self.note = 'routine'
        if board:
            self.search = max(1,board['search_index'])
            self.plans = board['driver_plans']
            self.rival = [min(10.,board['rival_'+a+'_fen']/100.) for a in SIDES]
            self.note = board['notice']
            if not day:
                self.qty = [board['recent_requests'],board['recent_online']]
                self.c = board['recent_completed']
                self.cancel = board['recent_cancelled']
                self.m = self.c+self.cancel
        if receipt:
            self.observe(receipt)

    def observe(self, r):
        self.qty = [r['requests'],r['online']]
        self.c = r['completed']
        self.cancel = r['cancelled']
        self.m = self.c+self.cancel
        self.eta = r.get('mean_pickup_minutes',0.)
        self.empty = r.get('empty_departures',0)
        self.arrive = r.get('arrivals',0)
        for k,a in enumerate(SIDES):
            self.reach[k] = r[a+'_reached']
            self.paid[k] = r[a+'_count']
            self.approved[k] = r[a+'_approved']
            self.full[k] = self.approved[k] > self.reach[k] > 0
            self.share[k] = clip(self.paid[k]/max(1,self.c),0.,1.)
            if self.paid[k]:
                self.price[k] = (r[a+'_cost_fen']/self.paid[k])*.01
            elif not self.approved[k]:
                self.price[k] = 0.

    def notices(self):
        return [float(self.note == x) for x in ('metro_service_change','rail_arrivals','roadworks')]


class Book:
    """Everything retained between calls belongs to just one market."""
    def __init__(self, board):
        self.past = []
        self.initial = [Cell(i,0,board[i]) for i in I]
        self.today = None

    def update(self, day, board, last):
        if last and self.today and self.today[0].day==day-1:
            for e,r in zip(self.today,ordered(last['cells'])):
                e.observe(r)
            self.past.append(self.today)
        self.today = [Cell(i,day,board[i]) for i in I]
        self.day = day
        self.old = [e for group in self.past for e in group]
        self.all = self.initial+self.old
        self.bycell = [[self.initial[i]]+[d[i] for d in self.past] for i in I]
        self.history = [g for g in self.past]+[self.today]
        self.center = []
        for i in I:
            r = [g[i] for g in self.history]
            self.center.append((mean([lg(e.search) for e in r]),mean([lg(e.plans+25) for e in r]),
                                mean([e.rival[0] for e in r]),mean([e.rival[1] for e in r])))
        self.scale = [[mean([lg(e.qty[k]+3.) for e in r]) for k in (0,1)] for r in self.bycell]

    def remember(self, action):
        for row in action.get('offers', []):
            cell = self.today[KEYS.index((row['zone'], row['slot']))]
            cell.price = [row.get(side+'_fen', 0)*.01 for side in SIDES]
        return action

    def context(self, e):
        # Within-cell board variations. Do not attribute permanent differences
        # such as commuter direction or station size to the offers.
        if not e.day:
            return [0.]*17
        a,b,c,d = self.center[e.i]
        return ([clip(lg(e.search)-a,-1.4,1.4),clip(lg(e.plans+25)-b,-1.4,1.4),
                 clip(e.rival[0]-c,-4.,4.),clip(e.rival[1]-d,-4.,4.)]+e.notices()+
                [e.wk]+[e.wk*(e.i==j) for j in I])

    def priors(self, side, kind='qty'):
        if not side:
            p=[(.77,.32),(.03,.15),(-.102,.086),(0.,.035),(.075,.11),(.10,.13),(-.04,.09)]
        else:
            p=[(.06,.15),(.71,.32),(0.,.035),(-.103,.09),(.02,.078),(.05,.09),(-.065,.10)]
        if kind=='reach':
            p[2]=p[3]=(0.,.043)
            p[0 if side==0 else 1]=(.73,.39) if side==0 else (.29,.4)
        return p+[(0.,.09)]+[(0.,.16 if not side else .125)]*9


class Audience:
    """Forecast reach at full coverage. Capped observations are censored.

    At full reach the paid fraction can still be below one (for instance
    a driver may complete multiple trips but get only one reward).
    """
    def __init__(self, book, k):
        self.k = k
        self.limit = top = 6000 if k else 60000
        self.book = book
        good = [e for e in book.old if e.full[k]]
        if k:
            good.extend(e for e in book.old if e.reach[k]==6000)
        self.good = good
        self.const = None
        if len(good)>=4 and max(e.reach[k] for e in good)==min(e.reach[k] for e in good):
            self.const = good[0].reach[k]
        def guess(i):
            q = exp(book.scale[i][k])
            return lg(clip(q*6.5+650, 200, top)) if not k else lg(min(top,max(1750,4*q)))
        self.level = [guess(i) for i in I]
        self.alpha = [.09 if k else .13]*9
        self.qual = [1.]*9
        self.stdev = .45
        def features(e):
            return [float(e.i==i) for i in I]+book.context(e)
        self.feat = features
        if good:
            ratios=[lg(e.reach[k])-book.scale[e.i][k] for e in good]
            for i in I:
                self.level[i] = min(lg(top),book.scale[i][k]+median(ratios))
            prior = [(a,.45 if not k else .82) for a in self.level]+book.priors(k,'reach')
            rows=[(features(e),lg(e.reach[k]),1/.127**2) for e in good]
            self.beta=regress(rows,prior,1)
            self.stdev=clip(rms([y-dot(x,self.beta) for x,y,w in rows])*1.13+.15/sqrt(1+len(rows)),.055,.38)
            q = [e for e in good if e.c>0]
            Q = (45+sum(e.paid[k] for e in q))/(45+sum(e.c for e in q))
            for i in I:
                own = [e for e in q if e.i==i]
                w = 130+mean([e.c for e in q])*.7
                self.qual[i] = clip((Q*w+sum(e.paid[k] for e in own))/(w+sum(e.c for e in own)),.09,1.)
                self.alpha[i] = self.stdev if own else .28
        else:
            self.beta = self.level+[x[0] for x in book.priors(k,'reach')]
            self.alpha = [.5]*9
        self.full = [self.predict(e) for e in book.today]

    def predict(self,e):
        if self.const is not None:
            return self.const
        k = self.k
        a = exp(clip(dot(self.feat(e),self.beta),0.,12.))
        for old in self.book.bycell[e.i]:
            if old.reach[k] and not old.full[k] and old.share[k]<.85*self.qual[e.i]:
                # Use the fraction redeemed as an additional noisy lower bound.
                scale = clip(old.share[k]/self.qual[e.i],.11,.96)
                bound = old.reach[k]/scale
                a = max(a,min(old.reach[k]*3.5,bound*.8))
        return min(self.limit,max(1.,a))

    def exposure(self,e):
        k = self.k
        if not e.reach[k]: return 0.
        if e.full[k] or e.reach[k]>=self.limit:
            return 1.
        share = min(1.,e.share[k]/self.qual[e.i])
        qty = min(1.,e.reach[k]/self.predict(e))
        # A larger proportion of the exposed group may be converted. For a
        # log count model use a weight between population and trip fractions.
        if e.c<12: return qty
        return clip(.45*qty+.55*share,.01,1.)

    def count(self,i,cover=1.):
        if self.const is not None: return max(1,round(self.const*cover))
        pad = exp(1.55*self.alpha[i]) if cover>=1 else 1.
        if self.book.day==1:
            pad = 1.5
            if self.k: return self.limit
        return max(1,min(self.limit,ceil(pad*self.full[i]*cover)))


def indicator(i, n=9):
    return [float(j==i) for j in range(n)]


def prepare(book, audiences):
    # Fixed opportunity weights, not same-day outcomes: a busy district has
    # more potential to draw drivers out of its neighbours than a small one.
    w = [exp(a[1]) for a in book.scale]
    book.w = [w[i]/sum(w[i//3*3:i//3*3+3]) for i in I]
    byday = {group[0].day: group for group in book.past}
    for group in [book.initial]+book.past:
        for e in group:
            e.fx = [a.exposure(e) for a in audiences]
            e.dose = [q*p for q,p in zip(e.fx,e.price)]
        for e in group:
            e.other = sum(book.w[h.i]*h.dose[1] for h in group if h.t==e.t and h!=e)
        for e in group:
            prev = byday.get(e.day-1)
            e.lag = prev[e.i].dose if prev else [0.,0.]
    for e in book.today:
        e.lag = [0.,0.] if not book.old else book.past[-1][e.i].dose


def curved(p):
    return (p-1.65)/(1.+.32*p)


class Response:
    """Partially pooled semi-elasticities of requests or online drivers.

    Use within-cell variation and concurrent controls. The before-campaign
    record has no contemporaneous board, so give it a larger error variance.
    Slopes are in log units per yuan at full exposure.
    """
    def __init__(self, book, k, audience):
        self.book, self.k, self.aud = book,k,audience
        self.ravg = mean([e.rival[k] for g in book.history for e in g])
        self.mu = [lg(audience.full[i]) for i in I]
        for i in I:
            m=[lg(e.reach[k]) for e in audience.good if e.i==i]
            if m: self.mu[i] = mean(m)
        # Estimate population and propensity separately if potential riders
        # are observed. Avoid attributing a surge in app opens to coupon size.
        self.use_reach = len(audience.good)>=4 and not audience.const
        self.sigma = .121 if k else .133
        self.level = [book.scale[i][k] for i in I]
        self.set_priors()
        raw = []
        for e in book.all:
            x=self.features(e)
            y=lg(e.qty[k]+3.)-self.level[e.i]
            raw.append((e,x,y))
        for itr in range(2):
            rows=[]
            for e,x,y in raw:
                noise = self.sigma**2 + .78/(e.qty[k]+14)
                if not e.day:
                    noise = max(noise*2.,.235**2)
                elif not k and self.use_reach and not e.full[k]:
                    noise += min(.18,audience.stdev)**2
                if e.wk and e.day<=7:
                    noise += .038**2
                rows.append((x,y,1./noise))
            self.beta=regress(rows,self.prior,1 if itr else 0)
            err = [(y-dot(x,self.beta)) for e,x,y in raw if e.day]
            self.err = dict(zip((group[0].day for group in book.past), (err[j:j+9] for j in range(0,len(err),9))))
            if not err: break
            # Shrink the noise estimate early when most cells are singletons.
            data = max(0,len(err)-12)
            raw_sd = min(rms(err),median([abs(x) for x in err])*1.95)*sqrt(len(err)/max(6,data-4))
            self.sigma = (self.sigma*14+clip(raw_sd,.043,.28)*data)/(14+data)
        self.baseline = [self.forecast(e) for e in book.today]
        self.volume_error = clip(sqrt(self.sigma**2 + (audience.stdev*.75 if self.use_reach and not k else 0.)**2 + .17**2/book.day),.071,.34)
        self.cross = clip(self.beta[5],-.045,.12)
        self.move = clip(self.beta[6],0.,.48) if k else clip(self.beta[6],-.055,.095)
        self.spill = -self.move
        self.information = sum((e.dose[k]-mean([h.dose[k] for h in book.bycell[e.i]]))**2 for e in book.old)
        self.se = 1./sqrt(1./self.prior[0][1]**2+.63*self.information/max(.004,self.sigma**2))

    def set_priors(self):
        b,k=self.book,self.k
        self.prior=[(.209,.164) if k else (.192,.131),   # own dose
                    (-.023,.037) if k else (-.021,.034), # curvature
                    (0.,.038),                             # any positive offer
                    (0.,.080),                             # matching rival
                    (.008,.020),                           # heterogeneous rival
                    (.014,.043) if k else (.011,.037),    # opposite side
                    (.115,.174) if k else (.005,.042),    # relocation
                    (.005,.025),(.004,.021),              # yesterday
                    (0.,.24),                              # handover shift
                    (0.,.14),                              # market drift
                    (.28,.36) if k else (.79,.30)]         # reach
        self.prior += [(0.,.043 if k else .038)]*9
        self.prior += [(0.,1.4)]*9
        cp = b.priors(k)
        if self.use_reach and not k:
            cp[0]=(.18,.23); cp[4]=(.025,.086); cp[5]=(.027,.105)
        self.prior += cp
        self.prior += [(0.,.064)]*len(b.past)+[(0.,.038)]*(3*len(b.past))

    def features(self,e):
        k,b=self.k,self.book
        past = 0<e.day<b.day
        size=0.
        if self.use_reach and e.day:
            level = e.reach[k] if past and e.full[k] else self.aud.predict(e)
            size=clip(lg(level)-self.mu[e.i],-1.5,1.5)
        p = e.price[k] if past else 0.
        r = e.rival[k]
        move = (1.-b.w[e.i])*e.dose[1]-e.other if past else 0.
        a = e.dose[k] if past else 0.
        u = e.fx[k] if past else 0.
        x = [a, a*curved(p),u,u*float(p>=r and r>.30),a*clip(r-self.ravg,-2.,2.),
             e.dose[1-k] if past else 0.,move,*e.lag,
             float(not e.day), (e.day-.5*b.day)/10. if e.day else 0., size]
        x += [a*(e.i==i) for i in I]+indicator(e.i)+b.context(e)
        prev = next((j for j, group in enumerate(b.past) if group[0].day==e.day), -1)
        x += indicator(prev,len(b.past))
        x += indicator(3*prev+e.t,3*len(b.past))
        return x

    def forecast(self,e):
        b,i,k=self.book,e.i,self.k
        y = self.level[i]+dot(self.features(e),self.beta)
        if b.day<=4:
            # Transition from handover to the board model. Use deviations
            # rather than assuming that plans equal the active driver count.
            if not k:
                change = .59*clip(lg(e.search)-lg(100),-.6,.6)-.065*(e.rival[0]-self.ravg)
                change += dot(e.notices(),[.07,.11,-.04])
            else:
                shifts = [lg(a.plans+25)-lg(r.qty[1]+25) for a,r in zip(b.today,b.initial)]
                change = .65*clip(shifts[i]-median(shifts),-.6,.6)-.071*(e.rival[1]-self.ravg)
                change += dot(e.notices(),[.02,.04,-.05])
            y += clip(change,-.45,.45)*(.9 if b.day==1 else .22/b.day)
        # A residual last week for the same weekday is weakly predictive.
        if b.day-7 in self.err: y += .22*clip(self.err[b.day-7][i],-.38,.38)
        if b.day-1 in self.err: y += .18*clip(self.err[b.day-1][i],-.38,.38)
        return clip(exp(clip(y,0.,12.))-3.,1.,6000 if k else 60000)

    def effect(self,i,p):
        if p<=0: return 0.
        r = self.book.today[i].rival[self.k]
        a = self.beta
        b = clip(a[0],-.055,.95)
        curve = clip(a[1],-.16,.025)
        slope = b+curve*curved(p)+clip(a[12+i],-.15,.15)+a[4]*clip(r-self.ravg,-2.,2.)
        fixed = a[2]
        # Avoid rewarding noise in a near-zero intercept as evidence for
        # paying larger coupons. Only use strong evidence of a threshold.
        spike = max(0.,a[3]-.025) if r>.30 and p>=r else 0.
        fixed = max(0.,fixed-.003) if fixed>0. else fixed*.65
        moves = p*self.move*(1.-self.book.w[i]) if self.k else 0.
        return clip(p*slope+moves+clip(fixed,-.14,.2)+spike,-.12,min(1.65,.18+.79*p))


def soft(x):
    return max(x,0.) + log1p(exp(-abs(x)))


def sigmoid(x):
    return 1./(1.+exp(clip(-x,-60.,60.)))


class Matching:
    """Match = requests * exp(-loss) * (1+(requests/capacity)^p)^(-1/p).

    Fit matched requests first, including pickup cancellations. Online is a
    unique-driver count rather than capacity; trips per driver can vary.
    p near one gives gradual saturation; high p approaches a hard minimum.
    """
    def __init__(self,book):
        all_rows=[]
        for e in book.all:
            d,s=e.qty
            if d<=0 or s<=0: continue
            ratio=clip(log(d/s),-4.,4.)
            y=log((e.m+1.)/(d+1.))
            f=[1.,*e.notices(),e.dose[1],e.dose[0],e.other]+indicator(e.i)
            sd2=.035**2 + .90*(1/(e.m+1)-1/(d+1))
            all_rows.append((e,f,ratio,y,1./max(.0006,sd2)))
        cap = [lg(e.m+1)-lg(e.qty[1]+1) for e,f,r,y,w in all_rows if e.m]
        c0=sorted(cap)[int(.88*len(cap))] if cap else 0.
        c0=max(c0,min(-.02,c0+.5))
        best=float('inf')
        for p in (1.,1.4,2.,2.9,4.2,6.,9.,14.,22.,36.):
            prior=[(-.017,.063),(0.,.61),(0.,.08),(0.,.10),(-.12,.14),(.015,.053),(.0,.022),(-.008,.042)]+[(0.,.135)]*9
            a=[mu for mu,sd in prior]; a[1]=c0+.09
            for step in range(4):
                rows=[]
                for e,f,r,y,w in all_rows:
                    q=dot(a[1:],f)
                    z=(r-q)*p
                    h=sigmoid(z)
                    pred=a[0]-soft(z)/p
                    # Slightly higher noise is expected near capacity, where
                    # departures, arrivals and positioning make a difference.
                    v=1./(1./w+.060**2*h*h)
                    rows.append(([1.]+[h*t for t in f],y-pred+a[0]+h*q,v))
                a=regress(rows,prior)
                if a[0]>0.:
                    a=regress(rows,[(0.,.001)]+prior[1:]); a[0]=0.
            loss=.72*(log(p/5.)/1.05)**2
            loss+=sum(((v-m)/sd)**2 for v,(m,sd) in zip(a,prior))
            for e,f,r,y,w in all_rows:
                z=p*(r-dot(a[1:],f))
                err=y-a[0]+soft(z)/p
                h=sigmoid(z)
                v=1./w+.060**2*h*h
                loss+=min(25.,err**2/v)+log(v)
            if loss<best:
                best=loss
                self.p=p
                self.a=a
        self.a[0]=clip(self.a[0],-.75,0.)
        # Conditional on having been matched, estimate the effect of pressure
        # and offers on the probability of surviving the pickup.
        pri=[(-.105,.16),(-.04,.06),(0.,.054),(0.,.075),(-.045,.088),(.005,.018),(.004,.018)]+[(0.,.062)]*9
        rows=[]
        for e,f,r,y,w in all_rows:
            if e.m<=0: continue
            x=[1.,clip(r-dot(self.a[1:],f),-1.6,1.6),*e.notices(),*e.dose]+indicator(e.i)
            v=.022**2 + 1/(e.c+1)-1/(e.m+1)
            rows.append((x,log((e.c+1.)/(e.m+1.)),1./v))
        self.ca=regress(rows,pri,1)
        self.ca[1]=clip(self.ca[1],-.19,0.)
        self.pressure=[]
        self.cancel=[]
        for e in book.today:
            self.pressure.append(clip(self.a[1]+dot(self.a[2:5],e.notices())+self.a[8+e.i],-2.8,2.1))
            self.cancel.append(clip(self.ca[0]+dot(self.ca[2:5],e.notices())+self.ca[7+e.i],-.95,0.))
        self.coupon=clip(self.a[6],-.045,.05)
        self.bonus=clip(self.a[5],-.115,.22)
        self.spill=clip(self.a[7],-.13,.036)
        self.cc=clip(self.ca[5],-.045,.072)
        self.cb=clip(self.ca[6],-.045,.072)


class Plan:
    """One cell's alternative. Trip response is cached as a quadratic
    in the weighted bonus exposure in the OTHER two zones of the slot.
    """
    __slots__ = ('c','b','x','pay','volume','slope','bend','value','fixed','reserve','delta')

    def __init__(self,c,b,x,pay,v0,v1,v2,value,fixed,reserve,delta):
        self.c,self.b,self.x = c,b,x
        self.pay = pay
        self.volume = v0
        self.bend = (v0-2*v1+v2)*.5/(.76**2)
        self.slope = (v1-v0)/.76-self.bend*.76
        self.value,self.fixed,self.reserve,self.delta = value,fixed,reserve,delta

    def trips(self, other):
        return self.volume+other*(self.slope+other*self.bend)


class City:
    def __init__(self,book,opening):
        self.book = book
        self.day = book.day
        self.left = max(1,opening['rounds']+1-self.day)
        self.cash = max(0,min(opening['available_fen'],opening['incentive_balance_fen']))
        self.target = opening['incentive_balance_fen']*.01/self.left
        tr=opening['tariff']
        self.margin = (tr['fare_fen']-tr['driver_base_fen']-tr['service_cost_fen'])*.01
        self.aud = [Audience(book,k) for k in range(2)]
        prepare(book,self.aud)
        self.res = [Response(book,k,self.aud[k]) for k in range(2)]
        self.match = Matching(book)
        d,s = self.res
        m=self.match
        # Convolve the match boundary with uncertainty in log demand/supply.
        self.p = 1./sqrt(1./m.p**2+.34*(d.volume_error**2+s.volume_error**2+.063**2))
        self.odds = [log(d.baseline[i]/s.baseline[i])-m.pressure[i] for i in I]
        self.rate = [clip(sigmoid(self.p*r)-m.ca[1],.006,.994) for r in self.odds]
        self.base = [self.complete(i,0.,0.,0.) for i in I]
        self.menus = []

    def complete(self,i,dd,ds,dc):
        m = self.match
        diff = self.odds[i]+dd-ds
        log_survive = clip(m.cancel[i]+clip(diff,-1.6,1.6)*m.ca[1]+dc,-1.45,-.001)
        return self.res[0].baseline[i]*exp(dd+m.a[0]-soft(self.p*diff)/self.p+log_survive)

    def alternative(self,i,cf,bf):
        d,s = self.res
        ac,ab = self.aud
        m = self.match
        c,b = .01*cf,.01*bf
        rd,rs = d.effect(i,c),s.effect(i,b)
        dd = rd+(d.cross+d.move*(1.-self.book.w[i]))*b
        ds = rs+s.cross*c+m.coupon*c+m.bonus*b
        dc = m.cc*c+m.cb*b
        volumes = [self.complete(i,dd+d.spill*r,ds+(s.spill+m.spill)*r,dc) for r in (0.,.76,1.52)]
        v=volumes[0]
        # Cost includes the inframarginal riders/drivers. If everybody is
        # eligible there is still at most one payment per person.
        fc = min(1.,ac.qual[i],ac.full[i]/max(1.,v))
        fb = min(1.,ab.qual[i],ab.full[i]/max(1.,v))
        pay = c*fc+b*fb
        reserve = (cf*ac.count(i)+bf*ab.count(i))*.01
        # Leave a small allowance for future service quality/retention.
        val = self.margin*(1.+.035*min(1.,(self.left-1)/3.))
        # Parameter error is costly near a binding capacity boundary. Make
        # extrapolation beyond doses with evidence deliberately conservative.
        risk = 0.
        for r,p,h in ((d,c,1-self.rate[i]),(s,b,self.rate[i])):
            if p>0.:
                risk += (.091*r.se+.005)*p + .019*max(0.,p-2.18)**2
        # A large inferred zonal response need not produce new city supply;
        # log shocks centered by zone can otherwise overstate the level.
        risk += .063*(b*s.move)**2
        fixed = -self.base[i]*val*(1.+risk)
        return Plan(cf,bf,self.book.w[i]*b,pay,*volumes,val,fixed,reserve,volumes[0]-self.base[i])

    def menu(self,i):
        grids = []
        for k in range(2):
            v = [0,1,15,30,50,70,95,120,145,170,195,220,245,275,310,350]
            rival = int(round(self.book.today[i].rival[k]*100))
            if 30<=rival<=320: v += [rival+1]
            grids.append(v)
        opts = []
        for cf in grids[0]:
            for bf in grids[1]:
                if cf+bf>475: continue
                p = self.alternative(i,cf,bf)
                if cf+bf==0 or p.volume*(p.value-p.pay)+p.fixed > -.2*self.base[i]:
                    opts.append(p)
        return opts

    def optimize(self,weight,holding=0.):
        # Coordinate ascent on the whole slot, including the loss of rides
        # elsewhere when a bonus draws drivers across a zone boundary.
        current = [r[0] for r in self.menus]
        for t in range(3):
            group = list(range(t*3,t*3+3))
            group.sort(key=lambda i: -self.rate[i])
            for step in range(5):
                changed=False
                for i in group:
                    other=sum(current[j].x for j in group if j!=i)
                    a1=a2=0.
                    for j in group:
                        if i==j: continue
                        r=current[j]
                        mul=r.value-weight*r.pay
                        a1+=mul*(r.slope+2.*r.bend*(other-r.x))
                        a2+=mul*r.bend
                    best=-float('inf')
                    for o in self.menus[i]:
                        score=(o.value-weight*o.pay)*o.trips(other)+o.fixed+o.x*(a1+o.x*a2)-holding*o.reserve
                        if score>best: best,pick=score,o
                    if pick is not current[i]:
                        changed=True
                        current[i]=pick
                if not changed: break
        cost = reserve = 0.
        for i,u in enumerate(current):
            other=sum(o.x for o in current[(i//3)*3:(i//3)*3+3])-u.x
            cost+=u.pay*u.trips(other)
            reserve+=u.reserve
        return current,cost,reserve

    def choose(self):
        self.menus = [self.menu(i) for i in I]
        plans,cost,res = self.optimize(1.)
        self.unconstrained=cost
        # Unused approvals can be recycled for fewer and fewer days. Pace
        # against the useful horizon, accounting for low conversion rates.
        locked = min(8.,res/max(1.,cost))
        lost = clip(.55*(locked-1.),0.,min(3.6,(self.left-1)*.32))
        target=self.target*self.left/(self.left-lost)
        if self.day<=4: target*=.94
        cap = self.cash*.01
        if cost>target or res>cap:
            # Price actual payouts and encumbered funds separately. The latter
            # are released tomorrow if no trip is made.
            a=max(0.,cost/target-1.)
            b=max(0.,res/cap-1.)
            frac=clip((b-a)/(b+.001),0.,1.) if b else 0.
            # First bracket the feasible set. Keep a feasible incumbent even
            # with large discrete jumps between neighboring allocations.
            lo,hi=0.,.25
            plans,cost,res = [opts[0] for opts in self.menus],0.,0.
            for step in range(8):
                tmp,c,r=self.optimize(1.+hi*(1.-frac),hi*frac*.16)
                if c<=target and r<=cap:
                    plans,cost,res=tmp,c,r
                    break
                lo,hi=hi,hi*2
            for step in range(10):
                mid=(lo+hi)*.5
                tmp,c,r=self.optimize(1.+mid*(1.-frac),mid*frac*.16)
                if c<=target and r<=cap:
                    hi=mid; plans,cost,res=tmp,c,r
                else: lo=mid
        self.estimate = cost
        return [[v.c,v.b] for v in plans]

    def explore(self):
        """Rotate offers and controls during the first two opening windows."""
        offers = [[0,0] for _ in I]
        previous = self.book.past[-1] if self.book.past else None
        # Vary total bonus dose by slot, not just between zones within a
        # slot, to distinguish participation from driver redistribution.
        def priority(i,k):
            h = self.rate[i] if k else 1.-self.rate[i]
            return h - .47*(previous is not None and previous[i].price[k]>.18)
        def pressure(t,k):
            group = range(3*t,3*t+3)
            return sum(max(.05,priority(i,k))**1.6 for i in group)
        for k in (0,1):
            times = sorted(range(3),key=lambda t: -pressure(t,k))
            r = self.res[k]
            for rank,t in enumerate(times):
                group = sorted(range(3*t,3*t+3),key=lambda i: -priority(i,k))
                for j,i in enumerate(group):
                    h = self.rate[i] if k else 1.-self.rate[i]
                    old = previous[i] if previous is not None else None
                    # A low-cost sample of population sizes allows counts to
                    # shrink toward reach rather than last day's redemptions.
                    if self.day==1 and (j!=2 or rank!=1):
                        offers[i][k]=1
                    elif old and not old.reach[k]:
                        offers[i][k]=1
                    if j==2 or (j==1 and (rank or not k)):
                        continue
                    if j==1 and h<.48: continue
                    if not k and h<.17: continue
                    if k and (h<.20 or (rank==2 and h<.79)): continue
                    if self.day==1:
                        pilot = ((135,90,55),(148,86,53))[k][rank]
                        if j==1: pilot=86
                    else:
                        pilot = ((150,105,62),(164,112,75))[k][rank]
                        if j==1: pilot=98
                        if r.beta[0]<.11: pilot=round(pilot*.55)
                        if r.beta[0]>.29: pilot=round(pilot*1.13)
                        if old.price[k]>.2 and rank!=0 and h<.87: continue
                    if h<.40: pilot=round(.60*pilot)
                    rival=round(100*self.book.today[i].rival[k])
                    if j==0 and rank==0 and 70<=rival<=210 and h>.54:
                        pilot=max(pilot,rival+1)
                    offers[i][k]=pilot
        # Scale large-market experiments by expected paid amount.
        payout = 0.
        for i,(c,b) in enumerate(offers):
            p = self.alternative(i,c,b)
            payout += p.pay*p.volume
        factor = min(1.,(self.target*.88+500.)/max(1.,payout))
        return [[max(1,round(x*factor)) if x else 0 for x in pair] for pair in offers]

    def action(self, offers):
        counts = [[a.count(i) if p else 0 for a,p in zip(self.aud,pair)] for i,pair in enumerate(offers)]
        total = sum(p*n for pair,ns in zip(offers,counts) for p,n in zip(pair,ns))
        result = []
        for i,(z,s) in enumerate(KEYS):
            row = {'zone':z,'slot':s}
            for k,name in enumerate(SIDES):
                p=offers[i][k]
                n=counts[i][k]
                if total>self.cash:
                    n=n*self.cash//total
                if p and n:
                    row[name+'_fen'] = p
                    row[name+'_count'] = n
            if len(row)>2:
                result.append(row)
        return {'offers':result} if result else {}


_book = None


def decide(observation):
    """Return an action for today's opening observation."""
    global _book
    day=observation['round']
    board=ordered(observation['board'])
    if day==1 or _book is None:
        _book=Book(board)
    _book.update(day,board,observation['last_receipt'])
    if min(observation['available_fen'],observation['incentive_balance_fen'])<=0:
        return {}
    city=City(_book,observation)
    if city.margin<=0.:
        return {}
    if day<=2 and (day==1 or _book.past):
        return _book.remember(city.action(city.explore()))
    offers=city.choose()
    if day<=5:
        for i,pair in enumerate(offers):
            for k in (0,1):
                if not pair[k] and not any(e.full[k] or e.reach[k]>=city.aud[k].limit for e in _book.bycell[i]):
                    pair[k]=1
    return _book.remember(city.action(offers))
