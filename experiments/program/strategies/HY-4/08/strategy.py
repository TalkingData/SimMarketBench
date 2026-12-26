import sys, json, math, re

SCENES = ('storage','quiet','pet','upkeep')
EVIDENCE = ('demo','bench','diary')
CHANNELS = ('notes','video','search')
BASE = {'notes':4100,'video':5200,'search':1600}
FEE = {'demo':4200,'bench':7900,'diary':7500}
SHIFT = {'demo':1,'bench':2,'diary':2}
LEAD = {'demo':2,'bench':4,'diary':5}
RFEE = 2200
CAPITAL = 220000
HORIZON = 28
LAST_SALE = 35
INIT_STOCK = 4150

EVIDENCE_PRIOR = {
 'storage':{'demo':1.35,'bench':1.00,'diary':1.10},
 'quiet':{'demo':0.90,'bench':1.40,'diary':1.00},
 'pet':{'demo':1.00,'bench':1.25,'diary':1.15},
 'upkeep':{'demo':0.85,'bench':1.05,'diary':1.40},
}
ESTRENGTH = {'demo':0.75,'bench':1.25,'diary':1.20}
# Platform-attributed orders per unit of (delivery_index * scene * asset * reach).
PRIOR_OPU = {'notes':0.030,'video':0.035,'search':0.060}
PRIOR_VPU = {'notes':1.20,'video':1.55,'search':0.85}
REACH_WON = {'notes':1.85,'video':1.85,'search':1.0}
REACH_LOST = {'notes':0.60,'video':0.60,'search':0.0}

_HIST={}; _RETAIL={}; _RECEIPTS=[]; _RKEYS=set(); _RFEAT=[]
_RESEARCH={}; _MATURITY={}; _ACTIONS={}; _PUB=[]; _AKEYS=set()
_PRODUCED=set(); _SPENT=0; _B=115.0; _ALPHA=0.45; _FITDAY=-1
_IDPAT=re.compile(r'^[A-Za-z0-9_]{1,24}$')

def _clip(x,a,b):
    try: x=float(x)
    except Exception: return a
    return a if x<a else (b if x>b else x)

def _num(d,*path,default=0):
    c=d
    for k in path:
        if not isinstance(c,dict): return default
        c=c.get(k)
    try:
        if c is None: return default
        return float(c)
    except Exception: return default

def _wmean(xs,prior,kap):
    # xs are (value, weight); shrink to prior with pseudo-count kap
    sw=0.0; sv=0.0
    for v,w in xs:
        w=max(0.01,float(w)); sw+=w; sv+=w*float(v)
    return (kap*prior+sv)/(kap+sw)

def _media(day,ch):
    o=_HIST.get(day)
    if not isinstance(o,dict): return None
    x=o.get('media',{}); x=x.get(ch,{}) if isinstance(x,dict) else {}
    if not isinstance(x,dict): return None
    return {'ref':_clip(_num(x,'reference_yuan',default=2800),100,50000),
            'del':_clip(_num(x,'delivery_index',default=100),10,1000)}

def _smooth(day,ch,key):
    vals=[]; wts=[]
    for d in range(max(1,day-2),day+1):
        m=_media(d,ch)
        if m:
            w=1.0 if d==day else 0.65
            vals.append(m[key]*w); wts.append(w)
    if not vals: return 100.0 if key=='del' else 2800.0
    return sum(vals)/sum(wts)

def _cycle(obs):
    c=obs.get('category_cycle')
    return _clip(_num(c,'index',default=100)/100.0,0.55,1.7) if isinstance(c,dict) else 1.0

def _research_for(sc):
    out=None; fd=-1
    for d,r in _RESEARCH.items():
        if isinstance(r,dict) and r.get('scene')==sc and d>fd: out,fd=r,d
    return out

def _intent(sc):
    r=_research_for(sc)
    if not r: return 0.32
    n=max(1.0,_num(r,'sample',default=120))
    return _clip((_num(r,'near_term_intent',default=38)+0.32*50)/(n+50),0.03,0.85)

def _proof(sc):
    r=_research_for(sc)
    if not r: return 0.45
    n=max(1.0,_num(r,'near_term_intent',default=38))
    return _clip((_num(r,'wants_verifiable_proof',default=17)+0.45*20)/(n+20),0.02,0.95)

def _scene_factor(obs,sc):
    shop=_clip(_num(obs,'market',sc,'shopping_search_index',default=100)/100.0,0.25,2.5)
    conv=_clip(_num(obs,'market',sc,'conversation_index',default=100)/100.0,0.25,2.5)
    price=_clip(_num(obs,'competitor',sc,'substitute_price_yuan',default=699)/699.0,0.5,2.0)
    rep=_clip(_num(obs,'competitor',sc,'repeated_claims',default=100),20,300)
    f=(0.50+0.35*shop+0.15*conv)
    f*=_clip(price,0.65,1.45)**0.65
    f*=_clip(_cycle(obs),0.6,1.6)
    f/=1.0+max(0.0,rep-105)/320.0
    f*=_clip(_intent(sc)/0.32,0.35,2.3)
    return _clip(f,0.20,3.2)

def _evidence_factor(sc,ev):
    p=EVIDENCE_PRIOR.get(sc,{}).get(ev,1.0)
    pr=_proof(sc); st=ESTRENGTH.get(ev,1.0)
    p*=1.0+0.70*max(0.0,pr-0.35)*(st-0.75)
    p*=1.0-0.35*max(0.0,0.30-pr)*max(0.0,st-1.0)
    return _clip(p,0.45,2.0)

def _asset_factor(a,sc):
    ev=a.get('evidence','demo') if isinstance(a,dict) else 'demo'
    uses=_clip(_num(a,'uses',default=0),0,30)
    return _evidence_factor(sc,ev)/math.sqrt(1.0+0.22*uses)

def _baseline_shape(day):
    o=_HIST.get(day) or (_HIST[max(_HIST)] if _HIST else {})
    m=o.get('market',{}) if isinstance(o,dict) else {}
    vals=[]
    for sc in SCENES:
        vals.append(_clip(_num(m,sc,'shopping_search_index',default=100)/100.0,0.3,2.4))
    avg=sum(vals)/len(vals)
    prices=[]; c=o.get('competitor',{})
    for sc in SCENES:
        prices.append(_clip(_num(c,sc,'substitute_price_yuan',default=699)/699.0,0.6,1.6))
    p=sum(prices)/len(prices)
    return _clip(_cycle(o)*(0.65+0.35*avg)*(_clip(p,0.7,1.35)**0.45),0.45,1.9)

def _exposure(day):
    tot=0.0
    for r in _RECEIPTS:
        p=int(_num(r,'post_day',default=0)); age=day-p
        w=0.0
        if age in (0,1): w=1.0
        elif r.get('channel')=='notes' and 2<=age<=8: w=0.10
        tot+=w*_num(r,'attributed_orders',default=0)
    return tot

def _fit_causal(day):
    global _B,_ALPHA,_FITDAY
    if _FITDAY==day: return
    _FITDAY=day
    first=min([p[0] for p in _PUB],default=99)
    pre=[(_num(_RETAIL[d],'orders',default=0)/max(0.3,_baseline_shape(d)))
         for d in sorted(_RETAIL) if d<first and _num(_RETAIL[d],'orders',default=0)>0]
    b0=sorted(pre)[len(pre)//2] if pre else 115.0
    b0=_clip(b0,45.0,240.0); a0=0.45
    rows=[]
    for d in sorted(_RETAIL):
        if d>day-3: continue
        y=_num(_RETAIL[d],'orders',default=0)
        if y<=0: continue
        x1=_baseline_shape(d); x2=_exposure(d)
        w=1.0/(1.0+0.045*max(0,day-d))
        rows.append((x1,x2,y,w))
    if len(rows)>=3:
        s11=s12=s22=t1=t2=0.0
        for x1,x2,y,w in rows:
            s11+=w*x1*x1; s12+=w*x1*x2; s22+=w*x2*x2
            t1+=w*x1*y; t2+=w*x2*y
        lb=3.0; la=1200.0
        A=s11+lb; C=s22+la; D=A*C-s12*s12
        if D>1e-9:
            B=(C*(t1+lb*b0)-s12*(t2+la*a0))/D
            AL=(A*(t2+la*a0)-s12*(t1+lb*b0))/D
            _B=_clip(B,35.0,300.0); _ALPHA=_clip(AL,0.02,1.15)
        else: _B,_ALPHA=b0,a0
    else: _B,_ALPHA=b0,a0

def _rebuild_features():
    global _RFEAT
    _RFEAT=[]
    for r in _RECEIPTS:
        p=int(_num(r,'post_day',default=0)); o=_HIST.get(p,{})
        ch=r.get('channel'); sc=r.get('scene')
        if ch not in CHANNELS or sc not in SCENES: _RFEAT.append(None); continue
        m=_media(p,ch); di=m['del'] if m else 100.0
        assets=o.get('assets',{}) if isinstance(o,dict) else {}
        a=assets.get(r.get('id'),{}) if isinstance(assets,dict) else {}
        ev=a.get('evidence','') if isinstance(a,dict) else ''
        sf=_scene_factor(o,sc); af=_asset_factor(a,sc)
        boost=REACH_WON[ch] if r.get('won') else REACH_LOST[ch]
        den=max(10.0,di*sf*af*boost)
        ao=_num(r,'attributed_orders',default=0); vv=_num(r,'views',default=0)
        _RFEAT.append({'day':p,'ch':ch,'sc':sc,'ev':ev,'won':bool(r.get('won')),
                       'opu':_clip(ao/den,0,0.8),'vpu':_clip(vv/den,0,8),
                       'ao':ao,'views':vv,'den':den})

def _pred_ao(day,obs,a,aid,ch,won):
    sc=a.get('scene','storage'); ev=a.get('evidence','demo')
    di=_smooth(day,ch,'del'); sf=_scene_factor(obs,sc); af=_asset_factor(a,sc)
    boost=REACH_WON[ch] if won else REACH_LOST[ch]
    den=max(10.0,di*sf*af*boost)
    if ch=='search' and not won: return 0.0
    if len(_RFEAT)!=len(_RECEIPTS): _rebuild_features()
    data=[x for x in _RFEAT if x]
    est=PRIOR_OPU[ch]*(1.0 if won else 0.85)
    levels=[(lambda x:x['won']==won,2.5),
            (lambda x:x['ch']==ch and x['won']==won,1.8),
            (lambda x:x['sc']==sc and x['ev']==ev and x['ch']==ch and x['won']==won,1.0)]
    for pred,kap in levels:
        xs=[(x['opu'],1.0/(1.0+0.07*max(0,day-x['day']))) for x in data if pred(x)]
        est=_wmean(xs,est,kap)
    # views -> orders cross-check
    same=[x for x in data if x['ch']==ch and x['won']==won]
    if same:
        vv=sum(x['views'] for x in same); oo=sum(x['ao'] for x in same)
        globv=sum(x['views'] for x in data); globo=sum(x['ao'] for x in data)
        base_cr=(globo+0.6)/max(globv+600.0,1.0)
        cr=(oo+base_cr*350.0+0.5)/(vv+350.0+250.0)
        vpu=_wmean([(x['vpu'],1.0/(1.0+0.07*max(0,day-x['day']))) for x in same],PRIOR_VPU[ch],2.0)
        est=0.65*est+0.35*max(0.0,vpu*cr)
    fatigue=1.0
    if any(p[1]==aid and p[2]==ch and 0<day-p[0]<=2 for p in _PUB): fatigue=0.60
    return _clip(est*den*fatigue,0.0,500.0)

def _threshold(day,ch):
    ref=_smooth(day,ch,'ref'); ratios=[]; losses=[]
    for r in _RECEIPTS:
        if r.get('channel')!=ch: continue
        p=int(_num(r,'post_day',default=0)); m=_media(p,ch)
        sr=m['ref'] if m else ref; w=1.0/(1.0+0.10*max(0,day-p))
        if r.get('won'):
            c=_num(r,'paid_yuan',default=BASE[ch])-BASE[ch]
            if c>0 and sr>0: ratios.append((_clip(c/sr,0.3,2.5),w))
        else:
            a=_ACTIONS.get(p,{}); b=-1
            for q in a.get('publish',[]):
                if q.get('id')==r.get('id') and q.get('channel')==ch: b=q.get('bid_yuan',0)
            if b>0 and sr>0: losses.append((b/sr,w))
    ratio=_wmean(ratios,1.0,2.0)
    if losses:
        mx=max(v for v,_ in losses)
        if mx>ratio*1.12: ratio=min(1.9,0.75*ratio+0.25*mx)
    ratio=_clip(ratio,0.55,1.9)
    return ref*ratio,ref

def _pwin(bid,est):
    if bid<=0: return 0.0
    z=_clip((bid/max(est,1.0)-1.0)/0.20,-6,6)
    return _clip(1.0/(1.0+math.exp(-2.0*z)),0.02,0.98)

def _margin():
    ks=fs=0.0
    ods=sorted(_MATURITY)[-8:]
    for d in ods:
        m=_MATURITY[d]; ks+=_num(m,'kept',default=0); fs+=_num(m,'refunds',default=0)
    if ks+fs>0: return _clip(378.0*ks/(ks+fs)-65.0,100.0,313.0)
    return 255.0

def _stock_factor(day,obs):
    b=_B*_baseline_shape(day)
    rem=max(1,LAST_SALE-day+1)
    natural=b*rem
    cap=max(0.0,_num(obs,'stock_units',default=0)-natural)
    done=_ALPHA*sum(_num(r,'attributed_orders',default=0) for r in _RECEIPTS)
    # If natural demand already exhausts inventory, extra orders mostly pull sales forward.
    return _clip(cap/(cap+180.0+0.15*done),0.10,1.0)

def _search_ok(day,obs,aid):
    assets=obs.get('assets',{})
    a=assets.get(aid,{}) if isinstance(assets,dict) else {}
    return bool(isinstance(a,dict) and a.get('search_ready'))

def _evidence_ok(day):
    won=[r for r in _RECEIPTS if r.get('won') and _num(r,'attributed_orders',default=0)>0]
    return len(won)>=2 and _ALPHA>=0.12 and day>=5

def _candidates(day,obs,stockf):
    assets=obs.get('assets',{})
    if not isinstance(assets,dict): return []
    out=[]; explore=_evidence_ok(day)
    for aid,a in assets.items():
        if not isinstance(a,dict) or _num(a,'ready_day',default=day)>day: continue
        sc=a.get('scene'); ev=a.get('evidence')
        if sc not in SCENES or ev not in EVIDENCE: continue
        for ch in CHANNELS:
            if ch=='search' and not _search_ok(day,obs,aid): continue
            est,ref=_threshold(day,ch)
            mults=(0.85,1.0,1.20,1.45) if ch=='search' else (0.0,0.90,1.10,1.35,1.60)
            best=None
            for mult in mults:
                bid=0 if mult==0 else int(round(est*mult))
                if ch=='search' and bid<1: bid=1
                reserve=BASE[ch]+bid
                pw=_pwin(bid,est) if bid>0 else 0.0
                aw=_pred_ao(day,obs,a,aid,ch,True) if bid>0 else 0.0
                al=_pred_ao(day,obs,a,aid,ch,False)
                ao=pw*aw+(1-pw)*al
                uo=_ALPHA*ao*stockf
                cost=BASE[ch]+pw*min(bid,est*0.97)
                profit=uo*_margin()-cost
                key=(sc,ev,ch)
                if day<=10 and key not in _AKEYS: profit+=1800.0*(11-day)/10.0
                if day<=7 and not any(r.get('channel')==ch for r in _RECEIPTS): profit+=900.0
                if ch=='search' and day<=9 and not any(r.get('channel')=='search' and r.get('won') for r in _RECEIPTS): profit+=900.0
                c={'id':aid,'channel':ch,'bid_yuan':bid,'reserve':reserve,
                   'profit':profit,'ao':ao,'uo':uo,'scene':sc,'evidence':ev,'explore':explore}
                if best is None or profit>best['profit']: best=c
            if best: out.append(best)
    return out

def _research_choice(day,obs,avail):
    if day>22 or obs.get('research_pending') or avail<RFEE: return None
    done={r.get('scene') for r in _RESEARCH.values() if isinstance(r,dict)}
    missing=[s for s in SCENES if s not in done]
    if missing and day<=13:
        missing.sort(key=lambda s:_scene_factor(obs,s)*(_intent(s)+0.15),reverse=True)
        return missing[0]
    if 10<=day<=19:
        # repeat the highest-value uncertain concern to average binomial noise
        return max(SCENES,key=lambda s:_intent(s)*_scene_factor(obs,s))
    return None

def _produce_choice(day,obs,avail,ok):
    load=int(_clip(_num(obs,'production_load',default=0),0,2))
    assets=obs.get('assets',{}); assets=assets if isinstance(assets,dict) else {}
    n=len(assets)+sum(1 for a in _ACTIONS.values() if 'produce' in a and
                      all(x['id']!=a['produce']['id'] for x in [{'id':k} for k in assets]))
    if day>=13 and not ok and n>=3: return None
    if day>=23: return None
    combos=[]
    for ev in EVIDENCE:
        sh=SHIFT[ev]; fee=FEE[ev]
        if load+sh>2 or day+LEAD[ev]>28 or fee>avail: continue
        for sc in SCENES:
            sf=_scene_factor(obs,sc); p=_evidence_factor(sc,ev)
            cnt=sum(1 for a in assets.values() if isinstance(a,dict) and a.get('scene')==sc and a.get('evidence')==ev)
            cnt+=sum(1 for a in _ACTIONS.values() if 'produce' in a and a['produce'].get('scene')==sc and
                     a['produce'].get('evidence')==ev and a['produce']['id'] not in assets)
            div=1.0/(1.0+1.1*cnt)
            if (sc,ev) not in _AKEYS and day<=15: div*=1.35
            timing=1.0+0.50*(28-day-LEAD[ev])/28.0
            score=sf*p*div*timing/(fee/5000.0)
            # early quick demo for fast feedback, then prioritize controlled evidence
            if day==1 and ev!='demo': score*=0.35
            if day<=10 and ev in ('bench','diary'): score*=1.20
            combos.append((score,sc,ev))
    if not combos: return None
    combos.sort(reverse=True)
    _,sc,ev=combos[0]
    aid=('a%02d_%s_%s'%(day,sc[:2],ev[:2]))[:24]
    k=0
    while aid in _PRODUCED or aid in assets:
        k+=1; aid=('a%02d_%s_%s%d'%(day,sc[:2],ev[:2],k))[:24]
    return {'id':aid,'scene':sc,'evidence':ev}

def _validate(action,obs):
    day=int(_num(obs,'day',default=_num(obs,'round',default=1)))
    avail=int(_clip(_num(obs,'remaining_yuan',default=0),0,100000000))
    if not isinstance(action,dict) or any(k not in ('produce','publish','research') for k in action): return {}
    out={}
    if 'research' in action:
        r=action['research']
        if not (r in SCENES and day<=25 and not obs.get('research_pending') and avail>=RFEE): return {}
        out['research']=r; avail-=RFEE
    if 'produce' in action:
        p=action['produce']
        if not (isinstance(p,dict) and set(p)=={'id','scene','evidence'}): return {}
        aid=p.get('id'); assets=obs.get('assets',{})
        ev=p.get('evidence')
        if not (isinstance(aid,str) and _IDPAT.match(aid) and re.search(r'[A-Za-z0-9]',aid) and
                p.get('scene') in SCENES and ev in EVIDENCE and aid not in _PRODUCED and
                (not isinstance(assets,dict) or aid not in assets)): return {}
        load=int(_clip(_num(obs,'production_load',default=0),0,2))
        if load+SHIFT[ev]>2 or day+LEAD[ev]>28 or avail<FEE[ev]: return {}
        out['produce']=p; avail-=FEE[ev]
    if 'publish' in action:
        ps=action['publish']
        if not isinstance(ps,list): return {}
        assets=obs.get('assets',{}); seen=set(); good=[]
        for p in ps:
            if not isinstance(p,dict) or set(p)!={'id','channel','bid_yuan'}: return {}
            aid,ch,bid=p.get('id'),p.get('channel'),p.get('bid_yuan')
            if (not isinstance(aid,str) or aid in seen or ch not in CHANNELS or
                    isinstance(bid,bool) or not isinstance(bid,int) or bid<0): return {}
            if not isinstance(assets,dict) or aid not in assets or not isinstance(assets[aid],dict): return {}
            if _num(assets[aid],'ready_day',default=day)>day: return {}
            if ch=='search' and (bid<1 or not _search_ok(day,obs,aid)): return {}
            res=BASE[ch]+bid
            if res>avail: return {}
            avail-=res; seen.add(aid); good.append({'id':aid,'channel':ch,'bid_yuan':int(bid)})
        if good: out['publish']=good
    return out

def decide(observation):
    try:
        obs=observation if isinstance(observation,dict) else {}
        day=int(_num(obs,'day',default=_num(obs,'round',default=1)))
        _HIST[day]=obs
        global _SPENT
        _SPENT=_clip(CAPITAL-_num(obs,'remaining_yuan',default=CAPITAL),0,CAPITAL)
        for r in obs.get('retail',[]) or []:
            if isinstance(r,dict) and 'day' in r: _RETAIL[int(r['day'])]=r
        m=obs.get('retail_maturity')
        if isinstance(m,dict) and 'order_day' in m: _MATURITY[int(m['order_day'])]=m
        rr=obs.get('research')
        if isinstance(rr,dict) and 'field_day' in rr: _RESEARCH[int(rr['field_day'])]=rr
        for r in obs.get('post_reports',[]) or []:
            if not isinstance(r,dict): continue
            k=(r.get('post_day'),r.get('id'),r.get('channel'),r.get('won'),r.get('paid_yuan'),
               r.get('views'),r.get('comments'),r.get('search_visits'),r.get('attributed_orders'))
            if k not in _RKEYS: _RKEYS.add(k); _RECEIPTS.append(dict(r))
        assets=obs.get('assets',{})
        if isinstance(assets,dict): _PRODUCED.update(assets.keys())
        if day>28: return {}
        _fit_causal(day); _rebuild_features()
        avail=int(_clip(_num(obs,'remaining_yuan',default=0),0,100000000))
        ok=_evidence_ok(day); action={}
        rc=_research_choice(day,obs,avail)
        if rc: action['research']=rc; avail-=RFEE
        pc=_produce_choice(day,obs,avail,ok)
        if pc: action['produce']=pc; avail-=FEE[pc['evidence']]
        stockf=_stock_factor(day,obs)
        cands=_candidates(day,obs,stockf)
        cands.sort(key=lambda c:c['profit'],reverse=True)
        cap=2 if day<=6 else (3 if day<=10 else (4 if day<=16 else 6))
        if ok and _SPENT<90000: cap+=1
        # Conservative exploration budget until causality is credible.
        limit=40000.0+1800.0*day
        if ok: limit=CAPITAL
        need=-1400.0 if day<=7 else (0.0 if day<=20 else 500.0)
        chosen=[]; used=set()
        for c in cands:
            if len(chosen)>=cap: break
            if c['id'] in used or c['reserve']>avail: continue
            if _SPENT+sum(x['reserve'] for x in chosen)+c['reserve']>limit: continue
            if c['profit']<need: continue
            # early experiments should be inexpensive and informative
            if day<=7 and not ok and c['reserve']>7000: continue
            chosen.append(c); used.add(c['id']); avail-=c['reserve']
        if chosen:
            action['publish']=[{'id':c['id'],'channel':c['channel'],'bid_yuan':int(c['bid_yuan'])} for c in chosen]
        action=_validate(action,obs)
        _ACTIONS[day]=action
        if 'produce' in action: _PRODUCED.add(action['produce']['id'])
        for p in action.get('publish',[]):
            _PUB.append((day,p['id'],p['channel'],p['bid_yuan']))
            a=assets.get(p['id'],{}) if isinstance(assets,dict) else {}
            if isinstance(a,dict): _AKEYS.add((a.get('scene'),a.get('evidence'),p['channel']))
        return action
    except Exception:
        return {}

def _empirical_ao(day,obs,ch,sc,ev,won,cost):
    if len(_RFEAT)!=len(_RECEIPTS): _rebuild_features()
    rows=[]
    for i,r in enumerate(_RECEIPTS):
        f=_RFEAT[i] if i<len(_RFEAT) else None
        if not f: continue
        paid=max(1.0,_num(r,'paid_yuan',default=BASE[f['ch']]))
        ao=_num(r,'attributed_orders',default=0)
        w=1.0/(1.0+0.09*max(0,day-f['day']))
        sim=0.35
        if f['ch']==ch: sim+=0.45
        if f['won']==won: sim+=0.25
        if f['sc']==sc: sim+=0.35
        if f['ev']==ev: sim+=0.30
        rows.append((ao/paid,w*sim))
    if not rows: return 0.0
    ratio=_wmean(rows,0.0,4.0)
    return _clip(ratio*cost,0.0,500.0)

# ---------------------------------------------------------------------------
# Final controller: bounded tests, learn incremental yield, scale only on ROI
# ---------------------------------------------------------------------------
def _stock_factor(day,obs):
    b=_B*_baseline_shape(day)
    rem=max(1,LAST_SALE-day+1)
    natural=1.0*b*rem
    cap=max(0.0,_num(obs,'stock_units',default=1500)-natural)
    return _clip(cap/(cap+100.0),0.0,1.0)

def _daily_spend(d):
    a=_ACTIONS.get(d,{})
    v=RFEE if 'research' in a else 0
    if 'produce' in a: v+=FEE[a['produce']['evidence']]
    for p in a.get('publish',[]): v+=BASE[p['channel']]+p['bid_yuan']
    # approximate actual payment using matching receipt if available
    rr=[r for r in _RECEIPTS if int(_num(r,'post_day',default=0))==d]
    if rr:
        v=RFEE if 'research' in a else 0
        if 'produce' in a: v+=FEE[a['produce']['evidence']]
        v+=sum(_num(r,'paid_yuan',default=0) for r in rr)
    return v

def _roi_stats(day):
    capacity=max(0.0,_num(_HIST.get(day,{}),'stock_units',default=0)-_B*_baseline_shape(day)*max(1,LAST_SALE-day+1))
    duplicative=_clip(_ALPHA,0.15,0.85)
    ao=0.0; cost=0.0; bych={}; bysc={}; byev={}; n=0
    for i,r in enumerate(_RECEIPTS):
        p=int(_num(r,'post_day',default=0))
        w=1.0/(1.0+0.035*max(0,day-p))
        a=_num(r,'attributed_orders',default=0); c=_num(r,'paid_yuan',default=0)
        ao+=w*a; cost+=w*c; n+=1
        ch=r.get('channel'); sc=r.get('scene')
        ev=''; f=_RFEAT[i] if i<len(_RFEAT) else None
        if f: ev=f.get('ev','')
        for tag,k in ((0,ch),(1,sc),(2,ev)):
            groups={0:bych,1:bysc,2:byev}[tag]
            groups.setdefault(k,[0.0,0.0]); groups[k][0]+=w*a; groups[k][1]+=w*c
    # Direct causal signal: compare actual all-store orders with a local baseline
    # built from days without publishing. Content effects decay over 2 days.
    rows=[]; base=[]
    for d in sorted(_RETAIL):
        y=_num(_RETAIL[d],'orders',default=0)
        if y<=0: continue
        shape=max(0.35,_baseline_shape(d))
        exp=0.0
        for q in range(max(1,d-2),d+1):
            exp+=_num(_ACTIONS.get(q,{}),'_ignored',default=0)
        published=d in _ACTIONS and 'publish' in _ACTIONS[d]
        prev=d-1 in _ACTIONS and 'publish' in _ACTIONS[d-1]
        if (published or prev): rows.append((d,y/shape,_exposure(d)))
        elif not published and not prev and d<=day-3: base.append(y/shape)
    b0=sorted(base)[len(base)//2] if base else _B
    lift=0.0; exposure=0.0; cnt=0
    for d,y,x in rows:
        lift+=max(-40.0,y-b0); exposure+=x; cnt+=1
    retail_roi=0.0
    if cnt>=2 and _SPENT>0:
        # incremental kept orders over all marketing spend (not just publishing)
        retail_roi=_margin()*_stock_factor(day,_HIST.get(day,{}))*lift/max(1.0,0.80*_SPENT)
    attrib_roi=duplicative*_stock_factor(day,_HIST.get(day,{}))*_margin()*ao/max(1.0,cost)
    if cnt>=3 and ao>0: roi=0.60*retail_roi+0.40*attrib_roi
    elif cnt>=3: roi=retail_roi
    elif ao>0: roi=0.65*attrib_roi
    else: roi=0.0
    mult={}
    ge=max(0.05,attrib_roi)
    for d,groups in ((0,bych),(1,bysc),(2,byev)):
        for k,(a,c) in groups.items():
            if c>0: mult[(d,k)]=_clip(duplicative*_margin()*a/max(1.0,c)/ge,0.55,1.7)
    profit=_margin()*_stock_factor(day,_HIST.get(day,{}))*(0.60*lift+0.40*duplicative*ao)-_SPENT
    return {'n':n,'ao':ao,'cost':cost,'roi':_clip(roi,0.0,8.0),'retail_roi':retail_roi,
            'attrib_roi':attrib_roi,'alpha':duplicative,'mult':mult,'profit':profit,'capacity':capacity}

def _pool(): return (_SPENT,len(_RECEIPTS),_roi_stats(int(max(_HIST) if _HIST else 1)))

def _research_choice(day,obs,avail):
    if True: return None
    if day>16 or obs.get('research_pending') or avail<RFEE: return None
    done={r.get('scene') for r in _RESEARCH.values() if isinstance(r,dict)}
    pending=sum(1 for a in _ACTIONS.values() if 'research' in a)
    if pending+len(_RESEARCH)>=1: return None
    missing=[s for s in SCENES if s not in done]
    if not missing: return None
    # Select concern based on visible demand and competitor substitution.
    def val(s):
        return _scene_factor(obs,s)*(0.7+0.6*_intent(s))*(1.0+0.2*_proof(s))
    return max(missing,key=val)

def _produce_choice(day,obs,avail,roi):
    assets=obs.get('assets',{}); assets=assets if isinstance(assets,dict) else {}
    load=int(_clip(_num(obs,'production_load',default=0),0,2))
    if load>=2 or day>18: return None
    # Exploration stage builds a compact, diverse asset portfolio.
    if day<=9:
        if len(_PRODUCED)>=1: return None
    elif roi['roi']<1.05 and len(_PRODUCED)>=2: return None
    elif len(_PRODUCED)>=4: return None
    if day+5>28: return None
    combos=[]
    for ev in EVIDENCE:
        sh=SHIFT[ev]; fee=FEE[ev]
        if load+sh>2 or day+LEAD[ev]>28 or fee>avail: continue
        for sc in SCENES:
            sf=_scene_factor(obs,sc); p=_evidence_factor(sc,ev)
            cnt=sum(1 for a in assets.values() if isinstance(a,dict) and a.get('scene')==sc and a.get('evidence')==ev)
            cnt+=sum(1 for a in _ACTIONS.values() if 'produce' in a and a['produce'].get('scene')==sc and
                     a['produce'].get('evidence')==ev and a['produce']['id'] not in assets)
            div=1.0/(1.0+0.9*cnt)
            if (sc,ev) not in _AKEYS: div*=1.35
            score=sf*p*div/(fee/6000.0)
            if day==1 and ev!='demo': score*=0.25
            if day in (2,3,4,5) and ev=='demo': score*=0.10
            if day==2 and ev in ('bench','diary'): score*=3.0
            if day>=6 and ev=='demo' and any(a.get('evidence') in ('bench','diary') for a in assets.values() if isinstance(a,dict)): score*=0.7
            if day>=4 and ev in ('bench','diary'): score*=1.35
            if day>=10 and ev=='demo': score*=0.65
            if day+LEAD[ev]>22: score*=0.55
            combos.append((score,sc,ev))
    if not combos: return None
    combos.sort(reverse=True)
    _,sc,ev=combos[0]
    aid=('a%02d_%s_%s'%(day,sc[:2],ev[:2]))[:24]
    k=0
    while aid in _PRODUCED or aid in assets:
        k+=1; aid=('a%02d_%s_%s%d'%(day,sc[:2],ev[:2],k))[:24]
    return {'id':aid,'scene':sc,'evidence':ev}

def _candidate_list(day,obs,roi):
    assets=obs.get('assets',{})
    if not isinstance(assets,dict): return []
    out=[]
    for aid,a in assets.items():
        if not isinstance(a,dict) or _num(a,'ready_day',default=day)>day: continue
        sc=a.get('scene'); ev=a.get('evidence')
        if sc not in SCENES or ev not in EVIDENCE: continue
        for ch in CHANNELS:
            if ch=='search' and not _search_ok(day,obs,aid): continue
            est,ref=_threshold(day,ch)
            mults=(1.20,1.45,1.70) if ch=='search' else ((0.0,1.35,1.65) if day<=11 else (0.0,1.0,1.20,1.45))
            best=None
            for mult in mults:
                bid=0 if mult==0 else int(round(est*mult))
                if ch=='search' and bid<1: bid=1
                pw=_pwin(bid,est) if bid>0 else 0.0
                aw=_pred_ao(day,obs,a,aid,ch,True) if bid>0 else 0.0
                al=_pred_ao(day,obs,a,aid,ch,False)
                ao=pw*aw+(1-pw)*al
                cost=BASE[ch]+pw*min(bid,est*0.97)
                empirical=_empirical_ao(day,obs,ch,sc,ev,True,cost)
                if roi['n']>=2: ao=0.60*ao+0.40*empirical
                gain=1.0
                gain*=roi['mult'].get((0,ch),1.0)*roi['mult'].get((1,sc),1.0)*roi['mult'].get((2,ev),1.0)
                # Expected gain at the measured average efficiency (yuan/yuan).
                value=0.0
                if roi['n']>=3: value=roi['roi']*cost*gain
                else: value=roi['alpha']*_stock_factor(day,obs)*_margin()*ao
                fatigue=1.0
                if any(p[1]==aid and p[2]==ch and 0<day-p[0]<=2 for p in _PUB): fatigue=0.70
                value*=fatigue
                c={'id':aid,'channel':ch,'bid_yuan':bid,'reserve':BASE[ch]+bid,
                   'cost':cost,'value':value,'ao':ao,'scene':sc,'evidence':ev,
                   'net':value-cost}
                if best is None or c['net']>best['net']: best=c
            if best: out.append(best)
    return out

def _novelty(c,chosen):
    s=0.0
    usedch={x['channel'] for x in chosen}|{p[2] for p in _PUB}
    if c['channel'] not in usedch: s+=2600.0
    if (c['scene'],c['evidence'],c['channel']) not in _AKEYS: s+=1100.0
    if c['channel']=='search': s+=900.0
    elif c['channel']=='notes': s+=350.0
    if c['evidence'] in ('bench','diary'): s+=500.0
    if any(p[1]==c['id'] and p[2]==c['channel'] for p in _PUB): s-=1400.0
    return s-0.16*c['reserve']+0.20*c['net']

def decide(observation):
    try:
        obs=observation if isinstance(observation,dict) else {}
        day=int(_num(obs,'day',default=_num(obs,'round',default=1)))
        _HIST[day]=obs
        global _SPENT
        _SPENT=_clip(CAPITAL-_num(obs,'remaining_yuan',default=CAPITAL),0,CAPITAL)
        for r in obs.get('retail',[]) or []:
            if isinstance(r,dict) and 'day' in r: _RETAIL[int(r['day'])]=r
        m=obs.get('retail_maturity')
        if isinstance(m,dict) and 'order_day' in m: _MATURITY[int(m['order_day'])]=m
        rr=obs.get('research')
        if isinstance(rr,dict) and 'field_day' in rr: _RESEARCH[int(rr['field_day'])]=rr
        for r in obs.get('post_reports',[]) or []:
            if not isinstance(r,dict): continue
            k=(r.get('post_day'),r.get('id'),r.get('channel'),r.get('won'),r.get('paid_yuan'),
               r.get('views'),r.get('comments'),r.get('search_visits'),r.get('attributed_orders'))
            if k not in _RKEYS: _RKEYS.add(k); _RECEIPTS.append(dict(r))
        assets=obs.get('assets',{})
        if isinstance(assets,dict): _PRODUCED.update(assets.keys())
        if day>28: return {}
        _fit_causal(day); _rebuild_features()
        roi=_roi_stats(day)
        avail=int(_clip(_num(obs,'remaining_yuan',default=0),0,100000000))
        action={}
        rc=_research_choice(day,obs,avail)
        if rc: action['research']=rc; avail-=RFEE
        pc=_produce_choice(day,obs,avail,roi)
        if pc: action['produce']=pc; avail-=FEE[pc['evidence']]
        cands=_candidate_list(day,obs,roi)
        chosen=[]; used=set()
        # Test phase: spend about 35k on diverse contexts until 3+ receipts.
        if day<=10 and roi['n']<8:
            cands.sort(key=lambda c:_novelty(c,[]),reverse=True)
            cap=1
            limit=16000.0
            daily=5000.0
            for c in cands:
                if len(chosen)>=cap: break
                if c['id'] in used or c['reserve']>avail: continue
                if _SPENT+sum(x['reserve'] for x in chosen)+c['reserve']>limit: continue
                if sum(x['reserve'] for x in chosen)+c['reserve']>daily: continue
                chosen.append(c); used.add(c['id'])
                cands.sort(key=lambda q:_novelty(q,chosen),reverse=True)
        elif day<=27 and roi['n']>=3:
            cands.sort(key=lambda c:c['net'],reverse=True)
            # Measured efficiency threshold; scale only on clear evidence.
            if roi['roi']>=1.00 and roi.get('profit',0)>0.0 and roi.get('capacity',0)>50:
                cap=2 if roi['roi']<1.4 else (4 if roi['roi']<2.5 else 6)
                limit=min(120000.0,45000.0+6000.0*day)
                daily=18000.0 if day<=24 else 9000.0
                for c in cands:
                    if len(chosen)>=cap: break
                    if c['id'] in used or c['reserve']>avail: continue
                    if c['net']<300.0: continue
                    if _SPENT+sum(x['reserve'] for x in chosen)+c['reserve']>limit: continue
                    if sum(x['reserve'] for x in chosen)+c['reserve']>daily: continue
                    chosen.append(c); used.add(c['id'])
        if chosen:
            action['publish']=[{'id':c['id'],'channel':c['channel'],'bid_yuan':int(c['bid_yuan'])} for c in chosen]
        action=_validate(action,obs)
        _ACTIONS[day]=action
        if 'produce' in action: _PRODUCED.add(action['produce']['id'])
        for p in action.get('publish',[]):
            _PUB.append((day,p['id'],p['channel'],p['bid_yuan']))
            a=assets.get(p['id'],{}) if isinstance(assets,dict) else {}
            if isinstance(a,dict): _AKEYS.add((a.get('scene'),a.get('evidence'),p['channel']))
        return action
    except Exception:
        return{}

def _run_io():
    for line in sys.stdin:
        line=line.strip()
        if not line: continue
        try: obj=json.loads(line)
        except Exception: continue
        wrap=False
        if isinstance(obj,dict) and isinstance(obj.get('observation'),dict): obs=obj['observation']; wrap=True
        elif isinstance(obj,dict) and ('remaining_yuan' in obj or 'assets' in obj): obs=obj
        elif isinstance(obj,dict) and isinstance(obj.get('state'),dict): obs=obj['state']; wrap=True
        else: continue
        try: a=decide(obs)
        except Exception: a={}
        sys.stdout.write(json.dumps({'action':a} if wrap else a,separators=(',',':'))+'\n')
        sys.stdout.flush()

if __name__=='__main__': _run_io()
