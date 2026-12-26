import math

# Online hotel revenue-management strategy. Standard library only.

_N0, _N1 = 15, 24
_INIT = {15:80,16:80,17:120,18:100,19:60,20:50,21:80,22:110,23:70,24:50}
_DIM = 17
_ALLOWED_RATE_KEYS = set(str(i) for i in range(_N0,_N1+1))

_S = {}

def _reset():
    _S.clear()
    _S.update({
        'pending': {},          # business day -> price/capacity snapshot at submission
        'hist': [],             # demand samples
        'proj': {},             # remembered project negotiation state
        'dead': set(),
        'fee_factor': 0.15,     # fraction of deposit retained as release fee
        'fee_lb': 0.0,           # empirically accepted fee/deposit ratio
        'fee_ub': 0.30,          # empirically rejected fee/deposit ratio
        'exact_signs': 0,
        'exact_revises': 0,
        'exact_lost': 0,
        'qs': [],               # (kind, confirmed fraction, signed room-nights, index)
        'fee_problem': False,
        'last_day': 0,
    })

def _clamp(v, lo, hi):
    try:
        v = float(v)
    except Exception:
        return lo
    if v < lo: return lo
    if v > hi: return hi
    return v

def _int(v, default=0):
    try:
        return int(v)
    except Exception:
        return default

def _peer_mean(entry):
    ps = entry.get('peers') if isinstance(entry, dict) else None
    if isinstance(ps, (list, tuple)) and ps:
        vals = [_int(x, 0) for x in ps]
        vals = [x for x in vals if x > 0]
        if vals:
            return sum(vals) / float(len(vals))
    return 648.0

def _initial_booked(): return _INIT

def _theta0():
    # Intercept, 9 night effects, lead and lead^2, bulletin log, price slope,
    # extra penalty above peers, curvature, day trend.
    ratios = [math.log(_INIT[n] / 80.0) for n in range(_N0,_N1+1)]
    return [2.65] + ratios[1:] + [-0.30, -0.30, 1.0, -2.2, -1.0, -0.5, 0.0]

def _lam():
    return [2.0] + [1.0]*9 + [2.0,2.0,5.0,1.2,1.5,2.0,2.0]

def _features(day, night, price, peer, index):
    peer = max(1.0, float(peer))
    x = (float(price) - peer) / peer
    lead = max(0, int(night) - int(day)) / 10.0
    try:
        li = math.log(max(1.0, float(index)) / 100.0)
    except Exception:
        li = 0.0
    f = [1.0]
    for n in range(_N0+1, _N1+1):
        f.append(1.0 if int(night) == n else 0.0)
    f += [lead, lead*lead, li, x, max(0.0,x), x*x, float(day)/24.0]
    return f

def _solve(A, b):
    k = len(b)
    M = [list(A[i]) + [b[i]] for i in range(k)]
    for c in range(k):
        piv = c
        for r in range(c+1,k):
            if abs(M[r][c]) > abs(M[piv][c]): piv = r
        if abs(M[piv][c]) < 1e-9:
            return None
        if piv != c: M[c], M[piv] = M[piv], M[c]
        pv = M[c][c]
        for j in range(c,k+1): M[c][j] /= pv
        for r in range(k):
            if r == c: continue
            fac = M[r][c]
            if abs(fac) > 1e-12:
                for j in range(c,k+1):
                    M[r][j] -= fac*M[c][j]
    return [M[i][k] for i in range(k)]

def _fit_model():
    th0, lam = _theta0(), _lam()
    k = _DIM
    A = [[0.0]*k for _ in range(k)]
    b = [lam[i]*th0[i] for i in range(k)]
    for i in range(k): A[i][i] += lam[i]
    hist = _S['hist'][-400:]
    for s in hist:
        try:
            f = _features(s['day'], s['night'], s['price'], s['peer'], s['index'])
            cap = int(s['cap']); y = int(s['y'])
            if cap <= 0: continue
            if s.get('cens'):
                t = math.log(min(600.0, cap*1.25 + 0.5))
                w = 0.30
            else:
                t = math.log(y + 0.5)
                w = 0.75 if y == 0 else 1.0
            # Older observations get slightly less weight.
            w *= 0.85 + 0.15*min(1.0, s['day']/10.0)
            for i in range(k):
                fi = w*f[i]
                b[i] += fi*t
                Ai = A[i]
                for j in range(k): Ai[j] += fi*f[j]
        except Exception:
            continue
    th = _solve(A,b)
    if th is None or len(th) != k: return th0
    # Keep the response economically plausible even with sparse/noisy data.
    th[0] = _clamp(th[0], 0.0, 6.0)
    for i in range(1,10): th[i] = _clamp(th[i], -2.2, 3.0)
    for i in (10,11): th[i] = _clamp(th[i], -4.0, 4.0)
    th[12] = _clamp(th[12], 0.0, 3.0)
    th[13] = _clamp(th[13], -10.0, -1.2)  # price elasticity
    th[14] = _clamp(th[14], -10.0, 2.0)
    th[15] = _clamp(th[15], -5.0, 2.0)
    th[16] = _clamp(th[16], -3.0, 3.0)
    # Make sure the derivative around a 30% premium remains negative.
    slope = th[13] + th[14] + 0.6*th[15]
    if slope > -1.0:
        th[13] -= (-1.0 - slope)
    return th

def _predict(th, day, night, price, peer, index):
    try:
        f = _features(day, night, price, peer, index)
        z = sum(th[i]*f[i] for i in range(_DIM))
        z = _clamp(z, -2.0, 6.18)
        return min(500.0, math.exp(z))
    except Exception:
        return 12.0

def _q_estimate(kind, index):
    base = None
    num = den = 0.0
    for k,q,w,_ in _S['qs']:
        if k == kind:
            num += q*max(1,w); den += max(1,w)
    if den >= 2: base = num/den
    if base is None:
        num = den = 0.0
        for _,q,w,_ in _S['qs']:
            num += q*max(1,w); den += max(1,w)
        if den >= 2: base = num/den
    if base is None: base = 0.72
    return _clamp(base + 0.0015*(float(index)-100.0), 0.25, 0.95)

def _counter_of(q, pr):
    r = q.get('reply')
    if not isinstance(r, dict): r = pr.get('last_reply')
    if isinstance(r, dict) and r.get('status') == 'counter':
        return {
            'status':'counter', 'rate':_int(r.get('rate'),1),
            'deposit':_int(r.get('deposit'),0),
            'list_day':_int(r.get('list_day'),1),
            'review_by':_int(r.get('review_by'),1),
        }
    return None

def _process_receipt(obs, day):
    rc = obs.get('receipt')
    if not isinstance(rc, dict) or not rc: return
    pday = _int(rc.get('day'), day-1)
    pend = _S['pending'].get(pday)
    idx = _int((obs.get('bulletin') or {}).get('index'),100)
    if pend and isinstance(rc.get('pickup'), (list,tuple)):
        rates = pend.get('rates',{}); caps = pend.get('cap',{}); peers = pend.get('peers',{})
        pidx = pend.get('index',100)
        for j,y0 in enumerate(rc['pickup']):
            n = _N0+j
            if n not in rates or n not in caps: continue
            cap = max(0,_int(caps.get(n),0))
            if cap <= 0: continue
            y = _clamp(_int(y0,0), 0, cap)
            _S['hist'].append({
                'day':pday,'night':n,'price':_int(rates.get(n),648),
                'peer':peers.get(n,648.0),'index':pidx,'cap':cap,
                'y':int(y),'cens':(y >= cap and cap > 1),
            })
    offers = pend.get('offers',[]) if pend else []
    off_by_id = {}
    for o in offers:
        if isinstance(o,dict) and isinstance(o.get('id'),str): off_by_id[o['id']] = o
    evs = rc.get('actions')
    if not isinstance(evs,(list,tuple)): return
    for e in evs:
        if not isinstance(e,dict): continue
        gid = e.get('id'); st = e.get('status')
        if not isinstance(gid,str): continue
        pr = _S['proj'].setdefault(gid,{})
        pr['kind'] = pr.get('kind') or (e.get('kind') if isinstance(e.get('kind'),str) else '')
        off = off_by_id.get(gid)
        if st in ('elsewhere','expired'):
            _S['dead'].add(gid); pr['dead'] = True
            if st == 'elsewhere':
                cand = off if (off and off.get('firm')) else pr.get('active_offer')
                ctr = pr.get('offer_counter') or pr.get('counter')
                if cand and ctr and _exact_conditions(cand,ctr):
                    _S['exact_lost'] += 1
                    r = _fee_ratio(cand)
                    if r is not None:
                        _S['fee_ub'] = min(_S['fee_ub'], max(0.0,r-0.01))
                        _update_fee()
        elif st == 'signed':
            pr['active_offer'] = None
            pr['signed'] = True; pr['dead'] = True; _S['dead'].add(gid)
            so = e.get('offer') if isinstance(e.get('offer'),dict) else {}
            pr['signed_offer'] = so
            ctr = pr.get('offer_counter')
            if ctr and _exact_conditions(so,ctr):
                _S['exact_signs'] += 1
                r = _fee_ratio(so)
                if r is not None:
                    _S['fee_lb'] = max(_S['fee_lb'], r)
                    # An accepted fee proves the buyer will tolerate at least r.
                    # Keep probing gradually upward; a later revise/elsewhere
                    # establishes the upper bound without losing more offers.
                    _S['fee_ub'] = min(1.0, max(_S['fee_ub'], r + 0.20))
                    _update_fee()
                    _S['fee_factor'] = min(_S['fee_ub'], max(_S['fee_lb'] + 0.10, _S['fee_factor']))
        elif st == 'confirmed':
            so = pr.get('signed_offer') or {}
            sr = so.get('rooms') if isinstance(so.get('rooms'),(list,tuple)) else []
            cr = e.get('rooms') if isinstance(e.get('rooms'),(list,tuple)) else []
            tot = sum(max(0,_int(x,0)) for x in sr)
            con = sum(max(0,_int(x,0)) for x in cr)
            if tot > 0:
                qf = _clamp(con/float(tot),0.0,1.0)
                _S['qs'].append((pr.get('kind',''),qf,tot,idx))
            rel = max(0,tot-con)
            dep = max(0,_int(so.get('deposit'),0))
            charged = max(0,_int(so.get('fee'),0))
            expected = charged*rel*100
            got = max(0,_int(e.get('fee_fen'),0))
            if expected > 0 and got < expected:
                eff = got/float(dep*rel*100) if dep*rel > 0 else 0.0
                _S['fee_ub'] = min(_S['fee_ub'], max(0.0,eff))
                _S['fee_lb'] = min(_S['fee_lb'], _S['fee_ub'])
                _update_fee()
            if rel > 0 and charged > 0 and got > 0:
                eff = got/float(dep*rel*100) if dep*rel > 0 else 0.0
                if eff > _S['fee_lb']: _S['fee_lb'] = min(1.0,eff)
                _update_fee()
        elif st in ('reply','revise'):
            rep = e.get('reply') if isinstance(e.get('reply'),dict) else None
            if rep:
                pr['last_reply'] = rep
                if rep.get('status') == 'counter':
                    pr['counter'] = {
                        'status':'counter','rate':_int(rep.get('rate'),1),
                        'deposit':_int(rep.get('deposit'),0),
                        'list_day':_int(rep.get('list_day'),1),
                        'review_by':_int(rep.get('review_by'),1),
                    }
            if st == 'revise':
                pr['held_offer'] = None
                ctr = pr.get('offer_counter')
                cand = off if (off and off.get('firm')) else pr.get('active_offer')
                ctr = pr.get('offer_counter') or pr.get('counter')
                if cand and ctr and _exact_conditions(cand,ctr):
                    _S['exact_revises'] += 1
                    # If exact commercial terms were still returned, the retention
                    # fee is the most plausible unobserved acceptance condition.
                    r = _fee_ratio(cand)
                    if r is not None:
                        _S['fee_ub'] = min(_S['fee_ub'], max(0.0,r-0.01))
                        _update_fee()
                pr['active_offer'] = None
        elif st == 'reviewed':
            pr['reviewed'] = True
        elif st == 'held':
            pr['held_offer'] = True
            if off and off.get('firm'): pr['active_offer'] = off
        elif st == 'released':
            pr['active_offer'] = None
            pr['held_offer'] = None
        elif st == 'unavailable':
            pr['unavailable'] = True
    # Bound memory.
    if len(_S['hist']) > 500: _S['hist'] = _S['hist'][-500:]
    for k in list(_S['pending']):
        if k < day-3: del _S['pending'][k]

def _fee_ratio(off):
    try:
        dep = max(0,_int(off.get('deposit'),0))
        if dep <= 0: return None
        return _clamp(max(0,_int(off.get('fee'),0))/float(dep),0.0,1.0)
    except Exception:
        return None

def _update_fee():
    lb = _clamp(_S.get('fee_lb',0.0),0.0,1.0)
    ub = _clamp(_S.get('fee_ub',0.5),0.0,1.0)
    if ub < lb: ub = lb
    _S['fee_factor'] = _clamp(0.5*(lb+ub),0.0,1.0)

def _exact_conditions(off, ctr):
    try:
        return (off.get('rate',10**9) <= _int(ctr.get('rate'),10**9) and
                off.get('deposit',10**9) <= _int(ctr.get('deposit'),10**9) and
                off.get('until',0) >= _int(ctr.get('review_by'),0) and
                off.get('release',0) >= _int(ctr.get('list_day'),0) and
                sum(max(0,_int(x,0)) for x in off.get('rooms',[])) > 0)
    except Exception:
        return False

def _cont_value(night, day, entry, index, th, inquiries, cap, firm_ids):
    peer = _peer_mean(entry)
    vbase = max(0.0, 0.89*peer - 95.0)
    future_index = 0.65*float(index) + 35.0
    F = 0.0
    last = min(int(night),24)
    for dd in range(int(day)+1,last+1):
        F += _predict(th,dd,night,peer,peer,future_index)
    rho = min(1.0, F/max(1.0,float(cap))) if cap > 0 else 0.0
    V = vbase*rho
    # Option value of future group business not yet reserved.
    best, cnt = 0.0, 0
    for q in inquiries:
        gid = q.get('id')
        if gid in firm_ids or gid in _S['dead'] or q.get('held'): continue
        first = _int(q.get('first'),99); rr = q.get('rooms')
        if not isinstance(rr,(list,tuple)): continue
        if night < first or night >= first+len(rr): continue
        ctr = _counter_of(q,_S['proj'].get(gid,{}))
        rate = _int(ctr.get('rate'),_int(q.get('target'),648)) if ctr else _int(q.get('target'),648)
        dep = _int(ctr.get('deposit'),rate/2) if ctr else rate*0.5
        vg = 0.98*rate - 95.0 + 0.25*min(dep,rate)
        if vg > best: best = vg
        cnt += 1
    if cnt:
        V = max(V, 0.22*best*min(1.0,cnt/2.0))
    return _clamp(V,0.0,750.0)

def _terms(q, day, pr):
    opened = _int(q.get('opened'),1); close = _int(q.get('close'),24)
    first = _int(q.get('first'),25); target = max(1,_int(q.get('target'),648))
    lo = max(day,opened)
    hi = min(close,first-1,24)
    if lo > hi or first <= day or close < day: return None
    reply = q.get('reply') if isinstance(q.get('reply'),dict) else pr.get('last_reply')
    status = reply.get('status') if isinstance(reply,dict) else None
    ff = _S['fee_factor']
    ctr = _counter_of(q,pr)
    if ctr:
        rate = _clamp(_int(ctr.get('rate'),target),1,3000)
        dep = _clamp(_int(ctr.get('deposit'),0),0,rate)
        fee = int(dep*ff)
        rb = _int(ctr.get('review_by'),lo); ld = _int(ctr.get('list_day'),lo)
        until = int(min(hi,max(lo,rb)))
        release = int(min(hi,max(until,ld)))
        if release < until: release = until
        firm = True
    elif status == 'firm':
        rate = target
        dep = rate
        fee = int(dep*ff)
        until = int(min(hi,max(lo,day+4)))
        release = hi
        firm = True
    elif status == 'terms':
        a = _int(pr.get('terms_attempts'),0)
        rate = max(1,int(target*(0.92 - 0.04*min(a,3))))
        dep = int(rate*0.40)
        fee = int(dep*ff)
        until = hi; release = hi
        firm = (hi-day <= 1 or a >= 2)
    else:
        if hi-day <= 1:
            rate = target; dep = rate; fee = int(dep*ff)
            until = hi; release = hi; firm = True
        else:
            rate = target
            dep = int(rate*0.50)
            fee = int(dep*ff)
            until = hi; release = hi; firm = False
    fee = int(_clamp(fee,0,dep))
    dep = int(_clamp(dep,0,rate))
    until = int(_clamp(until,max(lo,1),hi))
    release = int(_clamp(max(release,until),max(until,day),hi))
    if not (0 <= fee <= dep <= rate): return None
    if not (opened <= until <= close and until <= release < first and until >= day): return None
    return {'firm':bool(firm),'rate':int(rate),'deposit':int(dep),
            'fee':int(fee),'until':until,'release':release,
            'status':status or 'none','counter':ctr}

def _inq_value(q):
    ctr = _counter_of(q,_S['proj'].get(q.get('id'),{}))
    if ctr:
        rate = _int(ctr.get('rate'),_int(q.get('target'),648))
        dep = _int(ctr.get('deposit'),0)
    else:
        rate = _int(q.get('target'),648); dep = rate*0.5
    return 0.98*rate - 95.0 + 0.30*min(dep,rate)

def _make_offers(obs, day, board, inquiries, free, index, th):
    # Precompute marginal opportunity values for every sellable night.
    V = {}; resale = {}
    for n,e in board.items():
        V[n] = _cont_value(n,day,e,index,th,inquiries,max(0,free.get(n,0)),set())
        resale[n] = 0.45*max(0.0,0.89*_peer_mean(e)-95.0)
    plans = []
    for q in inquiries:
        if not isinstance(q,dict): continue
        gid = q.get('id')
        if not isinstance(gid,str) or gid in _S['dead']: continue
        if q.get('held'): continue
        pr = _S['proj'].setdefault(gid,{})
        if pr.get('signed') or pr.get('dead'): continue
        pr['kind'] = q.get('kind','') or pr.get('kind','')
        t = _terms(q,day,pr)
        if not t: continue
        rep = q.get('reply') if isinstance(q.get('reply'),dict) else pr.get('last_reply')
        ctr = t['counter']
        key = (t['firm'],t['rate'],t['deposit'],t['fee'],t['until'],t['release'],
               rep.get('status') if isinstance(rep,dict) else None,
               _int(ctr.get('rate'),0) if ctr else 0,
               _int(ctr.get('deposit'),0) if ctr else 0,
               _int(ctr.get('list_day'),0) if ctr else 0,
               _int(ctr.get('review_by'),0) if ctr else 0,
               _int(pr.get('terms_attempts'),0))
        last_day = _int(pr.get('last_sent_day'),-99)
        if pr.get('last_sent_key') == key and day - last_day <= 1:
            continue
        plans.append((q,pr,t,key))
    def skey(item):
        q,pr,t,key = item
        urgency = q.get('close',24)
        return (0 if t['firm'] else 1, -_inq_value(q), _int(urgency,24), q.get('id',''))
    plans.sort(key=skey)
    offers = []; firm_ids = set(); intents = 0
    for q,pr,t,key in plans:
        gid = q['id']; first = _int(q.get('first'),25)
        reqs = q.get('rooms')
        if not isinstance(reqs,(list,tuple)) or len(reqs)<2 or len(reqs)>4: continue
        qhat = _q_estimate(q.get('kind',''),index)
        gv_nom = (qhat*max(0.0,0.98*t['rate']-95.0) +
                  (1.0-qhat)*t['fee'])
        rooms = []
        for i,req0 in enumerate(reqs):
            n = first+i
            req = max(0,_int(req0,0))
            avail = max(0,free.get(n,0))
            take = min(req,avail)
            gv = gv_nom + (1.0-qhat)*resale.get(n,150.0)
            vv = V.get(n,350.0)
            if gv < 0.62*vv:
                take = int(take*_clamp(gv/max(1.0,vv),0.0,1.0)*0.60)
            rooms.append(max(0,int(take)))
        if sum(rooms) <= 0: continue
        offer = {'id':gid,'firm':bool(t['firm']),'rooms':rooms,
                 'rate':t['rate'],'until':t['until'],'release':t['release'],
                 'deposit':t['deposit'],'fee':t['fee']}
        if not offer['firm']:
            if intents >= 10: continue
            intents += 1
        offers.append(offer)
        pr['last_sent_day'] = day
        pr['last_sent_key'] = key
        pr['offer_counter'] = t['counter']
        pr['last_offer'] = offer
        if t['status'] == 'terms':
            pr['terms_attempts'] = _int(pr.get('terms_attempts'),0)+1
        if offer['firm']:
            firm_ids.add(gid)
            for i,c in enumerate(rooms):
                n = first+i
                if n in free: free[n] -= c
    return offers,firm_ids

def _optimal_rate(night, day, entry, index, th, cap, V, samples=0):
    peer = _peer_mean(entry)
    floor0 = 820 if samples < 45 else 600
    lo = max(floor0,int(0.70*peer))
    hi = min(1100,max(lo+25,int(1.80*peer)))
    Veff = 0.85*V
    best_r = int(round(peer/5.0)*5)
    best_obj = -1e30
    r = max(1,int(math.ceil(lo/25.0)*25))
    while r <= hi:
        mu = _predict(th,day,night,r,peer,index)
        y = min(mu,float(cap))
        obj = (0.89*r - 95.0)*y + Veff*(cap-y)
        # Tiny preference for lower price on ties improves occupancy.
        obj -= 0.002*cap*r
        if obj > best_obj + 1e-9:
            best_obj = obj; best_r = r
        r += 25
    # Never sell a room much below its estimated continuation value.
    floor = max(lo,int(((Veff+95.0)/0.89)*0.82))
    if best_r < floor:
        best_r = int(min(hi,math.ceil(floor/25.0)*25))
    return int(_clamp(best_r,1,900000))

def _choose_rates(day, board, inquiries, free_after, index, th, firm_ids, samples=0):
    rates = {}; eff = {}
    for n,e in board.items():
        cur = max(1,_int(e.get('rate'),648))
        cap = max(0,free_after.get(n,0))
        if cap <= 0:
            r = cur
        else:
            V = _cont_value(n,day,e,index,th,inquiries,cap,firm_ids)
            r = _optimal_rate(n,day,e,index,th,cap,V,samples)
        r = int(r)
        if r != cur: rates[str(n)] = r
        eff[n] = r
    return rates,eff

def _final_validate(action, day, board, inquiries):
    out = {}
    rates = action.get('rates') if isinstance(action,dict) else None
    if isinstance(rates,dict):
        rr = {}
        for k,v in rates.items():
            if isinstance(k,str) and k in _ALLOWED_RATE_KEYS and isinstance(v,int) and not isinstance(v,bool) and 1 <= v <= 9007199254740991:
                rr[k] = v
        if rr: out['rates'] = rr
    byid = {}
    for q in inquiries:
        if isinstance(q,dict) and isinstance(q.get('id'),str): byid[q['id']] = q
    free = {n:max(0,_int(e.get('free'),0)) for n,e in board.items()}
    seen = set(); oo = []
    offers = action.get('offers') if isinstance(action,dict) else None
    if isinstance(offers,(list,tuple)) and len(offers) <= 42:
        for o in offers:
            if not isinstance(o,dict): continue
            keys = set(o.keys())
            need = set(('id','firm','rooms','rate','until','release','deposit','fee'))
            if keys != need: continue
            gid = o.get('id')
            if not isinstance(gid,str) or gid in seen or gid not in byid: continue
            q = byid[gid]
            if q.get('held'): continue
            if not isinstance(o.get('firm'),bool): continue
            rms = o.get('rooms'); reqs = q.get('rooms')
            if not isinstance(rms,(list,tuple)) or not isinstance(reqs,(list,tuple)): continue
            if len(rms) != len(reqs) or not (2 <= len(rms) <= 4): continue
            good = True; clean = []
            for i,x in enumerate(rms):
                if not isinstance(x,int) or isinstance(x,bool): good=False; break
                ri = max(0,_int(reqs[i],0))
                if x < 0 or x > ri: good=False; break
                clean.append(x)
            if not good or sum(clean) <= 0: continue
            rate = o.get('rate'); dep = o.get('deposit'); fee = o.get('fee')
            until = o.get('until'); rel = o.get('release')
            for z in (rate,dep,fee,until,rel):
                if not isinstance(z,int) or isinstance(z,bool): good=False
            if not good: continue
            if not (1 <= rate <= 9007199254740991 and 0 <= fee <= dep <= rate): continue
            opened = _int(q.get('opened'),1); close = _int(q.get('close'),24)
            first = _int(q.get('first'),25)
            if not (max(day,opened) <= until <= close and until <= rel < first and rel <= 24): continue
            if day > close or first <= day: continue
            if o['firm']:
                ok = True
                for i,c in enumerate(clean):
                    n = first+i
                    if n not in free or free[n] < c: ok=False; break
                if not ok: continue
                for i,c in enumerate(clean):
                    n = first+i
                    if n in free: free[n] -= c
            seen.add(gid)
            oo.append({'id':gid,'firm':o['firm'],'rooms':clean,'rate':rate,
                       'until':until,'release':rel,'deposit':dep,'fee':fee})
        if oo: out['offers'] = oo
    return out

def _decide(obs):
    if not isinstance(obs,dict): return {}
    if not _S: _reset()
    day = _clamp(_int(obs.get('round'),1),1,24); day = int(day)
    _S['last_day'] = day
    board = {}
    bl = obs.get('board')
    if isinstance(bl,(list,tuple)):
        for e in bl:
            if isinstance(e,dict):
                n = _int(e.get('night'),0)
                if _N0 <= n <= _N1: board[n] = e
    inquiries = [q for q in (obs.get('inquiries') or []) if isinstance(q,dict)]
    bulletin = obs.get('bulletin') if isinstance(obs.get('bulletin'),dict) else {}
    index = _int(bulletin.get('index'),100)
    if index <= 0: index = 100
    _process_receipt(obs,day)
    # Refresh remembered replies from the authoritative observation.
    for q in inquiries:
        gid = q.get('id')
        if not isinstance(gid,str): continue
        pr = _S['proj'].setdefault(gid,{})
        pr['kind'] = q.get('kind','') or pr.get('kind','')
        rep = q.get('reply')
        if isinstance(rep,dict):
            pr['last_reply'] = rep
            if rep.get('status') == 'counter':
                pr['counter'] = {'status':'counter','rate':_int(rep.get('rate'),1),
                                 'deposit':_int(rep.get('deposit'),0),
                                 'list_day':_int(rep.get('list_day'),1),
                                 'review_by':_int(rep.get('review_by'),1)}
        if q.get('held'): pr['held_offer'] = True
        else: pr['held_offer'] = None
    th = _fit_model()
    free = {n:max(0,_int(e.get('free'),0)) for n,e in board.items()}
    offers,firm_ids = _make_offers(obs,day,board,inquiries,free,index,th)
    rates,eff = _choose_rates(day,board,inquiries,free,index,th,firm_ids,len(_S['hist']))
    action = {'rates':rates,'offers':offers}
    action = _final_validate(action,day,board,inquiries)
    # Effective prices are the current posted prices with our accepted changes.
    for n,e in board.items():
        eff[n] = action.get('rates',{}).get(str(n),max(1,_int(e.get('rate'),648)))
    final_free = {n:max(0,free.get(n,0)) for n in board}
    for o in action.get('offers',[]):
        if not o.get('firm'): continue
        qfirst = None
        for q in inquiries:
            if q.get('id') == o.get('id'): qfirst = _int(q.get('first'),25); break
        if qfirst is None: continue
        for j,c in enumerate(o.get('rooms',[])):
            n = qfirst+j
            if n in final_free: final_free[n] = max(0,final_free[n]-max(0,c))
    _S['pending'][day] = {
        'rates':eff, 'cap':final_free,
        'peers':{n:_peer_mean(e) for n,e in board.items()},
        'index':index,'offers':action.get('offers',[]),
    }
    return action

def decide(observation):
    try:
        return _decide(observation)
    except Exception:
        # An empty action is always valid; never invalidate a market record.
        return {}
