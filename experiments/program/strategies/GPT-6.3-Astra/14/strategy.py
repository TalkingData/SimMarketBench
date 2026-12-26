"""Eight-week listening campaign. All fitted state is local to one market."""
from math import exp, log, sqrt
from random import Random
from operator import mul
from time import perf_counter


def prob(x):
    if x < -30:
        return 0.0
    return 1.0 / (1.0 + exp(-x))


def _factor(rows, variances, curvature):
    """Approximate X'WX with binary columns, then factor it as LL'.

    Only the preconditioner is quantized. The score uses exact probabilities.
    """
    n = len(variances)
    m = (len(rows)+7)//8
    cols = [bytearray(m) for _ in range(n)]
    planes = [bytearray(m) for _ in range(4)]
    for i, x in enumerate(rows):
        j, b = i >> 3, 1 << (i & 7)
        for k in x:
            cols[k][j] |= b
        v = curvature[i]
        if v & 1: planes[0][j] |= b
        if v & 2: planes[1][j] |= b
        if v & 4: planes[2][j] |= b
        if v & 8: planes[3][j] |= b
    a,b,c,d = [int.from_bytes(q,'little') for q in planes]
    cols = [int.from_bytes(q,'little') for q in cols]
    L = []
    for i, xi in enumerate(cols):
        li = []
        for j in range(i+1):
            bits = xi & cols[j]
            h = ((bits&a).bit_count()+2*(bits&b).bit_count()+4*(bits&c).bit_count()+8*(bits&d).bit_count()) / 60.0
            if j==i:
                li.append(sqrt(max(1.e-7,h + variances[i] - sum(map(mul,li,li)))))
            else:
                lj = L[j]
                li.append((h - sum(map(mul,li,lj)))/lj[j])
        L.append(li)
    return L


def _solve(L, g):
    y = []
    for i, r in enumerate(L):
        y.append((g[i]-sum(map(mul,r,y)))/r[i])
    for i in range(len(y)-1,-1,-1):
        row = L[i]
        v = y[i] = y[i]/row[i]
        for j in range(i):
            y[j] -= row[j]*v
    return y


class Model:
    """Penalized Bernoulli regression with stratified case-control sampling."""
    def __init__(self, prior, seed, sizes):
        self.center = [p for p,s in prior]
        self.beta = self.center[:]
        self.penalty = [1./(s*s) for p,s in prior]
        self.rng = Random(seed)
        self.data = [[] for _ in range(8)]
        self.count = [0]*8
        self.sizes = sizes
        self.fits = 0

    def add(self, x, y, sent, live):
        k = 4*live+2*sent+y
        sample = self.data[k]
        n = self.count[k] = self.count[k]+1
        if len(sample)<self.sizes[k]:
            sample.append(x)
        else:
            j = self.rng.randrange(n)
            if j<len(sample):
                sample[j]=x

    def fit(self, deadline):
        if perf_counter()>deadline: return
        count = self.count
        data = self.data
        xs, off, ys = [],[],[]
        for k in range(0,8,2):
            n0,n1 = count[k:k+2]
            c0,c1 = len(data[k]),len(data[k+1])
            shift = log(((c1 or 1)/(n1 or 1))/((c0 or 1)/(n0 or 1)))
            xs.extend(data[k]); xs.extend(data[k+1])
            off.extend([shift]*(c0+c1))
            ys.extend([0.0]*c0); ys.extend([1.0]*c1)
        if not xs: return
        w = self.beta[:]
        lam = self.penalty
        mu = self.center
        initial = not self.fits
        self.fits += 1
        L = None
        bestloss = 1.e100
        best = w
        for it in range(11 if initial else 6):
            if perf_counter() > deadline: break
            get = w.__getitem__
            g = [(a-b)*c for a,b,c in zip(mu,w,lam)]
            loss = .5*sum((a-b)*v for a,b,v in zip(mu,w,g))
            curv = []
            refresh = (L is None or (initial and it==3))
            for x,shift,y in zip(xs,off,ys):
                z = shift+sum(map(get,x))
                p = prob(z)
                err = y-p
                loss -= log(max(1.e-20,p if y else 1.-p))
                if refresh:
                    curv.append(int(60.*p*(1.-p)+.85))
                for j in x:
                    g[j] += err
            if loss<bestloss:
                improvement=bestloss-loss
                bestloss,best=loss,w
                if improvement<.003: break
            else:
                w = [a+.4*(b-a) for a,b in zip(best,w)]
                continue
            if perf_counter()>deadline: break
            if refresh:
                L = _factor(xs,lam,curv)
            direction = _solve(L,g)
            step = min(1.,1.7/max(.001,max(map(abs,direction))))
            if sum(map(mul,g,direction))<.01: break
            w = [wi+step*di for wi,di in zip(w,direction)]
        self.beta = best


# Feature numbers are shared between the two regressions. Parameters in this
# table are prior (log odds, standard deviation), not hard-coded response rates.
_PRIOR = [[], []]
_NAMES = []

def feat(name, a=0., sa=.3, b=0., sb=.3):
    n = len(_NAMES)
    _NAMES.append(name)
    _PRIOR[0].append((a,sa)); _PRIOR[1].append((b,sb))
    return n

CONST=feat('intercept',-3.8,1.7,-1.25,1.7)
LIVE=feat('campaign',0,.5,0,.55)
SHOW=feat('series',0,.45,0,.45)
UPDATE=feat('update',.18,.45,.05,.28)
RIVAL=feat('rival',-.22,.39,-.1,.3)
SHOWUP=feat('series update',0,.24,0,.14)
SHOWRV=feat('series rival',0,.21,0,.14)
COMBO=feat('rival and update',0,.2,0,.15)
R2=feat('recency 2',.32,.47,.07,.26)
R3=feat('recency 3',.07,.25,0,.16)
R4=feat('within 4',.26,.33,.06,.18)
R7=feat('within 7',.16,.33,.05,.19)
R11=feat('away 11+',-.15,.31,-.06,.2)
R16=feat('away 16+',-.1,.23,-.04,.16)
R20=feat('away 20+',-.04,.15,0,.1)
G0=feat('caught up',-.38,.52,-.12,.33)
G1=feat('one behind',0,.31,0,.2)
G2=feat('near latest',0,.36,0,.24)
G5=feat('backlog 5+',0,.35,0,.25)
G9=feat('backlog 9+',-.08,.32,0,.22)
G15=feat('backlog 15+',-.05,.25,0,.21)
GUP=feat('update near latest',.22,.45,.09,.24)
FAR=feat('before halfway',0,.34,0,.33)
BACK=feat('at latest last time',.08,.36,0,.25)
JUMP=feat('fast',.12,.36,.13,.37)
BINGE=feat('binge',.07,.38,.06,.37)
SLOW=feat('slow',-.07,.4,-.06,.38)
N2=feat('listens 2+',.09,.26,.03,.2)
N4=feat('listens 4+',.12,.32,.04,.27)
N7=feat('listens 7+',.12,.3,.06,.28)
EARLY=feat('first week cohort',0,.28,0,.24)
AGE=feat('observed 9+',-.08,.22,0,.18)
DENSE=feat('frequent listener',.2,.34,.08,.27)
HOT=feat('recently active',.16,.31,.05,.25)
ORG=feat('organic returns',.15,.4,.04,.26)
ORG2=feat('repeated organic',.15,.33,.03,.22)
STREAK=feat('consecutive listens',.12,.34,.05,.25)
NOTBUY=feat('did not renew',0,.26,-.2,.41)
NOTBUY2=feat('often without order',0,.26,-.27,.43)
PAID=feat('paid before',.12,.35,.36,.56)
FULL=feat('full price before',.04,.29,.22,.44)
LOYAL=feat('multiple purchases',.09,.27,.21,.4)
PROMO=feat('used discount',.04,.33,.06,.42)
JUST=feat('expired last week',.18,.4,.15,.38)
RECENT=feat('recent payer',.08,.26,.08,.3)
REFUND=feat('past refund',.02,.32,-.35,.6)
MSG=feat('past message',-.06,.27,0,.21)
MSG3=feat('3+ messages',-.05,.26,0,.2)
MSG6=feat('6+ messages',-.06,.27,0,.21)
MISSED=feat('several ignored messages',-.14,.29,-.04,.22)
MISS4=feat('4+ ignored',-.09,.26,-.03,.19)
RESP=feat('past response',.14,.35,.05,.25)
RESP2=feat('repeat response',.09,.3,.04,.23)
DEAL=feat('responded to deal',.04,.26,0,.24)
LASTMSG=feat('last listen via contact',0,.27,0,.25)
OFFERED=feat('past promotions',0,.23,-.07,.27)
L1=feat('sent 1w ago',-.06,.28,-.04,.23)
L2=feat('sent 2w ago',-.04,.22,-.02,.19)
L3=feat('sent 3w ago',-.02,.17,0,.14)
L4=feat('sent 4w ago',-.01,.15,0,.12)
HEAVY=feat('2+ in 3w',-.05,.21,-.03,.18)
OVER=feat('3+ in 5w',-.05,.22,-.04,.19)
D1=feat('offer 1w ago',0,.19,-.1,.29)
D23=feat('offer 2-3w ago',0,.16,-.06,.23)
DEEP=feat('recent deep offer',0,.16,-.08,.25)

SEND=feat('contact',1.08,.92,-.11,.6)
ON=feat('live contact',0,.56,0,.45)
T_SHOW=feat('T:series',0,.28,0,.19)
T_UP=feat('T:update',.05,.32,0,.19)
T_RV=feat('T:rival',-.06,.28,0,.19)
T_FRESH=feat('T:recent listener',0,.23,0,.16)
T_OLD=feat('T:long absent',0,.23,0,.17)
T_CAUGHT=feat('T:caught up',-.14,.35,0,.23)
T_NEAR=feat('T:near latest',-.05,.33,0,.2)
T_FAR=feat('T:backlog',.05,.31,0,.2)
T_FRONT=feat('T:recently caught up',0,.24,0,.17)
T_FAST=feat('T:fast listener',0,.29,0,.21)
T_SLOW=feat('T:slow listener',0,.27,0,.18)
T_DENSE=feat('T:frequent',-.11,.24,0,.18)
T_ORG=feat('T:organic return',-.15,.29,0,.2)
T_RESP=feat('T:past response',.23,.35,.03,.23)
T_DEAL=feat('T:deal response',0,.26,0,.23)
T_MISS=feat('T:ignored 2+',-.07,.26,0,.2)
T_EXPOSURE=feat('T:many sends',-.05,.19,0,.16)
T_FULL=feat('T:full payer',-.03,.25,0,.22)
T_PAID=feat('T:paid',0,.25,0,.22)
T_FREE=feat('T:nonpayer',0,.23,0,.24)
T_REF=feat('T:refunded',0,.25,0,.24)
T_L1=feat('T:lag 1',-.36,.46,-.03,.23)
T_L2=feat('T:lag 2',-.14,.31,-.02,.18)
T_L3=feat('T:lag 3',-.05,.25,0,.16)
T_L4=feat('T:lag 4',-.02,.18,0,.14)
T_HEAVY=feat('T:2+ in 3w',-.08,.27,0,.2)
T_OVER=feat('T:3+ in 5w',-.05,.25,0,.2)
T_ANCHOR=feat('T:recent deal',0,.2,-.04,.25)
T_LIVE1=feat('T:live back-to-back',0,.27,0,.18)
T_LIVE2=feat('T:live repeated',0,.22,0,.16)

REL=feat('release',-.4,.51,0,.24)
R_UP=feat('release update',.57,.52,.05,.26)
R_NEAR=feat('release close',.25,.49,.04,.25)
R_BEHIND=feat('release far',-.24,.41,-.03,.22)
R_MATCH=feat('release updated and close',.31,.45,.07,.24)
R_CAUGHT=feat('release no episodes',-.18,.33,-.05,.21)
R_SHOW=feat('release series',0,.48,0,.24)
R_SHOWUP=feat('release series update',0,.43,0,.2)
R_CAUGHTUP=feat('release just caught up',.07,.33,0,.17)
R_HIGH=feat('release engaged',0,.26,0,.18)
R_DEFER=feat('release dormant',-.04,.22,0,.14)
R_REPLY=feat('release past response',0,.26,0,.17)
T_LAGUP=feat('repeat on an update',0,.23,0,.17)
T_SHOWUP=feat('contact series update',0,.24,0,.17)
P2_SHOW=feat('large discount by series',0,.26,0,.28)
P2_LONG=feat('large discount after long absence',0,.16,0,.21)
P2_LAST=feat('large discount past deep',0,.21,0,.25)
R_RIVAL=feat('release rival',0,.32,0,.22)
R_FRONT=feat('release front',.09,.3,0,.21)
R_JUMP=feat('release fast',0,.25,0,.18)
R_LAST=feat('repeat same release',-.04,.26,0,.18)
C_LAST=feat('repeat continue',-.04,.26,0,.18)

# Common, ordered price steps pool observations between adjacent offers.
PRICES = (0, 1, 4, 6, 8, 10, 12, 14, 16, 19, 22, 25, 28)
P_STEP = [feat('price step ' + str(d), a, sa, b, sb) for d, a, sa, b, sb in (
    (1, .025, .22, .035, .27), (4, .08, .25, .17, .31),
    (6, .055, .20, .135, .28), (8, .055, .20, .135, .27),
    (10, .045, .18, .13, .24), (12, .04, .18, .115, .24),
    (14, .035, .18, .10, .24), (16, .03, .24, .08, .30),
    (19, .025, .32, .075, .37), (22, .02, .20, .06, .24),
    (25, .015, .16, .055, .21), (28, .01, .15, .04, .20),
)]
P_OLD=feat('historic promotion',0,.36,0,.52)
P_PAID=feat('price:full',-.04,.21,-.14,.31)
P_DEAL=feat('price:used promo',.08,.25,.12,.31)
P_FREE=feat('price:nonbuyer',0,.21,.08,.27)
P_NEW=feat('price:recent promo',.03,.19,.09,.28)
P_JUMP=feat('price:fast',0,.2,0,.23)
P_SLOW=feat('price:slow',0,.2,0,.23)
P_UP=feat('price:update',0,.17,0,.2)
P_RV=feat('price:rival',0,.17,0,.2)
P_SHOW=feat('price:series',0,.18,0,.24)
P_NEAR=feat('price:near',0,.17,0,.22)
P_OLDAGE=feat('price:dormant',0,.16,0,.2)
P2_FULL=feat('large:full',-.03,.15,-.08,.25)
P2_PROMO=feat('large:promo',.05,.18,.07,.25)
P2_FREE=feat('large:nonbuyer',0,.15,.07,.24)
P2_REF=feat('large:refund',0,.15,-.07,.26)
P2_ORG=feat('large:organic',0,.16,0,.21)
P2_LAG=feat('large:repeat',0,.16,0,.21)
P_STEPS=[tuple(P_STEP[:j]) for j in range(len(PRICES))]


MEMBER=feat('membership',.36,.51)
MEMBER_END=feat('last active week',.04,.26)
MEMBER_SEND=feat('member contact',.02,.52)
TRIAL=feat('trial',.80,.83)
TRIAL_PAID=feat('trial former payer',.06,.38)
TRIAL_FREE=feat('trial past without ordering',.03,.37)
TRIAL_GAP=feat('trial long gap',0,.32)


class User:
    __slots__=('series','last','ep','exp','auth','born','heard','prev','org','streak',
               'front','fast','slow','jump','paid','full','coupon','fail','ref',
               'msgs','resp','deal','offers','mlast','mbits','dlast','deep','theme',
               'noorder','lives','last_trial')
    def __init__(self,b):
        self.series=b
        self.last=self.born=self.prev=self.exp=self.mlast=self.dlast=self.deep=-99
        self.auth=1
        self.ep=self.heard=self.org=self.streak=self.front=0
        self.fast=self.slow=self.jump=self.paid=self.full=self.coupon=self.fail=0
        self.ref=self.msgs=self.resp=self.deal=self.offers=self.mbits=0
        self.theme=-1
        self.noorder=self.lives=0
        self.last_trial=-99

    def update(self,t,latest,ep,sent,d,order,refund,disabled,theme=-1,trial=False):
        if disabled: self.auth=0
        if sent:
            self.mbits=((self.mbits << min(7,t-self.mlast))&63)|1
            self.mlast=t
            self.theme=theme
            self.msgs+=1
            if t>0: self.lives+=1
            if trial and self.exp<t: self.last_trial=t
            if d:
                self.dlast=t; self.offers+=1
                if d>=11: self.deep=t
            if ep:
                self.resp+=1
                if d: self.deal+=1
        if ep:
            self.noorder=int(self.exp<t and (not order or refund))
            if self.heard:
                if t==self.last+1:
                    self.streak+=1
                elif not sent:
                    self.org+=1
                diff=ep-self.ep
                if diff>=2: self.fast+=1
                if diff>=3: self.jump+=1
                if diff<=1 and ep<latest: self.slow+=1
                if self.noorder: self.fail+=1
            else: self.born=t
            self.prev=self.last
            self.last=t; self.ep=ep; self.front=int(ep==latest)
            self.heard+=1
        if order:
            if refund:
                self.ref+=1
            else:
                self.paid+=1
                if order>=29: self.full+=1
                else: self.coupon+=1
                self.exp=t+3

    def load(self,t):
        lag=t-self.mlast
        return ((self.mbits << (lag-1))&31) if 1<=lag<=5 else 0


def base_features(u,t,show):
    latest,up,rv = show
    b = u.series
    gap=latest-u.ep
    age=t-u.born
    rec=t-u.last
    lag=t-u.mlast
    load=u.load(t)
    x=[CONST]
    if t>0: x.append(LIVE)
    if b: x.append(SHOW)
    if up:
        x.append(UPDATE)
        if b: x.append(SHOWUP)
        if gap<=2: x.append(GUP)
    if rv:
        x.append(RIVAL)
        if b: x.append(SHOWRV)
        if up: x.append(COMBO)
    if rec==2: x.append(R2)
    if rec==3: x.append(R3)
    if rec<=4: x.append(R4)
    if rec<=7: x.append(R7)
    if rec>=11: x.append(R11)
    if rec>=16: x.append(R16)
    if rec>=20: x.append(R20)
    if gap<=0: x.append(G0)
    if gap==1: x.append(G1)
    if gap<=2: x.append(G2)
    if gap>=5: x.append(G5)
    if gap>=9: x.append(G9)
    if gap>=15: x.append(G15)
    if 2*u.ep<=latest: x.append(FAR)
    if u.front: x.append(BACK)
    if u.fast: x.append(JUMP)
    if u.jump: x.append(BINGE)
    if u.slow and u.slow>=u.fast: x.append(SLOW)
    if u.heard>=2: x.append(N2)
    if u.heard>=4: x.append(N4)
    if u.heard>=7: x.append(N7)
    if u.born==-15: x.append(EARLY)
    if age>=9: x.append(AGE)
    if u.heard>=3 and 3*u.heard>=age: x.append(DENSE)
    if t-u.prev<=4: x.append(HOT)
    if u.org: x.append(ORG)
    if u.org>=2: x.append(ORG2)
    if u.streak: x.append(STREAK)
    if u.noorder: x.append(NOTBUY)
    if u.fail>=2: x.append(NOTBUY2)
    if u.paid: x.append(PAID)
    if u.full: x.append(FULL)
    if u.paid>=2: x.append(LOYAL)
    if u.coupon: x.append(PROMO)
    if t<=u.exp:
        x.append(MEMBER)
        if t==u.exp: x.append(MEMBER_END)
    else:
        if t-u.exp==1: x.append(JUST)
        if t-u.exp<=4: x.append(RECENT)
    if u.ref: x.append(REFUND)
    if u.msgs:
        x.append(MSG)
        if u.msgs>=3: x.append(MSG3)
        if u.msgs>=6: x.append(MSG6)
        if u.msgs-u.resp>=2: x.append(MISSED)
        if u.msgs-u.resp>=4: x.append(MISS4)
        if u.resp: x.append(RESP)
        if u.resp>=2: x.append(RESP2)
        if u.deal: x.append(DEAL)
        if u.mlast==u.last: x.append(LASTMSG)
        if u.offers: x.append(OFFERED)
        if lag<=4: x.append(L1+lag-1)
        if (load&7).bit_count()>=2: x.append(HEAVY)
        if load.bit_count()>=3: x.append(OVER)
        if t-u.dlast==1: x.append(D1)
        if 2<=t-u.dlast<=3: x.append(D23)
        if t-u.deep<=3: x.append(DEEP)
    return tuple(x)


def effects(u,t,show):
    """Common contact, release, continue, price, and deep price components."""
    latest,up,rv=show
    gap=latest-u.ep
    rec=t-u.last
    lag=t-u.mlast
    load=u.load(t)
    x=[SEND]; r=[REL]; c=[]; p=[]; h=[]
    if t>0: x.append(ON)
    if t<=u.exp: x.append(MEMBER_SEND)
    if u.series:
        h.append(P2_SHOW)
        if up: r.append(R_SHOWUP); x.append(T_SHOWUP)
        x.append(T_SHOW); r.append(R_SHOW); p.append(P_SHOW)
    if u.front and up: r.append(R_CAUGHTUP)
    if u.heard>=5: r.append(R_HIGH)
    if rec>=10: r.append(R_DEFER); h.append(P2_LONG)
    if u.resp: r.append(R_REPLY)
    if t-u.deep<=3: h.append(P2_LAST)
    if up:
        if lag<=2: x.append(T_LAGUP)
        x.append(T_UP); r.append(R_UP); p.append(P_UP)
    if rv:
        x.append(T_RV); r.append(R_RIVAL); p.append(P_RV)
    if rec<=4: x.append(T_FRESH)
    if rec>=10: x.append(T_OLD); p.append(P_OLDAGE)
    if gap<=0: x.append(T_CAUGHT); r.append(R_CAUGHT)
    if gap<=2:
        x.append(T_NEAR); r.append(R_NEAR); p.append(P_NEAR)
        if up: r.append(R_MATCH)
    if gap>=5: x.append(T_FAR); r.append(R_BEHIND)
    if u.front: x.append(T_FRONT); r.append(R_FRONT)
    if u.fast: x.append(T_FAST); r.append(R_JUMP); p.append(P_JUMP)
    if u.slow and u.slow>=u.fast: x.append(T_SLOW); p.append(P_SLOW)
    if u.heard>=3 and 3*u.heard>=t-u.born: x.append(T_DENSE)
    if u.org: x.append(T_ORG); h.append(P2_ORG)
    if u.resp: x.append(T_RESP)
    if u.deal: x.append(T_DEAL)
    if u.coupon or u.deal: p.append(P_DEAL); h.append(P2_PROMO)
    if u.msgs-u.resp>=2: x.append(T_MISS)
    if u.msgs>=5: x.append(T_EXPOSURE)
    if u.full: x.append(T_FULL); p.append(P_PAID); h.append(P2_FULL)
    if u.paid: x.append(T_PAID)
    if u.fail>=2: x.append(T_FREE); p.append(P_FREE); h.append(P2_FREE)
    if u.ref: x.append(T_REF); h.append(P2_REF)
    if lag<=4: x.append(T_L1+lag-1)
    if (load&7).bit_count()>=2: x.append(T_HEAVY)
    if load.bit_count()>=3: x.append(T_OVER)
    if t-u.dlast<=3: x.append(T_ANCHOR); p.append(P_NEW); h.append(P2_LAG)
    if lag<=2:
        if u.theme==1: r.append(R_LAST)
        if u.theme==0: c.append(C_LAST)
    if t>0:
        if lag==1: x.append(T_LIVE1)
        if u.lives>=2: x.append(T_LIVE2)
    return tuple(x),tuple(r),tuple(c),tuple(p),tuple(h)


def with_action(x,u,t,show,theme,index):
    a,r,c,p,h=effects(u,t,show)
    x=x+a
    if t>0: x += r if theme else c
    if index:
        x += P_STEPS[index]+p
        if PRICES[index]>=10: x += h
        if t<=0: x += (P_OLD,)
    return x


def trial_features(u,t):
    x=[TRIAL]
    if u.paid: x.append(TRIAL_PAID)
    if u.fail>=2: x.append(TRIAL_FREE)
    if t-u.last>=9: x.append(TRIAL_GAP)
    return tuple(x)


class Follow:
    """Transitions the week after a listen, including weeks not eligible for contact."""
    def __init__(self):
        self.stats=[ [0,0,0] for _ in range(48)]
        self.trials=[[0,0,0] for _ in range(4)]

    def add(self,u,t,hear,order):
        # expired without purchasing / expiring / still in membership
        state = 2 if u.exp>=t else int(u.exp==t-1)
        # Distinguish reactivations after a gap from ongoing streaks.
        typ = 2 if u.mlast==t-1 else 1 if u.prev> -99 and t-u.prev>=3 else 0
        group = int(u.heard>=4)+2*int(u.paid>(1 if state==2 else 0))
        if u.last_trial==t-1:
            a=self.trials[group]
            a[0]+=1; a[1]+=hear; a[2]+=order
            return
        for k in (state*16, state*16+1+typ, state*16+4+typ*4+group):
            a=self.stats[k]
            a[0]+=1; a[1]+=hear; a[2]+=order

    def estimates(self):
        out=[]
        for group in range(4):
            rates=[]
            for state in range(3):
                a,p,q = state*16,.23,.32
                for k,prior in [(a,60),(a+2,80),(a+3,95),(a+12+group,95)]:
                    n,h,b = self.stats[k]
                    p = (h+p*prior)/(n+prior)
                    q = (b+q*(prior*.26))/(h+prior*.26)
                rates.append((p,q))
            out.append((rates[0][0],rates[0][1],rates[1][0],rates[1][1],rates[2][0]))
        return out



def _record(model, y, sent, live):
    # Select a reservoir slot before constructing the features for a silent week.
    k=4*live+2*sent+y
    s=model.data[k]
    n=model.count[k]=model.count[k]+1
    if len(s)<model.sizes[k]:
        s.append(None)
        return s,len(s)-1
    j=model.rng.randrange(n)
    if j<len(s): return s,j
    return None


class Market:
    def __init__(self, o):
        self.users=[None]*10001
        for i,b,*_ in o['listeners']:
            self.users[i]=User(b)
        self.interest=Model(_PRIOR[0],277,[6900,4400,6100,4000,5000,3100,6700,4900])
        self.sale=Model(_PRIOR[1],812,[4300,3700,4300,3500,3200,2400,4200,3800])
        self.follow=Follow()
        self.rng=Random(84203)
        self.last_round=0
        self.prevshow=None
        self.past_index=PRICES.index(8)
        self.tier=[0]*len(PRICES)
        self.ntrial=0
        self.result=None
        self.panel={i for i in range(1,10001) if self.rng.random()<.016}
        self.disabled=[0,0,0,0]
        self.history(o)

    def learn(self,u,t,show,ep,sent,theme,ix,order,refund,trial=False):
        heard=int(bool(ep)); keep=int(order>0 and not refund)
        if not u.heard: return
        if t==u.last+1:
            if not sent: self.follow.add(u,t,heard,keep)
            return
        if not u.auth or t-u.last<2: return
        expired=t>u.exp
        trial=trial and expired and sent
        live=int(t>0)
        active=int(heard or order>0)
        slot=_record(self.interest,active,sent,live)
        can_sell=expired and not trial
        if slot is not None or (active and can_sell):
            x=base_features(u,t,show)
            if sent: x=with_action(x,u,t,show,theme,ix)
            if trial: x+=trial_features(u,t)
            if slot is not None: slot[0][slot[1]]=x
            if active and can_sell: self.sale.add(x,keep,sent,live)
        if live and sent and expired:
            if trial: self.ntrial+=1
            else: self.tier[ix]+=1

    def history(self,o):
        rows=o['history']
        old=[[None]*10001 for _ in range(16)]
        amounts=[0]*29
        for z in rows:
            i,t,ep,m,a,rf,ds=z
            if ep or m or a or ds: old[t+15][i]=z
            if m==2 and 0<a<29: amounts[29-a]+=1
        if sum(amounts)>0:
            # The offered discount of a historical nonbuyer is censored. Give
            # buyers and non-buyers the SAME proxy, never leak a sale into x.
            d=amounts.index(max(amounts))
            self.past_index=min(range(1,len(PRICES)),key=lambda j:abs(PRICES[j]-d))
        cal=sorted(o['past_calendar'])
        prev=None
        for t,l0,l1,r0,r1 in cal:
            shows=((l0,int(prev is not None and l0>prev[0]),r0),
                   (l1,int(prev is not None and l1>prev[1]),r1))
            prev=(l0,l1)
            for u,z in zip(self.users,old[t+15]):
                if u is None: continue
                show=shows[u.series]
                if z is not None:
                    i,_,ep,m,order,refund,disabled=z
                    sent=int(m>0); ix=self.past_index if m==2 else 0
                    self.learn(u,t,show,ep,sent,-1,ix,order,refund)
                    u.update(t,show[0],ep,sent,PRICES[ix],order,refund,disabled)
                elif u.heard:
                    self.learn(u,t,show,0,0,-1,0,0,0)

    def observe(self,o):
        t=o['round']-1
        tab=[None]*10001
        for z in o['events']: tab[z[0]]=z
        for u,z in zip(self.users,tab):
            if u is None: continue
            show=self.prevshow[u.series]
            if z is not None:
                i,sent,theme,trial,d,h,ep,order,refund,disabled=z
                ix=PRICES.index(d) if d in PRICES else min(range(len(PRICES)),key=lambda j:abs(PRICES[j]-d))
                self.learn(u,t,show,ep if h else 0,sent,theme,ix,order,refund,trial)
                if sent:
                    k=int(t-u.mlast<=2)*2
                    self.disabled[k]+=1
                    self.disabled[k+1]+=disabled
                u.update(t,show[0],ep if h else 0,sent,d,order,refund,disabled,theme,trial)
            else:
                self.learn(u,t,show,0,0,0,0,0,0)

    def opening(self,o):
        if self.last_round and self.last_round+1==o['round']:
            self.observe(o)
        self.prevshow=list(zip(o['latest'],o['updates'],o['rival_releases']))
        self.last_round=o['round']
        for i,b,last,ep,expiration,auth,ok in o['listeners']:
            u=self.users[i]
            if not u.heard:
                u.born=last; u.heard=1
            u.last=last; u.ep=ep; u.exp=expiration; u.auth=auth
            if expiration>-99 and not u.paid: u.paid=1
        self.rates=self.follow.estimates()

    def fit(self,start):
        self.interest.fit(start+1.30)
        self.sale.fit(start+1.94)


NET_PRICE = 27.84
ROYALTY = .45
SEND_COST = .38
TRIAL_COST = 1.65


class Continuation:
    """Remaining organic value by recent listening and membership status."""

    def __init__(self, week, rates, trial_stats):
        self.horizon = 12 - week
        self.rates = rates
        self.trial_stats = trial_stats
        self.cache = {}

    def value(self, p, q, group):
        key = (int(p * 180 + .5), int(q * 22 + .5), group)
        cached = self.cache.get(key)
        if cached is not None:
            return cached
        p = key[0] / 180
        q = key[1] / 22
        fresh, buy, renew, renew_buy, member = self.rates[group]
        fresh = min(.91, max(p, fresh * .87 + .09 * p))
        buy = .58 * buy + .42 * q
        renew = min(.94, max(fresh, renew * .86 + .12 * p))
        renew_buy = .67 * renew_buy + .33 * q
        member = min(.95, max(fresh, member * .88 + .10 * p))
        near = min(.90, 1.34 * p + .003)
        active_near = min(.93, near * 1.29)
        active_far = min(.91, p * 1.25)
        # The five membership states are expired, just expired, and one,
        # two, or three remaining active weeks. Each has three recency states.
        v = (0.,) * 15
        for _ in range(self.horizon):
            prev = v
            f, n, z, ef, en, ez, f1, n1, z1, f2, n2, z2, f3, n3, z3 = v
            next_sale = NET_PRICE + f3 - f
            v = (
                n + fresh * (f - n - ROYALTY + buy * next_sale),
                z + near * (f - z - ROYALTY + q * next_sale),
                z + p * (f - z - ROYALTY + q * next_sale),
                n + renew * (f - n - ROYALTY + renew_buy * next_sale),
                z + near * (f - z - ROYALTY + q * next_sale),
                z + p * (f - z - ROYALTY + q * next_sale),
                en + member * (ef - en - ROYALTY),
                ez + active_near * (ef - ez - ROYALTY),
                ez + active_far * (ef - ez - ROYALTY),
                n1 + member * (f1 - n1 - ROYALTY),
                z1 + active_near * (f1 - z1 - ROYALTY),
                z1 + active_far * (f1 - z1 - ROYALTY),
                n2 + member * (f2 - n2 - ROYALTY),
                z2 + active_near * (f2 - z2 - ROYALTY),
                z2 + active_far * (f2 - z2 - ROYALTY),
            )
        # A first-week purchase may defer another purchase. Repeated organic
        # revenue after the week of contact is estimated in both branches.
        sale = NET_PRICE + v[12] - v[0]
        momentum = .83 * (v[0] - v[2]) - ROYALTY
        n, h, k = self.trial_stats[group]
        trial_hear = (h + 64 * fresh * .92) / (n + 64)
        trial_order = (k + 80 * fresh * buy * .80) / (n + 80)
        trial_gap = (trial_hear - fresh) * (prev[0] - prev[1] - ROYALTY)
        trial_gap += (trial_order - fresh * buy) * (NET_PRICE + prev[12] - prev[0])
        trial_momentum = momentum + max(-5., min(5., trial_gap))
        member_delta = tuple(.77 * (v[k] - v[k + 2]) - ROYALTY for k in (3, 6, 9))
        out = sale, momentum, trial_momentum, member_delta
        self.cache[key] = out
        return out


def _scoring_effects(m):
    wa, wb = m.interest.beta, m.sale.beta
    price = [(sum(wa[j] for j in js), sum(wb[j] for j in js)) for js in P_STEPS]
    seen = sum(m.tier)
    noise = 1.0 / sqrt(1.0 + seen / 460.)
    # A little extra margin for prices with limited direct live evidence.
    cautions = [0.]
    for i, d in enumerate(PRICES[1:], 1):
        adj = sum(m.tier[j] / (1. + abs(PRICES[j] - d)) for j in range(1, len(PRICES)))
        cautions.append((.075 + .008 * d) / sqrt(1. + adj / 160.))
    return wa.__getitem__, wb.__getitem__, price, noise, cautions


def _choose(m, o, deadline):
    week = o['round']
    get_a, get_b, price, noise, cautions = _scoring_effects(m)
    horizon = Continuation(week, m.rates, m.follow.trials)
    out = {}
    rand = m.rng.random
    confidence_gap = .035 + .15 * noise
    random_control = (.074, .062, .048, .035, .027, .020, .014, 0.)[week-1]
    random_offer = (.185, .145, .095, .065, .05, .038, .02, 0.)[week-1]
    weak_probe = (.088, .055, .037, .023, .015, .010, .006, 0.)[week-1]
    trial_rate = (.033, .027, .018, .011, .008, .006, .004, 0.)[week-1]
    trials_left = (105, 95, 65, 42, 30, 22, 15, 0)[week-1]
    n_sent, dis, n_repeat, dis_repeat = m.disabled
    p_dis = (2.8 + dis)/(175 + n_sent)
    p_repeat_dis = (4.8 + dis_repeat)/(175 + n_repeat)
    # Estimate the cost of conditioning the audience to expect a discount.
    later = min(1.35, max(0., -.50*get_a(D1)-.31*get_a(D23)-.65*get_b(D1)-.48*get_b(D23)))
    early_price_test = (.032, .021, .013, .007, .004, 0., 0., 0.)[week-1]
    early_price_test *= 1./(1. + sum(m.tier[9:])/235.)
    for row_number, row in enumerate(o['listeners']):
        if row_number % 64 == 0 and perf_counter() >= deadline:
            break
        i, b, _, _, end, auth, ok = row
        if not (ok and auth) or (week <= 7 and i in m.panel) or rand() < random_control:
            continue
        u = m.users[i]
        show = m.prevshow[b]
        is_member = end >= week
        base = base_features(u, week, show)
        az = sum(map(get_a, base))
        bz = sum(map(get_b, base))
        p0, q0 = prob(az), prob(bz)
        rec = week - u.last
        lag = week - u.mlast
        group = int(u.heard >= 4) + 2 * int(u.paid > int(is_member))
        sale, listen, listen_trial, member_deltas = horizon.value(
            p0 * (.75 if rec <= 4 else .89) * (.79 if is_member else 1.), q0, group)
        a, r, c, p, h = effects(u, week, show)
        az += sum(map(get_a, a))
        bz += sum(map(get_b, a))
        a_theme = (az + sum(map(get_a, c)), az + sum(map(get_a, r)))
        b_theme = (bz + sum(map(get_b, c)), bz + sum(map(get_b, r)))
        repeat = lag <= 2
        cost = SEND_COST + (9 - week) * (.024 if lag == 1 else .009 if repeat else 0.)
        cost += (8 - week) * .55 * (p_repeat_dis if repeat else p_dis)
        min_gain = confidence_gap + (.08 * noise if repeat else 0.)
        if is_member:
            # Current listening only has value here via the next renewal.
            k = min(2, end - week)
            theme = int(a_theme[1] > a_theme[0])
            lift = prob(a_theme[theme]) - p0
            gain = lift * member_deltas[k] - cost
            if gain > -.18 and rand() < .20 * random_offer:
                theme = int(rand() < .5)
            elif gain < min_gain:
                continue
            out.setdefault((theme, 0, False), []).append(i)
            continue
        b0 = p0 * q0
        ap = sum(map(get_a, p))
        bp = sum(map(get_b, p))
        ah = sum(map(get_a, h))
        bh = sum(map(get_b, h))
        anchor = .04 + b0 * (1.75 + .12 * (8 - week))
        anchor += later * (8. * b0 + .092) * (1. if week < 7 else .75)
        baseline = b0 * sale + p0 * listen + cost
        options = []
        for theme in (0, 1):
            a_start = a_theme[theme]
            b_start = b_theme[theme]
            for k, d in enumerate(PRICES):
                da, db = price[k]
                if d:
                    da += ap
                    db += bp
                    if d >= 10:
                        da += ah
                        db += bh
                pa = prob(a_start + da)
                kept = pa * prob(b_start + db)
                gain = kept * (sale - .96 * d) + pa * listen - baseline
                if d:
                    gain -= anchor + cautions[k] + .0035 * d
                options.append((gain, theme, k, False))
        best_offer = max(options)
        best = best_offer
        trial_values = []
        if listen_trial > 0. and listen_trial > baseline + TRIAL_COST - .75:
            strength = sum(map(get_a, trial_features(u, week)))
            trial_penalty = .17 / sqrt(1 + m.ntrial / 160)
            for theme in (0, 1):
                pa = prob(a_theme[theme] + strength)
                gain = pa * listen_trial - baseline - TRIAL_COST - trial_penalty
                trial_values.append((gain, theme, 0, True))
            best = max(best, *trial_values)
        trial_probe = (
            trial_values and trials_left and rand() < trial_rate
            and max(trial_values)[0] > max(-2.18, best_offer[0] - 2.42)
        )
        if trial_probe:
            chosen = trial_values[int(rand() < .5)]
            trials_left -= 1
        elif early_price_test and lag>=2 and best[0]<1.6 and rand()<early_price_test:
            # Use a compact price grid for early comparisons. Reserve some
            # tests for substantial price changes, not just local perturbations.
            ix = m.rng.choice((5,7,8,9,9,9,9,9,10))
            v0, v1 = options[ix], options[len(PRICES)+ix]
            chosen = max(v0,v1) if rand()<.65 else m.rng.choice((v0,v1))
            if chosen[0] < max(-1.08, best[0]-1.6):
                if best[0]>min_gain: chosen=best
                else: continue
        elif best[0] >= min_gain:
            chosen = best
            if rand() < random_offer:
                # Spread early observations across themes and prices with
                # similar expected value, including under-tested discounts.
                budget = .58 + .42 * noise + .095 * max(0., best[0])
                alternatives = [z for z in options if z[0] >= max(-.36, best[0] - budget)]
                if alternatives:
                    if rand()<.35:
                        chosen = max(alternatives,key=lambda z: (-m.tier[z[2]], rand()))
                    else: chosen = m.rng.choice(alternatives)
        else:
            # Require a credible route to break-even before paying to explore.
            gross = max(0., best_offer[0] + baseline)
            optimistic = best_offer[0] + gross * (.48 + .70 * noise)
            if optimistic > -.10 and rand() < weak_probe:
                budget = .60 + .36 * noise
                alternatives = [z for z in options if z[0] >= max(-.65, best_offer[0] - budget)]
                if not alternatives:
                    continue
                chosen = m.rng.choice(alternatives)
            elif week <= 3 and rand() < .085 * weak_probe:
                # A small sample gives larger price changes a chance when
                # censored historical promotions tell us little about demand.
                theme = int(rand() < .5)
                ix = m.rng.choice((0, 3, 5, 7, 8, 9, 10))
                chosen = options[theme * len(PRICES) + ix]
            else:
                continue
        gain, theme, ix, trial = chosen
        out.setdefault((theme, PRICES[ix], trial), []).append(i)
    batches = []
    for (theme, discount, trial), ids in out.items():
        batch = {'ids': ids}
        if theme:
            batch['message'] = 'release'
        if discount:
            batch['discount_yuan'] = discount
        if trial:
            batch['trial'] = True
        batches.append(batch)
    return {'batches': batches}


_market = None


def decide(observation):
    global _market
    start = perf_counter()
    week = observation['round']
    if _market is None or week == 1 or week < _market.last_round:
        _market = Market(observation)
    if week == _market.last_round and _market.result is not None:
        return _market.result
    _market.opening(observation)
    _market.fit(start)
    _market.result = _choose(_market, observation, start + 2.58)
    return _market.result
