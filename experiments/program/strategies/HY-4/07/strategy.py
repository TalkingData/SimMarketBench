import math
CREATORS=('tech_lab','desk_tech','weekday_style','capsule_style','city_ride','weekend_trip','rail_trip','office_notes')
BRIEFS=('device','outfit','ride','packing','organize')
CSET=set(CREATORS); BSET=set(BRIEFS)
KERNEL=(0.0,1.0,0.86,0.68,0.52,0.38,0.27,0.18,0.11,0.06)
KTOTAL=sum(KERNEL[1:])
SURVEY_FEN=135000; PRICE=399.0
NPO_KEEP=PRICE-178.0-8.70-0.05*PRICE
NPO_REFUND=178.0+8.70+9.0
H={'receipts':{},'features':{},'posts':{},'post_index':{},'panels':{},'ratios':[],'allocated':set(),'premium':{c:0.055 for c in CREATORS},'outbid':{c:0 for c in CREATORS},'last_action':{},'pending':{},'research':{},'surveys':{},'survey_count':0,'n_posts':0,'explore_spent':0.0,'base0':None,'base_day':1,'last_day':0,'cycles':{},'comparison':{},'presale_days':[],'presale_factor':2.0,'presale_obs':[],'stock':{},'budget_fail':0,'status':{}}
def _d(x): return x if isinstance(x,dict) else {}
def _l(x): return x if isinstance(x,list) else []
def _n(x,default=0.0):
 try:
  if isinstance(x,bool) or x is None: return default
  return float(x)
 except Exception: return default
def _i(x,default=0): return int(_n(x,default))
def _clip(x,lo,hi): return lo if x<lo else (hi if x>hi else x)
def _safe(x):
 try: return math.isfinite(x)
 except Exception: return False
def _mean(v,default=0.0): return sum(v)/len(v) if v else default
def _wmean(items,prior,prior_w):
 sw=prior_w; acc=prior*prior_w
 for value,weight in items:
  if weight>0 and _safe(value) and _safe(weight): acc+=value*weight; sw+=weight
 return acc/sw if sw>0 else prior
def _pair(a,b): return (a,b) if a<b else (b,a)
def _cat_brief(card,creator):
 s=str(_d(card).get('category','')).lower()+' '+str(creator).lower()
 if '数码' in s or 'tech' in s or 'device' in s: return 'device'
 if '穿搭' in s or 'style' in s or 'outfit' in s: return 'outfit'
 if '骑行' in s or 'ride' in s: return 'ride'
 if '旅行' in s or 'trip' in s or 'packing' in s: return 'packing'
 if '职场' in s or 'office' in s or 'organize' in s: return 'organize'
 return 'organize'
def _index_map(market,key):
 raw=_d(_d(market).get(key)); out={}
 for b in BRIEFS: out[b]=_clip(_n(raw.get(b),100.0),45.0,190.0)/100.0
 return out
def _sub_factor(market):
 raw=_d(_d(market).get('substitute_yuan')); out={}
 for b in BRIEFS:
  x=raw.get(b)
  if x is None: share=0.82
  else:
   p=_n(x,399.0); z=_clip((PRICE-p)/90.0,-4.0,4.0); share=1.0/(1.0+math.exp(z))
  out[b]=_clip(share/0.5,0.45,1.7)
 return out
def _cycle_mult(obs):
 cc=obs.get('category_cycle')
 if not isinstance(cc,dict): return 1.0
 day=_i(obs.get('day'),1); idx=_clip(_n(cc.get('index'),100.0)/100.0,0.55,1.65)
 end=_i(cc.get('window_end'),day); published=_i(cc.get('published_period'),day)
 if published>day: return 1.0
 age=max(0,day-end); weight=0.42*math.exp(-age/14.0)
 if end>=day: weight=0.62
 return _clip(1.0+weight*(idx-1.0),0.65,1.35)
def _features(obs):
 market=_d(obs.get('market'))
 f={'feed':_index_map(market,'feed_index'),'sponsored':_index_map(market,'sponsored_index'),'scene':_index_map(market,'scene_index'),'shopping':_index_map(market,'shopping_index'),'sub':_sub_factor(market),'shopping_avg':_mean([_clip(_n(_d(market.get('shopping_index')).get(b),100.0),45.0,190.0)/100.0 for b in BRIEFS],1.0),'comp':1.0}
 cp=_d(obs.get('comparison_panel')); sampled=_n(cp.get('sampled'),0.0)
 if sampled>0: f['comp']=_clip(0.62+1.20*_n(cp.get('brand'),0.0)/sampled,0.55,1.75)
 f['cat']=_cycle_mult(obs); f['day']=_i(obs.get('day'),1)
 return f
def _public_norm(creators):
 vals={}
 for c in CREATORS:
  card=_d(creators.get(c))
  vals[c]={'aud':_clip(_n(card.get('audience_estimate'),4000.0),100.0,32000.0),'views':_clip(_n(card.get('prior_avg_views'),4000.0),100.0,32000.0),'saves':_clip(_n(card.get('prior_saves_per_1000_views'),25.0),0.5,200.0)}
 out={}
 for key in ('aud','views','saves'):
  arr=sorted(vals[c][key] for c in CREATORS); med=arr[len(arr)//2] if arr else 1.0; scale=max(1.0,med)
  for c in CREATORS: out.setdefault(c,{})[key]=vals[c][key]/scale
 return out

def _record(obs):
 H.setdefault('presale_pred',{}); H.setdefault('presale_orders',{})
 day=_i(obs.get('day'),1); H['last_day']=day
 H['features'][day]=_features(obs)
 H['stock'][day]=_n(obs.get('stock_units'),0.0)
 cc=obs.get('category_cycle')
 if isinstance(cc,dict): H['cycles'][_i(cc.get('published_period'),day)]=cc
 cp=_d(obs.get('comparison_panel'))
 if cp.get('day') is not None: H['comparison'][_i(cp.get('day'),day-1)]=cp
 rec=_d(obs.get('recent')); rd=_i(rec.get('day'),day-1)
 if rd>0 and rd not in H['receipts']:
  by=_d(rec.get('by_creator')); claims={}; pubs={}; views={}
  for c in CREATORS:
   z=_d(by.get(c)); claims[c]=max(0.0,_n(z.get('attribution_claims'),0.0)); pubs[c]=_i(z.get('publications'),0); views[c]=_n(z.get('gross_views'),0.0)
  contracts=_d(rec.get('contracts'))
  H['receipts'][rd]={'day':rd,'orders':max(0.0,_n(rec.get('orders'),0.0)),'returns':max(0.0,_n(rec.get('returns'),0.0)),'searches':max(0.0,_n(rec.get('searches'),0.0)),'visits':max(0.0,_n(rec.get('visits'),0.0)),'claims':claims,'publications':pubs,'views':views,'contracts':contracts}
  act=_d(H.get('last_action')); pmap={}
  for p in _l(act.get('book')):
   pp=_d(p); cc0=pp.get('creator')
   if cc0 in CSET: pmap[cc0]=pp
  for c,pp in pmap.items():
   st=str(contracts.get(c,'')); H['status'][(day,c)]=st
   if st=='outbid': H['premium'][c]=_clip(H['premium'][c]+0.065,0.02,0.38); H['outbid'][c]+=1
   elif st in ('signed','renewed'): H['premium'][c]=_clip(H['premium'][c]-0.012,0.02,0.38)
   elif st in ('budget','insufficient_budget_or_bid'): H['budget_fail']+=1
  pr=_d(act.get('presale')); pc=pr.get('creator')
  if pc in CSET:
   st=str(contracts.get(pc,''))
   if st=='presale_signed':
    H['presale_days'].append((pc,day))
    ps=_d(_d(_d(obs.get('creators')).get(pc)).get('presale'))
    if ps:
     key=(pc,_i(ps.get('day'),0))
     H['presale_pred'][key]=max(1.0,_predict_orders(obs,pc,pr.get('brief'),0.0))
   elif st=='budget': H['budget_fail']+=1
 for z in _l(obs.get('post_panels')):
  panel=_d(z); c=panel.get('creator'); pd=_i(panel.get('post_day'),0); b=panel.get('brief')
  if c in CSET and pd>0:
   surveyed=max(1.0,_n(panel.get('surveyed'),1.0))
   q=(0.35+1.8*_clip(_n(panel.get('intending'),0.0)/surveyed,0.0,1.0)+1.2*_clip(_n(panel.get('opened_details'),0.0)/surveyed,0.0,1.0)+0.25*_clip(_n(panel.get('familiar'),0.0)/surveyed,0.0,1.0))/0.90
   item={'creator':c,'day':pd,'brief':b if b in BSET else None,'q':_clip(q,0.35,2.4),'gross_views':_n(panel.get('gross_views'),0.0),'intending':_n(panel.get('intending'),0.0),'surveyed':surveyed}
   H['panels'][(c,pd)]=item
   key=H['post_index'].get((c,pd))
   if key in H['posts']:
    p=H['posts'][key]; p['panel']=item
    if item['brief']: p['brief']=item['brief']
    p['views']=item['gross_views']
 research=_d(obs.get('research'))
 if research.get('field_day') is not None:
  fd=_i(research.get('field_day'),0); cs=_l(research.get('creators')); pair=_pair(str(cs[0]),str(cs[1])) if len(cs)>=2 else None
  if fd>0 and fd not in H['research']:
   samp=max(1.0,_n(research.get('sample'),400.0)); j=_clip(_n(research.get('both_follow'),0.0)/samp,0.0,1.0)
   H['research'][fd]={'pair':pair,'j':j,'recall':_clip(_n(research.get('brand_recall'),0.0)/samp,0.0,1.0)}
   if pair and pair[0] in CSET and pair[1] in CSET: H['surveys'][pair]=j
 prr=obs.get('presale_receipt')
 if isinstance(prr,dict):
  pd=_i(prr.get('day'),rd)
  if pd not in [x[0] for x in H['presale_obs']]: H['presale_obs'].append((pd,prr))
  for z in _l(prr.get('orders')):
   q=_d(z); key=(q.get('creator'),_i(q.get('slot_day'),0))
   H['presale_orders'][key]=H['presale_orders'].get(key,0.0)+_n(q.get('units'),0.0)
  for z in _l(prr.get('released')):
   q=_d(z); key=(q.get('creator'),_i(q.get('slot_day'),0))
   predicted=H['presale_pred'].get(key)
   if predicted and predicted>0:
    ratio=_clip(H['presale_orders'].get(key,0.0)/predicted,0.05,4.0)
    H['presale_factor']=_clip(0.70*H['presale_factor']+0.30*ratio,0.35,3.0)
  m=_d(prr.get('matured'))
  if m and m.get('kept') is not None: H.setdefault('matured',[]).append((pd,m))
 crs=_d(obs.get('creators')); pmap={}
 for p in _l(_d(H.get('last_action')).get('book')):
  pp=_d(p)
  if pp.get('creator') in CSET: pmap[pp['creator']]=pp
 def add_post(c,pd,b,cost):
  if c not in CSET or pd<=0: return
  if b not in BSET: b=_cat_brief(crs.get(c),c)
  k=(c,pd)
  if k in H['post_index']: return
  key=(c,pd,b); p={'creator':c,'day':pd,'brief':b,'cost':max(0.0,_n(cost,0.0)),'pred':0.0,'credit':0.0,'panel':None,'views':0.0}
  H['posts'][key]=p; H['post_index'][k]=key; H['n_posts']+=1
  pan=H['panels'].get(k)
  if pan:
   p['panel']=pan; p['views']=pan['gross_views']
   if pan['brief']: p['brief']=pan['brief']
 for item in _l(obs.get('ongoing')):
  z=_d(item); c=z.get('creator'); pd=_i(z.get('day'),0); b=z.get('brief'); cost=_n(_d(crs.get(c)).get('ask_yuan'),0.0)
  pp=pmap.get(c)
  if pp: cost=_n(pp.get('bid_yuan'),cost)
  add_post(c,pd,b,cost)
 if rd>0:
  r=H['receipts'].get(rd,{})
  for c in CREATORS:
   if _i(_d(r.get('publications')).get(c),0)>0: add_post(c,rd,None,_n(_d(crs.get(c)).get('ask_yuan'),0.0))
 for p in H['posts'].values():
  if p['pred']<=0: p['pred']=_predict_orders(obs,p['creator'],p['brief'],0.0)

def _active_posts(d):
 out=[]
 for p in H['posts'].values():
  lag=d-p['day']
  if 1<=lag<len(KERNEL): out.append((p,lag,KERNEL[lag]))
 return out

def _init_baseline():
 if H['base0'] is not None: return
 vals=[]; days=[]
 for d in sorted(H['receipts']):
  if d>5: break
  if not _active_posts(d): vals.append(H['receipts'][d]['orders']); days.append(d)
 if vals: H['base0']=max(4.0,_mean(vals[:3],20.0)); H['base_day']=_mean(days,1.0)

def _feat_at(d,obs): return H['features'].get(d) or _features(obs)

def _baseline(d,obs):
 _init_baseline(); f=_feat_at(d,obs); fb=_feat_at(int(H['base_day']),obs)
 decay=math.exp(-max(0,d-H['base_day'])/70.0)
 ratio=f['shopping_avg']/max(0.5,fb['shopping_avg'])*f['comp']/max(0.5,fb['comp'])*f['cat']/max(0.5,fb['cat'])
 stock=H['stock'].get(d,H['stock'].get(H['last_day'],9200.0))
 sf=_clip(stock/3000.0,0.25,1.0)**0.20
 b0=H['base0'] if H['base0'] is not None else 35.0
 return max(0.0,b0*decay*_clip(ratio,0.45,2.2)*sf)

def _refund_rate():
 num=0.0; den=0.0
 for d,r in H['receipts'].items():
  rr=H['receipts'].get(d+6)
  if rr and r['orders']>0: num+=rr['returns']; den+=r['orders']
 return _clip((num+0.13*15.0)/(den+15.0),0.03,0.43)

def _presale_refund_rate():
 num=0.0; den=0.0
 for d,m in H.get('matured',[]):
  num+=_n(m.get('refunds'),0.0); den+=_n(m.get('kept'),0.0)+_n(m.get('refunds'),0.0)
 return _clip((num+0.16*20.0)/(den+20.0),0.04,0.45)

def _allocate(obs):
 day=_i(obs.get('day'),1)
 H.setdefault('inc_total',0.0); H.setdefault('credit_total',0.0)
 for d in sorted(H['receipts']):
  if d in H['allocated'] or d>=day: continue
  r=H['receipts'][d]; o=r['orders']; base=_baseline(d,obs)
  inc0=max(0.0,o-base); inc=inc0*0.82
  cl=r['claims']; sc=sum(cl.values()); over=max(1.0,sc/max(1.0,o))
  unique_claim=sc/over
  credited=max(0.0,0.58*inc+0.42*max(0.0,unique_claim-0.22*base))
  credited=min(credited,1.25*max(0.0,o))
  if H['credit_total']>25.0:
   ratio=H['inc_total']/H['credit_total']
   shrink=_clip(ratio+0.15,0.20,1.0)
   credited*=shrink
  H['inc_total']+=inc0; H['credit_total']+=credited
  active=_active_posts(d)
  if active and credited>0:
   weights=[]; total=0.0; count={}
   for p,lag,w in active: count[p['creator']]=count.get(p['creator'],0)+1
   for p,lag,w in active:
    share=cl.get(p['creator'],0.0)/over/max(1,count.get(p['creator'],1))
    wt=w*(0.75*share+0.25*max(1.0,p['pred']))
    weights.append(wt); total+=wt
   if total>0:
    for (p,lag,w),wt in zip(active,weights): p['credit']+=credited*wt/total
  H['allocated'].add(d)

def _calibration(obs):
 _init_baseline(); _allocate(obs); day=_i(obs.get('day'),1)
 H['ratios']=[]
 for p in H['posts'].values():
  age=day-p['day']; pred=max(1.0,p['pred'])
  if age<4: continue
  frac=sum(KERNEL[1:min(age,10)])/KTOTAL
  if frac<0.35: continue
  full=p['credit']/frac
  ratio=_clip(full/(0.88*pred),0.06,3.5)
  w=_clip(pred/60.0,0.3,3.0)*frac*math.exp(-max(0,age-25)/80.0)
  H['ratios'].append((p['creator'],p['brief'],ratio,w,p['day']))

def _kmult(): return _clip(_wmean([(r,w) for c,b,r,w,d in H['ratios']],1.0,4.0),0.40,2.40)

def _deviation(rows,km,prior_w):
 vals=[(_clip(r/km-1.0,-0.8,1.6),w) for c,b,r,w,d in rows]
 return _wmean(vals,0.0,prior_w)

def _quality(c,b):
 km=_kmult(); rows=H['ratios']
 cd=_deviation([x for x in rows if x[0]==c],km,4.0)
 bd=_deviation([x for x in rows if x[1]==b],km,5.0)
 cbd=_deviation([x for x in rows if x[0]==c and x[1]==b],km,3.0)
 pitems=[]
 for (pc,pd),pan in H['panels'].items():
  w=1.0 if pc==c else (0.35 if pan.get('brief')==b else 0.0)
  if w>0: pitems.append((pan['q']-1.0,w*0.8))
 pdv=_wmean(pitems,0.0,3.0)
 return _clip(1.0+0.31*cd+0.23*bd+0.17*cbd+0.20*pdv,0.50,2.10)

def _cb_count(c,b): return sum(1 for p in H['posts'].values() if p['creator']==c and p['brief']==b)

def _net_per_order(): return NPO_KEEP-(NPO_KEEP+NPO_REFUND)*_refund_rate()

def _overlap_penalty(c,b,day):
 pen=1.0
 for p in H['posts'].values():
  age=day-p['day']
  if 0<=age<=9 and p['creator']!=c:
   j=H['surveys'].get(_pair(c,p['creator']))
   common=0.10+0.55*(j if j is not None else 0.12)
   if p['brief']==b: common+=0.10
   pen*=1.0-0.34*_clip(common,0.0,0.8)*math.exp(-age/6.0)
  elif 0<=age<=9 and p['creator']==c:
   pen*=1.0-0.22*math.exp(-age/4.0)
 return _clip(pen,0.42,1.0)

def _stock_factor(obs):
 day=_i(obs.get('day'),1); stock=_n(obs.get('stock_units'),9200.0)
 if day<22: stock+=3000.0
 base=_baseline(day,obs)
 need=base*max(0,49-day)*0.55
 avail=stock-need
 if avail>=3000.0: return 1.0
 if avail<=0: return 0.03
 return _clip(avail/2600.0,0.03,1.0)

def _predict_orders(obs,c,b,cost=0.0):
 if c not in CSET or b not in BSET: return 0.0
 crs=_d(obs.get('creators')); card=_d(crs.get(c))
 if not card: return 0.0
 f=_features(obs); norm=_public_norm(crs); v=norm[c]
 pubq=_clip(math.exp(0.18*(v['aud']-1)+0.10*(v['views']-1)+0.24*(v['saves']-1)),0.55,1.90)
 pv=max(100.0,_n(card.get('prior_avg_views'),4000.0)); aud=max(100.0,_n(card.get('audience_estimate'),4000.0))
 reach=(0.60*pv+0.40*aud)*math.sqrt(max(0.15,f['sponsored'][b]*f['feed'][b]))*(0.83+0.22*pubq)
 reach=_clip(reach,0.0,30000.0)
 intent=f['shopping'][b]*(0.72+0.28*f['scene'][b])*f['sub'][b]*f['comp']*f['cat']
 intent=_clip(intent,0.28,2.65)
 q=_quality(c,b)
 own=_cat_brief(card,c)
 match=1.12 if b==own else 0.94
 rv=_n(card.get('recent_views'),0.0)
 fatigue=1.0/(1.0+0.28*max(0.0,rv/max(1.0,pv)-0.8))
 day=_i(obs.get('day'),1)
 conv=0.0132*_kmult()*intent*q*match*fatigue*_overlap_penalty(c,b,day)
 orders=reach*_clip(conv,0.0,0.15)*1.25*_stock_factor(obs)
 return _clip(orders,0.0,2500.0)

def _ucb(c,b,day):
 n=_cb_count(c,b); total=max(1,H['n_posts'])
 base=0.62*max(0.15,1.0-day/35.0)*math.sqrt(math.log(1.0+total)/(1.0+2.0*n))
 return base+0.08*max(0,4-n)

def _ask_bid(c,card):
 ask=max(0.0,_n(card.get('ask_yuan'),0.0))
 return int(math.ceil(ask*(1.0+H['premium'][c])))

def _evaluate(obs,c,b,cost):
 orders=_predict_orders(obs,c,b,cost); npo=_net_per_order(); profit=orders*npo-cost
 roi=profit/max(1000.0,cost)
 return orders,profit,roi

def _best_brief(obs,c,day,exclude_same=False):
 crs=_d(obs.get('creators')); card=_d(crs.get(c)); own=_cat_brief(card,c)
 best=None
 for b in BRIEFS:
  bid=_ask_bid(c,card); orders,profit,roi=_evaluate(obs,c,b,bid)
  u=_ucb(c,b,day); score=roi+u
  if b==own: score+=0.04
  t=(score,b,orders,profit,roi,u,bid)
  if best is None or t[0]>best[0]: best=t
 return best

def _renew_candidates(obs,day):
 out=[]
 crs=_d(obs.get('creators'))
 for c in CREATORS:
  card=_d(crs.get(c)); opt=_d(card.get('option'))
  if not opt: continue
  op=_i(opt.get('open_day'),0); ex=_i(opt.get('expires'),0); strike=max(0.0,_n(opt.get('strike_yuan'),0.0))
  if op<=day<=ex and strike>0:
   best=_best_brief(obs,c,day)
   if best:
    score,b,orders,profit,roi,u,bid=best
    p2=orders*_net_per_order()-strike
    out.append({'c':c,'b':b,'deal':'renew','cost':strike,'bid':int(math.ceil(strike)),'profit':p2,'roi':p2/max(1000.0,strike),'score':p2/max(1000.0,strike)+0.35,'orders':orders,'strike':strike})
 return out

def _presale_choice(obs,day,remaining_yuan):
 crs=_d(obs.get('creators')); cap=_n(obs.get('presale_capacity'),0.0); best=None
 for c in CREATORS:
  ps=_d(_d(crs.get(c)).get('presale'))
  if not ps: continue
  pd=_i(ps.get('day'),0); units=_n(ps.get('units'),0.0); guarantee=_n(ps.get('guarantee_yuan'),0.0); comm=_n(ps.get('commission_yuan'),36.0)
  if pd<=day or pd>42 or pd+14>56 or units<=0 or units>cap or guarantee<=0: continue
  required=guarantee+comm*units
  if required>remaining_yuan: continue
  cb=_best_brief(obs,c,day); b=cb[1] if cb else _cat_brief(crs.get(c),c)
  base_orders=_predict_orders(obs,c,b,0.0)
  factor=_clip(H['presale_factor'],0.4,3.0)
  orders=_clip(base_orders*factor,0.0,units)
  rp=_presale_refund_rate(); keep_net=NPO_KEEP-24.0-36.0; refund_net=178.0+8.70+9.0+24.0
  ev=orders*((1.0-rp)*keep_net-rp*refund_net)-guarantee
  if orders<0.25*units or ev<=max(2500.0,0.12*guarantee): continue
  t=(ev/max(1000.0,guarantee),c,b,required,ev,orders,pd)
  if best is None or t[0]>best[0]: best=t
 return best

def _survey_choice(obs,day,remaining_yuan):
 if day>18 or obs.get('research_busy') or H['survey_count']>=6 or remaining_yuan<25000.0: return None
 crs=_d(obs.get('creators')); order=sorted(CREATORS,key=lambda c:-_n(_d(crs.get(c)).get('audience_estimate'),0.0))
 best=None
 for i,a in enumerate(order):
  for z in order[i+1:]:
   p=_pair(a,z); seen=1 if p in H['surveys'] else 0
   uncertainty=1.0/(1.0+2.0*seen)
   score=(_n(_d(crs.get(a)).get('audience_estimate'),0)+_n(_d(crs.get(z)).get('audience_estimate'),0))/1000.0*uncertainty
   score+=0.3*_quality(a,_cat_brief(crs.get(a),a))+0.3*_quality(z,_cat_brief(crs.get(z),z))-2.0*seen
   if best is None or score>best[0]: best=(score,p)
 return best[1] if best else None

def _evidence_roi():
 vals=[]
 for p in H['posts'].values():
  day=H['last_day']; age=day-p['day']
  if age<4 or p['cost']<=0: continue
  frac=sum(KERNEL[1:min(age,10)])/KTOTAL
  if frac<0.35: continue
  rev=(p['credit']/frac)*_net_per_order()
  roi=_clip((rev-p['cost'])/p['cost'],-1.0,4.0)
  vals.append((roi,_clip(p['cost']/10000.0,0.3,3.0)*frac))
 return _wmean(vals,0.0,2.0),len(vals)

def _daily_cap(obs,day,remaining_yuan,presale_required):
 free=max(0.0,remaining_yuan-presale_required)
 if free<8000.0: return 0.0,free
 progress=day/35.0; frac=0.045+0.065*progress
 km=_kmult(); rows=H['ratios']; eroi,en=_evidence_roi()
 good=sum(w for c,b,r,w,d in rows if r>1.15); total=sum(w for c,b,r,w,d in rows)
 evidence=good/max(1.0,total)
 spent=420000.0-remaining_yuan
 if day<=12 and spent>60000.0: frac*=0.25
 if day<=18 and spent>110000.0: frac*=0.20
 if rows and km>1.25: frac*=1.45
 elif rows and km>1.05: frac*=1.15
 elif rows and km>0.88: frac*=0.75
 elif rows and km>0.70: frac*=0.30
 elif rows: frac*=0.04
 if rows and evidence>0.55 and km>0.9: frac*=1.10
 if en>=2 and eroi>0.45: frac*=1.40
 elif en>=2 and eroi>0.12: frac*=1.15
 elif en>=2 and eroi<-0.45: frac*=0.35
 elif en>=2 and eroi<-0.15: frac*=0.70
 if H['budget_fail']>0: frac*=0.90
 if day>=31 and rows and km>=1.05: frac=max(frac,0.25+0.08*(day-30))
 if day>=31 and en>=3 and eroi>0.25: frac=max(frac,0.22+0.06*(day-30))
 return min(free*frac,free-4000.0),free

def _validate(action,obs):
 if not isinstance(action,dict): return {}
 out={}; rem=_n(obs.get('remaining_fen'),0.0); used=0.0
 sv=action.get('survey')
 if isinstance(sv,list) and len(sv)==2 and sv[0] in CSET and sv[1] in CSET and sv[0]!=sv[1]:
  if rem>=SURVEY_FEN: out['survey']=list(sv); used+=SURVEY_FEN
 books=[]; seen=set()
 for p in _l(action.get('book')):
  pp=_d(p); c=pp.get('creator'); b=pp.get('brief'); deal=pp.get('deal'); bid=int(_n(pp.get('bid_yuan'),-1))
  if c not in CSET or b not in BSET or deal not in ('single','option','renew') or c in seen or bid<0 or bid>420000: continue
  card=_d(_d(obs.get('creators')).get(c)); extra=0.0
  if deal=='renew':
   opt=_d(card.get('option')); day=_i(obs.get('day'),1)
   if not opt or not (_i(opt.get('open_day'),0)<=day<=_i(opt.get('expires'),0)): continue
   if bid<_n(opt.get('strike_yuan'),0.0): continue
   bid=int(math.ceil(_n(opt.get('strike_yuan'),0.0)))
  else:
   if card.get('slot_day') is None: continue
   sd=_i(card.get('slot_day'),0)
   if sd<=_i(obs.get('day'),1) or sd>42: continue
   if bid<_n(card.get('ask_yuan'),0.0): continue
   if deal=='option':
    if card.get('option_day') is None or _i(card.get('option_day'),0)>42: continue
    if _n(card.get('option_fee_yuan'),0.0)<=0 or _n(card.get('option_strike_yuan'),0.0)<=0: continue
    extra=_n(card.get('option_fee_yuan'),0.0)*100.0
  if used+(bid*100.0)+extra>rem: continue
  books.append({'creator':c,'brief':b,'deal':deal,'bid_yuan':bid}); seen.add(c); used+=bid*100.0+extra
 if books: out['book']=books
 pr=_d(action.get('presale')); pc=pr.get('creator'); pb=pr.get('brief')
 if pc in CSET and pb in BSET and pc not in seen:
  ps=_d(_d(_d(obs.get('creators')).get(pc)).get('presale'))
  if ps:
   required=(_n(ps.get('guarantee_yuan'),0.0)+_n(ps.get('commission_yuan'),36.0)*_n(ps.get('units'),0.0))*100.0
   if required>0 and used+required<=rem: out['presale']={'creator':pc,'brief':pb}; used+=required
 return out

def decide(observation):
 try:
  obs=_d(observation); _record(obs); _calibration(obs)
  day=_i(obs.get('day'),1); remaining_yuan=_n(obs.get('remaining_fen'),0.0)/100.0
  if day>35 or remaining_yuan<3000.0:
   H['last_action']={}; return {}
  survey=_survey_choice(obs,day,remaining_yuan)
  presale=_presale_choice(obs,day,remaining_yuan)
  presale_required=presale[3] if presale else 0.0
  cap,free=_daily_cap(obs,day,remaining_yuan,presale_required)
  if survey: cap-=1350.0
  action={}
  if survey: action['survey']=list(survey)
  if presale: action['presale']={'creator':presale[1],'brief':presale[2]}
  crs=_d(obs.get('creators')); candidates=[]
  renew=_renew_candidates(obs,day)
  for z in renew: candidates.append(z)
  for c in CREATORS:
   if presale and c==presale[1]: continue
   if any(z['c']==c for z in renew): continue
   card=_d(crs.get(c))
   if card.get('slot_day') is None or _i(card.get('slot_day'),0)>42: continue
   t=_best_brief(obs,c,day)
   if not t: continue
   score,b,orders,profit,roi,u,bid=t
   option_ev=0.0; deal='single'; extra=0.0
   od=card.get('option_day')
   if od is not None and _i(od,0)<42 and profit>-0.25*bid:
    fee=_n(card.get('option_fee_yuan'),0.0); strike=_n(card.get('option_strike_yuan'),0.0)
    if fee>0 and strike>0 and fee<0.55*max(1000.0,bid) and remaining_yuan>bid+fee+presale_required:
     second=orders*_net_per_order()-strike
     option_ev=0.62*max(0.0,second)-fee
     if option_ev>0.10*fee: deal='option'; extra=fee
   total_cost=bid+extra
   candidates.append({'c':c,'b':b,'deal':deal,'cost':total_cost,'bid':bid,'profit':profit-extra+option_ev,'roi':(profit-extra+option_ev)/max(1000.0,total_cost),'score':score+option_ev/max(1000.0,total_cost),'orders':orders,'explore':u})
  candidates.sort(key=lambda z:-z['score'])
  books=[]; spent=0.0; chosen=set(); explore_left=max(0.0,36000.0-H['explore_spent'])
  for z in candidates:
   if z['c'] in chosen: continue
   cost=z['cost']
   if spent+cost>cap: continue
   if z['profit']<=0:
    if day>11 or z['explore']<0.25 or explore_left<cost or -z['profit']>0.50*cost: continue
   if spent+cost+presale_required+(1350.0 if survey else 0.0)>remaining_yuan-1000.0: continue
   books.append({'creator':z['c'],'brief':z['b'],'deal':z['deal'],'bid_yuan':int(z['bid'])})
   chosen.add(z['c']); spent+=cost
   if z['profit']<=0: H['explore_spent']+=cost; explore_left-=cost
   if len(books)>=8: break
  if books: action['book']=books
  valid=_validate(action,obs)
  if valid.get('survey'): H['survey_count']+=1
  H['last_action']=valid
  return valid
 except Exception:
  H['last_action']={}
  return {}
