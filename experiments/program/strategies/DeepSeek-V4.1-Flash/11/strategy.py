import math

ITEMS = ['tee','shirt','jacket','trousers','skirt','vest']
NON_TEE = ['shirt','jacket','trousers','skirt','vest']
DEMOS = ['overview','fit','fabric','styling']
DEMO_NB = ['fit','fabric','styling']

REG = {'tee':99,'shirt':179,'jacket':329,'trousers':229,'skirt':169,'vest':139}
COST = {'tee':37,'shirt':76,'jacket':158,'trousers':94,'skirt':62,'vest':51}
INIT_RACK = {'tee':[180,250,135],'shirt':[112,174,94],'jacket':[48,85,49],'trousers':[105,144,75],'skirt':[84,125,68],'vest':[65,95,52]}
BASE_RETURN = {'tee':0.08,'shirt':0.16,'jacket':0.24,'trousers':0.27,'skirt':0.28,'vest':0.12}
DEMO_CONV = {
    'tee':{'overview':1.00,'fit':0.98,'fabric':1.08,'styling':1.02},
    'shirt':{'overview':1.00,'fit':1.15,'fabric':1.08,'styling':1.04},
    'jacket':{'overview':1.00,'fit':1.12,'fabric':1.10,'styling':1.18},
    'trousers':{'overview':1.00,'fit':1.16,'fabric':1.04,'styling':1.08},
    'skirt':{'overview':1.00,'fit':1.10,'fabric':1.04,'styling':1.18},
    'vest':{'overview':1.00,'fit':0.98,'fabric':1.12,'styling':1.16},
}
DEMO_RET = {
    'tee':{'overview':1.00,'fit':0.92,'fabric':0.85,'styling':0.98},
    'shirt':{'overview':1.00,'fit':0.75,'fabric':0.85,'styling':0.96},
    'jacket':{'overview':1.00,'fit':0.82,'fabric':0.82,'styling':0.98},
    'trousers':{'overview':1.00,'fit':0.68,'fabric':0.90,'styling':0.98},
    'skirt':{'overview':1.00,'fit':0.75,'fabric':0.90,'styling':0.97},
    'vest':{'overview':1.00,'fit':0.92,'fabric':0.82,'styling':0.96},
}
PAIR_BASE = 0.45
PAIR_DEMO = {'overview':0.94,'fit':1.00,'fabric':1.00,'styling':1.10}
PAIR_COMPAT = {}
def _pk(a,b):
    if a<=b:
        return a+'|'+b
    return b+'|'+a
def _sc(a,b,v):
    PAIR_COMPAT[_pk(a,b)] = v
_sc('tee','shirt',0.95)
_sc('tee','jacket',1.00)
_sc('tee','trousers',1.03)
_sc('tee','skirt',1.08)
_sc('tee','vest',1.05)
_sc('shirt','jacket',1.05)
_sc('shirt','trousers',1.12)
_sc('shirt','skirt',0.98)
_sc('shirt','vest',1.05)
_sc('jacket','trousers',1.10)
_sc('jacket','skirt',1.02)
_sc('jacket','vest',0.98)
_sc('trousers','skirt',1.00)
_sc('trousers','vest',1.02)
_sc('skirt','vest',1.08)

def _item_mu():
    total = float(sum(INIT_RACK['tee']))
    base = float(REG['tee'])
    out = [0.0]
    for it in ITEMS[1:]:
        st = float(sum(INIT_RACK[it]))
        out.append(0.90*math.log(st/total) - 0.10*math.log(float(REG[it])/base))
    return out

QMAP = {
    'tee':[1.00,0.05,0.10],
    'shirt':[0.10,1.00,0.05],
    'jacket':[0.05,0.50,0.20],
    'trousers':[0.50,0.80,0.10],
    'skirt':[0.10,0.10,1.00],
    'vest':[0.60,0.10,0.80],
}

D = 13
MU = [-4.10] + _item_mu() + [0.0,0.0,0.0,math.log(PAIR_BASE),-1.50,0.50]
SIG = [1.30,0.55,0.55,0.55,0.55,0.55,0.55,0.30,0.30,0.30,0.65,0.75,0.45]
PREC = [1.0/(s*s) for s in SIG]
PVAR = [s*s for s in SIG]

def _clip(x,lo,hi):
    if x<lo:
        return lo
    if x>hi:
        return hi
    return x

def _dot(a,b):
    s = 0.0
    for i in range(len(a)):
        s += a[i]*b[i]
    return s

def _solve(A,b):
    n = len(b)
    M = []
    for i in range(n):
        row = [float(A[i][j]) for j in range(n)]
        row.append(float(b[i]))
        M.append(row)
    for c in range(n):
        p = c
        best = abs(M[c][c])
        for r in range(c+1,n):
            v = abs(M[r][c])
            if v>best:
                best = v
                p = r
        if best<1e-12:
            M[c][c] += 1e-8
        if p!=c:
            M[c],M[p] = M[p],M[c]
        pv = M[c][c]
        if abs(pv)<1e-18:
            pv = 1e-18
        for j in range(c,n+1):
            M[c][j] /= pv
        for r in range(n):
            if r==c:
                continue
            fac = M[r][c]
            if fac==0.0:
                continue
            for j in range(c,n+1):
                M[r][j] -= fac*M[c][j]
    return [M[i][n] for i in range(n)]

def _parse_rack(obs):
    src = obs.get('rack') or {}
    out = {}
    for it in ITEMS:
        v = src.get(it)
        row = [0,0,0]
        if isinstance(v,dict):
            row = [int(v.get('S',0)),int(v.get('M',0)),int(v.get('L',0))]
        elif isinstance(v,(list,tuple)):
            for i in range(3):
                if i<len(v):
                    row[i] = int(v[i])
        out[it] = row
    return out

def _arr(item,pair):
    if pair:
        return [item,pair]
    return [item]

def _peer_avg(obs):
    pp = obs.get('peer_prices_yuan') or []
    vals = []
    for z in pp:
        try:
            v = float(z)
            if v>0.0:
                vals.append(v)
        except Exception:
            pass
    if vals:
        return sum(vals)/float(len(vals))
    feat = obs.get('featured','tee')
    return float(REG.get(feat,REG['tee']))

def _dlog(item,pair,demo):
    arr = _arr(item,pair)
    v = 0.0
    for it in arr:
        v += math.log(DEMO_CONV[it].get(demo,1.0))
    v /= float(len(arr))
    if pair:
        v += math.log(PAIR_COMPAT.get(_pk(item,pair),1.0))
        v += math.log(PAIR_DEMO.get(demo,1.0))
    return v

def _single_ret(it,demo):
    r = BASE_RETURN[it]*DEMO_RET[it].get(demo,1.0)
    return _clip(r,0.005,0.60)

def _ret(item,pair,demo,df):
    r1 = _single_ret(item,demo)
    if pair:
        r2 = _single_ret(pair,demo)
        union = 1.0-(1.0-r1)*(1.0-r2)
        r = 0.70*union + 0.30*max(r1,r2)
    else:
        r = r1
    r *= 1.0 + 0.65*_clip(df,0.0,0.50)
    return _clip(r,0.005,0.75)

def _enc(item,pair,demo,paid,peer):
    reg = REG[item] + (REG[pair] if pair else 0)
    cost = COST[item] + (COST[pair] if pair else 0)
    x = [0.0]*D
    x[0] = 1.0
    arr = _arr(item,pair)
    n = float(len(arr))
    w = 1.0/n
    for it in arr:
        x[1+ITEMS.index(it)] += w
    if demo!='overview':
        x[7+DEMO_NB.index(demo)] = 1.0
    if pair:
        x[10] = 1.0
    x[11] = math.log(_clip(float(paid)/float(reg),0.25,2.0))
    x[12] = math.log(_clip(float(peer)*n/max(1.0,float(paid)),0.25,4.0))
    return x,reg,cost

def _pois(lam,cap):
    if cap<=0 or lam<=0.0:
        return 0.0
    cf = float(cap)
    if lam>cf+5.0*math.sqrt(cf+2.0)+6.0:
        return cf
    if lam+5.0*math.sqrt(lam+1.0)+6.0<cf:
        return lam
    term = math.exp(-lam)
    cdf = term
    ex = 0.0
    for k in range(1,cap):
        term *= lam/float(k)
        cdf += term
        ex += float(k)*term
    tail = 1.0-cdf
    if tail<0.0:
        tail = 0.0
    ex += cf*tail
    return ex

def _orders(lam,item,pair,rack,w):
    if lam<=0.0:
        return 0.0
    tot = 0.0
    for si in range(3):
        cap = rack[item][si]
        if pair:
            c2 = rack[pair][si]
            if c2<cap:
                cap = c2
        if cap>0:
            tot += _pois(lam*w[si],cap)
    return tot

def _size_w(st):
    c = st['sizes']
    s = c[0]+c[1]+c[2]
    if s<=0.0:
        return [0.306,0.450,0.244]
    return [c[0]/s,c[1]/s,c[2]/s]

def _obj(beta,recs):
    val = 0.0
    for i in range(D):
        z = (beta[i]-MU[i])/SIG[i]
        val -= 0.5*z*z
    for rc in recs:
        eta = _clip(rc['off']+_dot(rc['x'],beta),-25.0,16.0)
        mu = math.exp(eta)
        val += rc['w']*(rc['y']*eta-mu)
    return val

def _fit(recs):
    if not recs:
        return MU[:], [1.4*s*s for s in SIG]
    beta = MU[:]
    for _ in range(12):
        g = [0.0]*D
        H = [[0.0]*D for _ in range(D)]
        for i in range(D):
            g[i] = -(beta[i]-MU[i])*PREC[i]
            H[i][i] = PREC[i]
        for rc in recs:
            x = rc['x']
            eta = _clip(rc['off']+_dot(x,beta),-25.0,16.0)
            mu = math.exp(eta)
            w = rc['w']
            y = rc['y']
            for i in range(D):
                xi = x[i]
                if xi==0.0:
                    continue
                g[i] += w*(y-mu)*xi
                for j in range(D):
                    xj = x[j]
                    if xj!=0.0:
                        H[i][j] += w*mu*xi*xj
        step = _solve(H,g)
        base = _obj(beta,recs)
        scale = 1.0
        ok = False
        for _ls in range(10):
            cand = [beta[i]+scale*step[i] for i in range(D)]
            if _obj(cand,recs)>=base:
                beta = cand
                ok = True
                break
            scale *= 0.5
        if not ok:
            break
        mx = 0.0
        for i in range(D):
            v = abs(scale*step[i])
            if v>mx:
                mx = v
        if mx<1e-6:
            break
    hp = PREC[:]
    for rc in recs:
        x = rc['x']
        eta = _clip(rc['off']+_dot(x,beta),-25.0,16.0)
        mu = math.exp(eta)
        w = rc['w']
        for i in range(D):
            xi = x[i]
            if xi!=0.0:
                hp[i] += w*mu*xi*xi
    var = [1.35/hp[i] for i in range(D)]
    return beta,var

def _new_state():
    tot=[0.0,0.0,0.0]
    for it in ITEMS:
        for si in range(3):
            tot[si]+=float(INIT_RACK[it][si])
    s=tot[0]+tot[1]+tot[2]
    if s<=0.0:
        s=1.0
    return {'recs':[],'sizes':[18.0*tot[i]/s for i in range(3)],'qscore':[0.0,0.0,0.0],'boost':{it:0.0 for it in ITEMS},'pending':None,'prev_action':None,'prev_obs':None}

def _upd_q(st,q,online):
    traffic=max(250.0,float(online or 0))
    qs=st['qscore']
    for j in range(3):
        v=float(q[j]) if j<len(q) else 0.0
        qs[j]=0.80*qs[j]+v*1000.0/traffic
    raw={}
    for it in ITEMS:
        mp=QMAP[it]
        den=mp[0]+mp[1]+mp[2]
        raw[it]=(mp[0]*qs[0]+mp[1]*qs[1]+mp[2]*qs[2])/den
    mean=sum(raw[it] for it in ITEMS)/float(len(ITEMS))
    for it in ITEMS:
        st['boost'][it]=_clip(0.0022*(raw[it]-mean),-0.25,0.25)

def _ingest(st,obs,rcpt):
    pend=st.get('pending')
    if pend is None or not rcpt:
        return
    orders=int(rcpt.get('orders',0) or 0)
    sz=rcpt.get('orders_by_size') or [0,0,0]
    sizes=[int(sz[i]) if i<len(sz) else 0 for i in range(3)]
    caps=pend.get('caps',[0,0,0])
    hit=False
    for si in range(3):
        if int(caps[si])>0 and sizes[si]>=int(caps[si]):
            hit=True
            break
    st['recs'].append({'x':pend['x'],'off':pend['known']+pend['log_exposure'],'y':float(orders),'w':0.35 if hit else 1.0})
    for si in range(3):
        st['sizes'][si]+=float(sizes[si])
    sq=rcpt.get('size_questions') or [0,0,0]
    for si in range(3):
        if si<len(sq):
            st['sizes'][si]+=0.08*float(sq[si])
    q=rcpt.get('questions') or [0,0,0]
    po=st.get('prev_obs') or obs
    _upd_q(st,q,po.get('online',0))

def _qboost(st,item,pair):
    arr=_arr(item,pair)
    s=0.0
    for it in arr:
        s+=st['boost'].get(it,0.0)
    return s/float(len(arr))

def _prices(reg, peer):
    base = float(reg)
    peer = float(peer)
    vals = set()
    for f in (0.55, 0.60, 0.64, 0.68, 0.72, 0.76, 0.80, 0.84, 0.87, 0.90, 0.93, 0.96, 0.98, 1.00):
        v = int(round(base * f))
        if v >= 1:
            vals.add(v)
    for f in (0.75, 0.82, 0.88, 0.94, 0.98, 1.02, 1.06):
        v = int(round(peer * f))
        if v >= 1:
            vals.add(v)
    for c in (base, peer, base * 0.90, base * 0.80, base * 0.70):
        cc = int(round(c))
        for d in (-2, -1, 0, 1, 2):
            v = cc + d
            if v >= 1 and v <= int(base * 1.08) + 3:
                vals.add(v)
    if not vals:
        vals.add(1)
    return sorted(vals)

def _act(item, pair, demo, paid):
    reg = REG[item] + (REG[pair] if pair else 0)
    paid = int(max(1, paid))
    if paid <= reg:
        lp = int(reg)
        cp = int(reg - paid)
    else:
        lp = paid
        cp = 0
    if cp >= lp:
        cp = lp - 1
    a = {'item': item, 'demo': demo, 'price_yuan': int(lp), 'coupon_yuan': int(cp)}
    if pair:
        a['pair'] = pair
    return a

def _vv(var, x):
    s = 0.0
    for i in range(D):
        xi = x[i]
        if xi != 0.0:
            s += xi * xi * var[i]
    return s

def decide(obs):
    global _STATE
    if not isinstance(obs, dict):
        obs = {}
    rnd = int(obs.get('round', 1) or 1)
    if _STATE is None or rnd <= 1:
        _STATE = _new_state()
    st = _STATE
    rcpt = obs.get('receipt') or {}
    if st.get('pending') is not None and rcpt:
        _ingest(st, obs, rcpt)
    rack = _parse_rack(obs)
    peer = _peer_avg(obs)
    online = float(obs.get('online', 0) or 0)
    newv = float(obs.get('new_visitors', 0) or 0)
    logexp = math.log(max(10.0, online + newv))
    beta, var = _fit(st['recs'])
    sw = _size_w(st)
    prev = st.get('prev_action')
    pitem = prev.get('item') if prev else None
    ppair = prev.get('pair') if prev else None
    pdemo = prev.get('demo') if prev else None
    explore = max(0.04, 0.30 * (1.0 - float(rnd) / 24.0))
    best = None
    bestval = -1e300
    for item in ITEMS:
        popts = [None] + [p for p in ITEMS if p != item]
        for pair in popts:
            for demo in DEMOS:
                known = _dlog(item, pair, demo) + _qboost(st, item, pair)
                reg = REG[item] + (REG[pair] if pair else 0)
                for paid in _prices(reg, peer):
                    x, reg, cost = _enc(item, pair, demo, paid, peer)
                    eta = known + _dot(beta, x)
                    vv = max(0.0, _vv(var, x))
                    lam = math.exp(_clip(eta + logexp + 0.20 * vv, -22.0, 15.0))
                    ordm = _orders(lam, item, pair, rack, sw)
                    if ordm <= 1e-12:
                        continue
                    df = 0.0
                    if paid <= reg and reg > 0:
                        df = float(reg - paid) / float(reg)
                    ret = _ret(item, pair, demo, df)
                    contrib = (1.0 - ret) * (0.97 * float(paid) - float(cost)) - 8.0 - 14.0 * ret
                    val = ordm * contrib
                    sd = math.sqrt(vv)
                    lamo = math.exp(_clip(eta + logexp + 0.20 * vv + 0.45 * sd, -22.0, 15.0))
                    ordo = _orders(lamo, item, pair, rack, sw)
                    if contrib > 0.0 and ordo > ordm:
                        val += explore * (ordo - ordm) * contrib
                    if prev is not None and item == pitem and pair == ppair and demo == pdemo:
                        val *= 1.0005
                    if val > bestval:
                        bestval = val
                        best = (item, pair, demo, paid, x, known, reg, cost)
    if best is None:
        item = 'tee'
        pair = None
        demo = 'overview'
        paid = REG[item]
        x, reg, cost = _enc(item, pair, demo, paid, peer)
        best = (item, pair, demo, paid, x, _dlog(item, pair, demo), reg, cost)
    item, pair, demo, paid, x, known, reg, cost = best
    act = _act(item, pair, demo, paid)
    caps = [0, 0, 0]
    for si in range(3):
        cap = rack[item][si]
        if pair:
            c2 = rack[pair][si]
            if c2 < cap:
                cap = c2
        caps[si] = int(cap)
    st['pending'] = {'x': x, 'known': known, 'log_exposure': logexp, 'caps': caps, 'action': act}
    st['prev_action'] = act
    st['prev_obs'] = obs
    return act

_STATE = None
