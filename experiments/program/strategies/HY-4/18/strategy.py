# -*- coding: utf-8 -*-
"""Empirical ROI-switch county service-partner strategy, stdlib only."""
import math

S={'ready':False,'offers':{},'boards':{},'samples':[],'cum':{},'recs':[],'mode':'probe'}
SECT=('dining','leisure')
NET=640

def I(x,d=0):
 try:
  if isinstance(x,bool):return d
  y=int(x);return y if y>=0 else d
 except:return d
def K(p,s):return (I(p),str(s))

def init(o):
 S['ready']=True

def cells_of(o):
 out={};mk={}
 for b in o.get('board') or []:
  k=K(b.get('partner_id'),b.get('sector'))
  if k[0] and k[1] in SECT:
   out[k]=b
   m=(I(b.get('county_id')),k[1])
   if m not in mk:mk[m]=b
 return out,mk

def learn(o,rnd):
 cs=cells_of(o)[0]
 S['boards'][rnd]={k:dict(b) for k,b in cs.items()}
 rec=o.get('last_receipt')
 if not isinstance(rec,dict):return
 wk=I(rec.get('week'),rnd-1)
 S['recs'].append((wk,rec))
 own=S['offers'].get(wk,{})
 bd=S['boards'].get(wk,{})
 for c in rec.get('cells') or []:
  k=K(c.get('partner_id'),c.get('sector'))
  S['samples'].append((wk,k,bd.get(k,{}),own.get(k,{}),c))
  S['cum'][k]=S['cum'].get(k,0)+I(c.get('listed'))

def q_of(b):
 hc=I(b.get('historical_cases'));hr=I(b.get('historical_retained'))
 return (hr+1.)/(hc+2.),hc,hr

def split_signal():
    """Observed existing-merchant share and first-week activation."""
    listed=existing=first=retained=0
    for wk,k,b,o,c in S['samples']:
        listed+=I(c.get('listed'));existing+=I(c.get('existing'))
        first+=I(c.get('first'));retained+=I(c.get('retained'))
    if listed<20:return None
    return existing/float(listed),first/float(listed),retained/float(listed)


def roi_estimate(rnd):
 """Net contribution per listed case inferred from realized order flows."""
 ss=S['samples']
 listed=sum(I(c.get('listed')) for wk,k,b,o,c in ss)
 first=sum(I(c.get('first')) for wk,k,b,o,c in ss)
 ret=sum(I(c.get('retained')) for wk,k,b,o,c in ss)
 orders=sum(I(c.get('first_orders'))+I(c.get('managed_orders')) for wk,k,b,o,c in ss)
 cost=sum(I(c.get('listing_cost_fen'))+I(c.get('first_cost_fen'))+I(c.get('retain_cost_fen'))+I(c.get('coach_cost_fen')) for wk,k,b,o,c in ss)
 if listed<20:return 0.,listed,0.
 # Orders on existing merchants may be partly business-as-usual; a
 # conservative credit only for orders above one per active merchant.
 baseline=sum(min(I(c.get('first_orders'))+I(c.get('managed_orders')),
                 I(c.get('managed_active'))+I(c.get('first'))) for wk,k,b,o,c in ss)
 incr=max(0.,orders-baseline*0.75)
 # Project recurring weekly managed flow through week 14. Use latest receipt.
 latest=S['recs'][-1][1] if S['recs'] else {}
 flow=sum(I(c.get('managed_orders')) for c in latest.get('cells') or [])
 H=max(0.,14.5-rnd)
 future=flow*min(H,4.0)*0.65
 gross=(incr+future)*NET
 return (gross-cost)/listed,listed,gross-cost

def coach_effect():
    """Estimate average extra managed orders attributable to one coach day."""
    treated=[];control=[]
    for wk,k,b,o,c in S['samples']:
        d=I(o.get('coach_days'))
        v=I(c.get('restored'))*3+I(c.get('managed_orders'))
        if d>0: treated.append((v,d,k))
        else: control.append((v,k))
    if len(treated)<4 or len(control)<4:return None
    # Match each treated cell-week to the mean of control cell-weeks in the
    # same week; this controls for general market growth.
    byweek={}
    for wk,k,b,o,c in S['samples']:
        d=I(o.get('coach_days'))
        byweek.setdefault(wk,[[],[]])[0 if d>0 else 1].append(
            (I(c.get('restored'))*3+I(c.get('managed_orders')),d))
    diffs=[]
    for wk,(tr,ct) in byweek.items():
        if not tr or not ct:continue
        cm=sum(v for v,d in ct)/float(len(ct))
        for v,d in tr:
            if d>0:diffs.append((v-cm)/float(d))
    if not diffs:return None
    diffs.sort()
    return diffs[len(diffs)//2]  # robust median extra orders/day


def coach_plan(o,cells,maxd,df,aggressive):
 rec=o.get('last_receipt') or {}
 pmap={K(c.get('partner_id'),c.get('sector')):c for c in rec.get('cells') or []}
 ranked=[]
 for k,c in pmap.items():
  v=3*I(c.get('pending'))+2*I(c.get('paused'))+I(c.get('managed_orders'))
  if v>0:ranked.append((v,k))
 ranked.sort(reverse=True)
 alloc={};left=maxd
 # Coach only when order flow or at-risk merchants justify 800 yuan/day,
 # and only once observed coaching has proven effective (or in an early probe).
 eff=coach_effect()
 if eff is not None and eff*NET < 80000*0.8:return {}
 limit=4 if aggressive else (1 if len(S['recs'])<4 else 0)
 for v,k in ranked[:limit]:
  if left<=0:break
  if aggressive and v>=15:
   d=min(left,max(1,int(math.ceil(min(70,I(pmap[k].get('pending')))/14.))),3)
  elif v>=35:
   d=1
  else:continue
  alloc[k]=d;left-=d
 return alloc

def fitted_multiplier(b,vcase):
    """Fit a monotone acceptance curve and optimize price if enough data."""
    pts=[]
    for wk,k,bb,o,c in S['samples']:
        p=I(o.get('places'))
        if p<=0:continue
        cap=min(p,I(bb.get('declared_capacity')))
        if cap<=0:continue
        t=I(o.get('listing_fen'))+I(o.get('first_fen'))+I(o.get('retain_fen'))
        rival=max(1,I(bb.get('rival_offer_fen')))
        q,hc,hr=q_of(bb)
        eff=(I(o.get('listing_fen'))+I(o.get('first_fen'))*(.45+.6*q)+
             I(o.get('retain_fen'))*(.20+.8*q))/rival
        pts.append((eff,min(1.,I(c.get('listed'))/float(cap))))
    if len(pts)<24:return None
    edges=(.6,.8,1.0,1.2,1.5,1.9)
    vals=[]
    for e in edges:
        near=[y for x,y in pts if abs(x-e)<.22]
        prior=1/(1+math.exp(-4*(e-1.)))
        vals.append((sum(near)+1.5*prior)/(len(near)+1.5) if near else prior)
    for j in range(1,len(vals)):vals[j]=max(vals[j],vals[j-1])
    def p_at(x):
        if x<=edges[0]:return vals[0]
        if x>=edges[-1]:return vals[-1]
        for j in range(len(edges)-1):
            if edges[j]<=x<=edges[j+1]:
                a=(x-edges[j])/(edges[j+1]-edges[j]);return vals[j]*(1-a)+vals[j+1]*a
        return vals[-1]
    q,hc,hr=q_of(b)
    a,f,r=.72,.18,.10
    coef=a+f*(.45+.6*q)+r*(.20+.8*q)
    best=-1e18;bx=1.0
    for i in range(13):
        x=.85+.08*i
        z=x*coef
        score=p_at(z)*(vcase-rival_est(b)*x*coef)
        if score>best:best,bx=score,x
    return max(.85,min(1.8,bx))

def rival_est(b):return max(1,I(b.get('rival_offer_fen')))


def make_rows(o,cells,rnd,aggressive,roi):
 avail=I(o.get('available_fen'));maxd=I(o.get('coach_days'),20);df=I(o.get('coach_day_fen'),80000)
 weekly=I(o.get('weekly_cost_fen'),600000);oc=I(o.get('order_cost_fen'),100)
 last=o.get('last_receipt') or {}
 reserve=2*weekly+2*I(last.get('orders'))*oc
 budget=max(0,avail-reserve)
 alloc=coach_plan(o,cells,maxd,df,aggressive)
 cands=[]
 for k,b in cells.items():
  # 300 merchants are shared by the two partners in each county-sector.
  county=I(b.get('county_id'))
  market_cum=sum(v for kk,v in S['cum'].items()
                 if kk[1]==k[1] and I(cells.get(kk,{}).get('county_id'))==county)
  cap=min(I(b.get('declared_capacity')),max(0,300-market_cum),max(0,300-S['cum'].get(k,0)))
  rival=I(b.get('rival_offer_fen'))
  if cap<=0 or rival<=0:continue
  q,hc,hr=q_of(b)
  # Estimate case value from county order intensity, partner quality and
  # remaining operating horizon.  This prevents mechanically following a very
  # high rival quote when the underlying business cannot pay for it.
  mk=cells_of(o)[1].get((I(b.get('county_id')),k[1]),b)
  intensity=min(12.,max(.5,I(mk.get('recent_orders'))/float(max(1,I(mk.get('recent_active'))))))
  demand=.65+min(.75,I(b.get('search_index'))/180.)
  horizon=max(1.,14.5-rnd)
  vcase=intensity*demand*min(horizon,9.)*(.30+.60*min(1.,q/.60))*NET
  # Two-week price/composition probe; then a value-scaled aggressive quote.
  if rnd<=2:
   mult=(1.0,1.2)[(k[0]+(0 if k[1]=='dining' else 1)+rnd)%2]
   a,f,r=((.65,.25,.10),(.45,.35,.20))[(k[0]+rnd)%2]
  else:
   mult=1.20+0.10*min(1.,max(0.,roi/30000.))
   fm=fitted_multiplier(b,vcase)
   if fm is not None:mult=.5*mult+.5*fm
   # Favor performance rewards for high-quality partners.
   a,f,r=.72,.18,.10
   if q>.65:a,f,r=.65,.22,.13
   sig=split_signal()
   if sig:
    es,fr,rr=sig
    # Existing merchants already have demand: paying per activation mostly
    # rewards business-as-usual.  Reduce first bonus when they dominate.
    if es>.50:
     shift=min(.30,(es-.50)*1.2);a=min(1.0,a+shift);f=max(.0,f-shift*.7);r=max(.0,r-shift*.3)
    elif fr<.35:
     shift=min(.12,(.35-fr)*.5);a=max(.50,a-shift);f=min(.40,f+shift)
  total=max(0,int(rival*mult/100)*100)
  if rnd>=3:
      total=min(total,max(0,int(vcase*1.50/100)*100))
  l=int(total*a/100)*100;ff=int(total*f/100)*100;rr=int(total*r/100)*100
  unit=l+ff+rr
  if unit<=0:continue
  expected=q*1.5+0.4 # only used for ordering
  pri=(q+.2)*cap/(unit+2000.)*(1.+.1*I(b.get('search_index'))/100.)
  cands.append((pri,k,cap,unit,l,ff,rr))
 cands.sort(reverse=True)
 # Capital envelope: small probe, full capacity in aggressive mode.
 if rnd<=2:env=min(budget,3000000)
 elif aggressive:env=budget*.85 if rnd<=9 else budget*(.6 if rnd==10 else .3 if rnd==11 else .08)
 else:env=min(budget,1500000) if rnd<=4 else 0
 rows=[];cash=0;days=0
 for pri,k,cap,unit,l,ff,rr in cands:
  if len(rows)>=16 or cash>=env:break
  p=min(cap,int((env-cash)//unit))
  if aggressive and rnd<=9:p=min(p,cap)
  if rnd<=2:p=min(p,8)
  cd=alloc.get(k,0)
  while cd>0 and days+cd>maxd:cd-=1
  c=p*unit+cd*df
  while p>0 and cash+c>min(avail,env+df*maxd):
   p-=1;c=p*unit+cd*df
  if p<=0 and cd<=0:continue
  rows.append({'partner_id':k[0],'sector':k[1],'places':p,'listing_fen':l,
               'first_fen':ff,'retain_fen':rr,'coach_days':cd})
  cash+=c;days+=cd
 # Include remaining coach-only rows only if clearly useful.
 for k,d in alloc.items():
  if k not in {(r['partner_id'],r['sector']) for r in rows} and len(rows)<16 and days+d<=maxd and cash+d*df<=budget:
   rows.append({'partner_id':k[0],'sector':k[1],'coach_days':d})
   cash+=d*df;days+=d
 # Final exact validation.
 clean=[];cmt=0;cdays=0;seen=set()
 for r in rows:
  k=K(r['partner_id'],r['sector'])
  if k in seen:continue
  seen.add(k)
  row={'partner_id':k[0],'sector':k[1]}
  for f in ('places','listing_fen','first_fen','retain_fen','coach_days'):row[f]=I(r.get(f))
  c=row['places']*(row['listing_fen']+row['first_fen']+row['retain_fen'])+row['coach_days']*df
  if c==0 or cmt+c>avail or cdays+row['coach_days']>maxd:continue
  cmt+=c;cdays+=row['coach_days'];clean.append(row)
 return {'offers':clean}

def build(o):
 rnd=I(o.get('round'),1)
 learn(o,rnd)
 cells,mk=cells_of(o)
 roi,listed,profit=roi_estimate(rnd)
 # Conservative statistical switch. Need either strong per-case profit or
 # strong market-wide weekly order growth relative to the first receipt.
 growth=0.
 if len(S['recs'])>=2:
  first=S['recs'][0][1];last=S['recs'][-1][1]
  a=I(first.get('orders'));b=I(last.get('orders'))
  growth=(b-a)/max(1,a)
 aggressive=(rnd>=3 and (roi>4000 or (growth>0.75 and roi>0)))
 S['mode']='aggr' if aggressive else 'quiet'
 return make_rows(o,cells,rnd,aggressive,roi)

def decide(observation):
 try:
  if not isinstance(observation,dict):return {'offers':[]}
  if not S['ready']:init(observation)
  a=build(observation)
  S['offers'][I(observation.get('round'),1)]={K(r['partner_id'],r['sector']):dict(r) for r in a['offers']}
  return a
 except Exception:
  return {'offers':[]}
