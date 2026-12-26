# Sequential-experiment policy for the sports-earphone launch.
import math
CH=('review','video','search'); SG=('run','commute','gym'); LD=('fit','proof','deal')
UNIT=33000.0; C0=36000000.0; SF=60000
S={'obs':{},'act':{},'rec':{},'spend':{},'touches':{},'first':{},'visits':{},'orders':{},'returns':{},'kept':{},
   'factor':{c:1.0 for c in CH},'studies':{},'seen':set(),'requested':[],'closed':set(),'land':{}}
def _d(x): return x if isinstance(x,dict) else {}
def _n(x,v=0.0):
    try:
        if x is None or isinstance(x,bool): return v
        return float(x)
    except: return v
def _i(x):
    try:return int(round(_n(x)))
    except:return 0
def _c(x,a,b):return a if x<a else b if x>b else x

def _snap(o):
    m=_d(o.get('market')); day=_i(o.get('day')) or _i(o.get('round')) or 1
    z={'day':day,'rem':_n(o.get('remaining_fen')),'stock':_n(o.get('stock_units')),'fest':bool(m.get('festival')),
       'deals':[],'heat':{},'sub':{},'media':{},'panel':{},'cycle':None,'busy':bool(o.get('study_busy'))}
    x=m.get('announced_deal_days')
    if isinstance(x,(list,tuple)):z['deals']=[_i(q) for q in x]
    cc=o.get('category_cycle')
    if isinstance(cc,dict):z['cycle']=(_n(cc.get('index'),100),_n(cc.get('window_start'),day-7),_n(cc.get('window_end'),day-1))
    for s in SG:
        z['heat'][s]=_n(_d(m.get('segment_heat')).get(s),100)
        q=_d(_d(m.get('substitutes')).get(s))
        z['sub'][s]=(_n(q.get('median_price_yuan'),699),_n(q.get('fit_index'),100),_n(q.get('availability_index'),100))
    for c in CH:
        q=_d(_d(m.get('media')).get(c))
        z['media'][c]=(_n(q.get('quote_fen_per_touch'),300),_n(q.get('available_touches')),_n(q.get('industry_pressure_index'),100))
        z['panel'][c]={}
        p=_d(_d(m.get('purchase_panel')).get(c))
        for s in SG:
            q=_d(p.get(s)); z['panel'][c][s]=(_n(q.get('receptive'),24),_n(q.get('price_comparers'),24))
    return z

def _store(o):
    z=_snap(o); day=z['day']; S['obs'][day]=z
    r=_d(o.get('recent')); S['rec'][day]=r; t=day-1
    if t>=1 and r:
        bc=_d(r.get('by_channel'))
        for c in CH:
            q=_d(bc.get(c)); sp=_n(q.get('spend_fen')); tt=_n(q.get('touches'))
            S['spend'][(t,c)]=sp; S['touches'][(t,c)]=tt
            S['first'][(t,c)]=_n(q.get('first_touches')); S['visits'][(t,c)]=_n(q.get('detail_visits'))
            if sp>0 and tt>0:
                zo=S['obs'].get(t)
                if zo:
                    q0,av,ip=zo['media'][c]; pred=max(1.0,q0*_c(ip,20,300)/100.0)
                    f=_c((sp/tt)/pred,.35,3.0)
                    S['factor'][c]=_c(math.exp(.70*math.log(S['factor'][c])+.30*math.log(f)),.45,2.2)
        S['orders'][t]=_n(r.get('orders')); S['returns'][t]=_n(r.get('returns')); S['kept'][t]=_n(r.get('kept_new'))
    sts=o.get('studies')
    if isinstance(sts,list):
        for st in sts:
            st=_d(st); c=st.get('channel'); start=_i(st.get('start_day')); end=_i(st.get('end_day'))
            if c not in CH or start<=0 or (c,start) in S['seen']:continue
            S['seen'].add((c,start))
            tn=max(1,_n(st.get('treatment_n'),1800)); cn=max(1,_n(st.get('control_n'),1800))
            tk=_n(st.get('treatment_kept')); ck=_n(st.get('control_kept'))
            lift=tk/tn-ck/cn; incr=lift*tn
            p=(tk+ck)/(tn+cn); se=math.sqrt(max(1e-8,p*(1-p)*(1/tn+1/cn)))
            zv=lift/se
            sp=sum(S['spend'].get((i,c),0.0) for i in range(start,end+1))
            tt=sum(S['touches'].get((i,c),0.0) for i in range(start,end+1))
            # The treated arm is about half of the focus audience (~65% of this
            # channel's delivery), i.e. ~30% of all channel touches. Scale up
            # the measured lift to the full channel return, with a firm cap.
            # If spend on the channel was almost zero, the test is uninformative.
            if sp<50000: roi=1.0 if zv>0 else .5; zv*=.3
            S['studies'][c]={'roi':_c(roi,0,8),'z':zv,'sp':sp,'tt':tt,'incr':incr,'start':start}
            if zv<-1.0 and sp>100000:S['closed'].add(c)
            if zv>1.0 and sp>100000:S['closed'].discard(c)
    return z

def _cycle(z):
    arr=[];seen=set()
    for d,zz in S['obs'].items():
        cc=zz.get('cycle')
        if not cc:continue
        idx,a,b=cc; center=(a+b)/2; k=round(center,2)
        if k in seen:continue
        seen.add(k);arr.append((center,idx))
    arr.sort(key=lambda q:-q[0]);arr=arr[:5]
    if not arr:return 1.0
    num=den=0.0; day=z['day']
    for center,idx in arr:
        w=math.exp(-abs(day-center)/18.0);num+=w*idx;den+=w
    avg=num/max(den,1e-9); trend=0
    if len(arr)>=3:
        xx=[q[0] for q in arr];yy=[q[1] for q in arr];mx=sum(xx)/len(xx);my=sum(yy)/len(yy)
        vv=sum((x-mx)**2 for x in xx)
        if vv>1e-6:trend=_c(sum((x-mx)*(y-my) for x,y in zip(xx,yy))/vv*(day-mx)*.3,-18,18)
    return _c((avg+trend)/100,.70,1.35)

def _struct(c,s,z,cyc):
    rec,comp=z['panel'][c][s]; r=(rec+8)/(48+16)
    heat=_c(z['heat'][s]/100,.55,1.6); med,fit,av=z['sub'][s]
    f=_c(1.18-fit/600,.75,1.20); a=_c(1.45-av/230,.75,1.22)
    p=_c(.88+(med-699)/3000,.75,1.15) if med>0 else .9
    fest=1.10 if (z['fest'] or z['day'] in z['deals']) else 1.0
    return _c(r/.45*heat*f*a*p*fest*cyc,.3,2.5),comp/48.0

def _context(z,cyc):
    heat=sum(z['heat'][s] for s in SG)/300.0
    comp=0.0
    for s in SG:
        med,fit,av=z['sub'][s]
        comp+=.45*fit/100.0+.35*av/100.0+.20*_c(med/699.0,.6,1.4)
    comp/=3.0
    fest=1.13 if (z['fest'] or z['day'] in z['deals']) else 1.0
    return _c(heat*cyc*fest*_c(1.45-.42*comp,.62,1.30),.35,2.2)

def _exposure(t,c,w):
    e=0.0
    for j in range(w):
        e+=S['touches'].get((t-j,c),0.0)*(.78**j)
    return e/1000.0

def _solve(A,b):
    n=len(b);M=[list(A[i])+[b[i]] for i in range(n)]
    for j in range(n):
        piv=max(range(j,n),key=lambda i:abs(M[i][j]))
        if abs(M[piv][j])<1e-9:return None
        M[j],M[piv]=M[piv],M[j];pv=M[j][j]
        for k in range(j,n+1):M[j][k]/=pv
        for i in range(n):
            if i==j:continue
            q=M[i][j]
            if abs(q)<1e-12:continue
            for k in range(j,n+1):M[i][k]-=q*M[j][k]
    return [M[i][n] for i in range(n)]

def _ridge(z,cyc):
    day=z['day'];k=8
    A=[[0.0]*k for _ in range(k)];b=[0.0]*k
    p0=[]
    for c in CH:p0.append(_c(3.0*sum(_struct(c,ss,z,cyc)[0] for ss in SG)/3.0,.5,14.0))
    prior=[70.0]+p0+[0.0,0.0,0.0,0.0]
    lam=[18.0,45.0,45.0,45.0,25.0,25.0,30.0,25.0]
    n=0.0
    for t in range(1,day):
        if t not in S['orders'] or t not in S['obs']:continue
        zz=S['obs'][t];cy2=_cycle(zz);a=_d(S['act'].get(t))
        land=a.get('landing','fit')
        x=[_context(zz,cy2),_exposure(t,CH[0],10),_exposure(t,CH[1],5),_exposure(t,CH[2],2),
           1.0 if land=='proof' else 0.0,1.0 if land=='deal' else 0.0,
           _n(a.get('coupon_yuan'))/20.0,(t-14.0)/14.0]
        y=S['orders'][t];w=.975**(day-t);n+=w
        for i in range(k):
            b[i]+=w*x[i]*y
            for j in range(k):A[i][j]+=w*x[i]*x[j]
    for i in range(k):A[i][i]+=lam[i];b[i]+=lam[i]*prior[i]
    beta=_solve(A,b) or prior
    beta[0]=_c(beta[0],15,220)
    for i in (1,2,3):beta[i]=_c(beta[i],0,45)
    for i in (4,5,6):beta[i]=_c(beta[i],-30,30)
    beta[7]=_c(beta[7],-70,70)
    conf={c:_c(sum(1.0 for t in range(1,day) if S['touches'].get((t,c),0)>0)/7.0,0,1) for c in CH}
    return beta,conf,n

def _landing(z,day,beta=None):
    ar=ak=af=aa=am=0.0;nm=0
    for c in CH:
        for s in SG:
            q=z['panel'][c][s];ar+=q[0]/48;ak+=q[1]/48
    ar/=9;ak/=9
    for s in SG:
        med,fit,av=z['sub'][s];af+=fit;aa+=av
        if med>0:am+=med;nm+=1
    af/=3;aa/=3;am=am/nm if nm else 699
    sc={'fit':1+.55*(af-100)/55+.14*(aa-100)/70,'proof':1+.65*(ar-.45)/.30,
        'deal':1+.65*(ak-.45)/.30+.15*_c((699-am)/250,-.7,.7)}
    if z['fest'] or day in z['deals']:sc['deal']+=.18
    # Learn page quality from orders on the next receipt, normalized by media spend.
    perf={x:[] for x in LD}
    for t,name in S['land'].items():
        rc=S['rec'].get(t+1)
        if not rc:continue
        orders=_n(rc.get('orders')); media=_n(rc.get('media_fen'))
        perf[name].append(orders/(1+media/3000000.0))
    tot=sum(len(v) for v in perf.values())
    if tot>0:
        allmu=sum(sum(v) for v in perf.values())/tot
        for name,v in perf.items():
            if not v:continue
            mu=sum(v)/len(v); ratio=_c(mu/max(1,allmu),.6,1.5)
            sc[name]*=_c(.75+.25*ratio+.05*math.log(tot+1)/len(v),.80,1.22)
    if beta is not None:
        sc['proof']+=.055*_c(beta[4]/12.0,-1,1)*(sc['proof']/max(.3,min(sc.values())))
        sc['deal']+=.055*_c(beta[5]/12.0,-1,1)*(sc['deal']/max(.3,min(sc.values())))
    if day<=6:return LD[(day-1)%3],sc
    return max(LD,key=lambda q:sc[q]),sc

def _study(z):
    day=z['day']; rem=z['rem']
    if z['busy'] or rem<=SF+500000 or day>12 or len(S['requested'])>=2:return 'none'
    if day>1 and day<12:return 'none'
    tested=set(c for _,c in S['requested'])|set(S['studies'])
    unt=[c for c in CH if c not in tested]
    if not unt:return 'none'
    # Study the channel with the biggest likely exposure / longest attribution uncertainty.
    pri={'review':1.15,'video':1.35,'search':.75}
    return max(unt,key=lambda c:pri[c]*math.log1p(max(0,z['media'][c][1])))

def decide(observation):
    try:z=_store(_d(observation))
    except:return {}
    day=z['day']
    if day>28:return {}
    try:
        cyc=_cycle(z); rem=z['rem']; beta,rconf,rn=_ridge(z,cyc); land,lsc=_landing(z,day,beta)
        study=_study(z)
        if study!='none':S['requested'].append((day,study))
        # Prior channel order rate from market signals, sharpened by experiment lift.
        info={}
        for c in CH:
            q,av,ip=z['media'][c]; clr=max(1.0,q*_c(ip,20,300)/100*S['factor'][c])
            vals=[_struct(c,s,z,cyc)[0] for s in SG]
            st=max(vals); avg=sum(vals)/3
            p0=.010*(avg*.65+st*.35)
            roi0=p0*UNIT/clr
            ca=S['studies'].get(c)
            roi=roi0; conf=0.0
            if ca:
                # Experiment gives unbiased ROI on its channel during the study window.
                conf=_c(abs(ca['z'])/2.0,.15,1.0)*_c(ca['sp']/1000000,.25,1.0)
                w=_c(.20+.65*conf,.20,.85)
                roi=roi0*(1-w)+ca['roi']*w
                if ca['z']<-1.0 and ca['sp']>100000:roi*=.20
                if ca['z']>1.0 and ca['sp']>100000:roi=max(roi,ca['roi']*.8)
            if c in S['closed']:roi*=.15
            # Bid must clear the auction and be below expected contribution/touch.
            v=roi*clr*.85
            bid=min(clr*1.35,max(clr*1.08,v*.85))
            if roi<1.0:bid=0
            info[c]={'clear':clr,'avail':av,'roi':roi,'p':p0,'bid':int(_c(bid,0,1e8)),
                     'focus':max(SG,key=lambda s:_struct(c,s,z,cyc)[0]),'conf':conf}
        # Ridge channel ROI from shop orders is a weak independent signal.
        for j,c in enumerate(CH):
            cr=(beta[j+1]/1000.0)*UNIT/max(1.0,info[c]['clear'])
            w=_c(.10+.30*rconf[c],.10,.40)
            info[c]['roi']=info[c]['roi']*(1-w)+_c(cr,0,5)*w
        # Realized media ROI: subtract the fitted baseline, page, coupon and trend
        # components from the shop order ledger, then value the remainder.
        realized=None
        if day>=10:
            media=sum(S['spend'].get((t,c),0.0) for t in range(1,day) for c in CH)
            if media>300000:
                pred=actual=0.0
                for t in range(1,day):
                    zz=S['obs'].get(t)
                    if not zz or t not in S['orders']:continue
                    a=_d(S['act'].get(t));cy2=_cycle(zz);ld=a.get('landing','fit')
                    x=[_context(zz,cy2),0,0,0,1.0 if ld=='proof' else 0.0,
                       1.0 if ld=='deal' else 0.0,_n(a.get('coupon_yuan'))/20.0,(t-14.0)/14.0]
                    pred+=sum(beta[i]*x[i] for i in range(8))
                    actual+=S['orders'][t]
                realized=_c((actual-pred)*UNIT/media,0.0,6.0)
        # Stage 1: cheap designed probe and a first randomized study.
        # Stage 2: exploit only channels with credible positive causal return.
        if day<12:
            frac=.009 if day<=7 else .006
            active=set()
            if day<=7: active=set(({1:('review','video'),2:('search','video'),3:('video',),4:('review','video'),5:('search','video'),6:('video',),7:('review','search')}).get(day,()))
            for sd,sc in S['requested']:
                if sd<=day<sd+6:active.add(sc)
            # Do not spend on channels that are already known to be ineffective.
            active={c for c in active if c not in S['closed']}
        else:
            active={c for c in CH if info[c]['roi']>max(1.15,1.40-.2*info[c]['conf']) and info[c]['bid']>0}
            rois=[max(0,info[c]['roi']-1) for c in CH]
            best=max(rois); avg=sum(rois)/3
            frac=_c(.012+.070*best+.030*avg,.012,.13)
            # Ledger-based veto / acceleration, with a soft cap on study ROI.
            daily_scale=1.0
            if realized is not None:
                if realized<0.95:daily_scale=.03
                elif realized<1.20:daily_scale=.20
                elif realized<1.50:daily_scale=.65
                elif realized>2.0:daily_scale=min(1.40,.85+.25*realized)
                cap=max(.5,realized*1.60)
                for c in CH:
                    if S['studies'].get(c):info[c]['roi']=min(info[c]['roi'],cap)
            if day>=24:frac=min(.30,frac*1.35)
            if day>=27:frac=min(.40,frac*1.25)
        daily=min(rem-(SF if study!='none' else 0),rem*frac,max(0.0,z['stock'])*300)
        daily=max(0.0,daily)
        if day>=12:daily*=locals().get('daily_scale',1.0)
        rank=[c for c in CH if c in active and info[c]['bid']>0]
        rank.sort(key=lambda c:-(info[c]['roi']-1)*math.log1p(info[c]['avail']*info[c]['clear']/100000+1))
        spend={c:0 for c in CH};bids={};foc={};left=daily
        for c in rank:
            q=info[c]; cap=q['avail']*q['clear']*.9
            a=min(left*_c(.40+.20*(q['roi']-1),.35,.78),cap,left,daily*.85)
            a=int(round(a))
            if a<100:continue
            spend[c]=a;bids[c]=q['bid'];foc[c]=q['focus'];left-=a
        # Ensure treatment exposure during a study window.
        for sd,sc in S['requested']:
            if sd<=day<sd+6 and spend[sc]==0 and info[sc]['bid']>0 and daily>10000:
                a=int(min(daily*.4,info[sc]['avail']*info[sc]['clear']*.3,left))
                if a>=100:spend[sc]=a;bids[sc]=info[sc]['bid'];foc[sc]=info[sc]['focus']
        if sum(spend.values())<=0 and study!='none' and day>1:
            study='none'
            if S['requested'] and S['requested'][-1][0]==day:S['requested'].pop()
        main=max(CH,key=lambda c:spend[c]); focus=foc.get(main,'commute')
        act={'spend_fen':{c:int(spend[c]) for c in CH},'focus':focus,'landing':land,'coupon_yuan':0,
             'study':study if study in CH else 'none','max_touch_bid_fen':{c:int(bids.get(c,0)) for c in CH}}
        if foc:act['channel_focus']=dict(foc)
        S['act'][day]=act;S['land'][day]=land
        return act
    except:return {}
