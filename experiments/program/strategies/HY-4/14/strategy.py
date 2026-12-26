# copy of v5 with structural arm-response learner and realized-profit scaling
import json, math, random
ARMS=[(0,0,0,0),(1,0,0,0),(1,1,0,0),
      (1,0,0,4),(1,1,0,4),(1,0,0,9),(1,1,0,9),
      (1,0,0,15),(1,1,0,15),(1,0,0,20),(1,1,0,20),
      (1,0,1,0),(1,1,1,0)]
A=len(ARMS); NB=5; NG=3; NA=2; S=NB*NG*NA
KA,KS,KC=700.,250.,40.
QA,QS,QC=700.,250.,35.
class St:
    def __init__(self):
        self.ready=False; self.rng=random.Random(311117)
        self.eb={}; self.prev_arm={}; self.prev_seg={}; self.last=0
        self.gn=0.; self.gs=0.; self.an=[0.]*A; self.asum=[0.]*A
        self.sn=[0.]*S; self.ssum=[0.]*S
        self.cn=[[0.]*A for _ in range(S)]; self.csum=[[0.]*A for _ in range(S)]
        self.qgn=0.; self.qgs=0.; self.qan=[0.]*A; self.qasum=[0.]*A
        self.qsn=[0.]*S; self.qssum=[0.]*S
        self.qcn=[[0.]*A for _ in range(S)]; self.qcsum=[[0.]*A for _ in range(S)]
        self.open={}; self.dn=[0.]*A; self.ds=[0.]*A
        self.cash_actual=0.; self.cash_base_est=0.
        # structural response: listen and retained-order sums by arm
        self.rn=[0.]*A; self.rl=[0.]*A; self.ro=[0.]*A; self.rd=[0.]*A
ST=St()
def clip(x,a,b): return a if x<a else (b if x>b else x)
def rate(s,n,p,k): return (s+k*p)/(n+k)
def seg(eb,g,ab): return (eb*NG+g)*NA+ab
def gapbin(g): return 0 if g<=3 else (1 if g<=7 else 2)
def add(t,s,a,y,w=1.):
    z=ST
    if t=='i':
        z.gn+=w; z.gs+=w*y; z.an[a]+=w; z.asum[a]+=w*y
        z.sn[s]+=w; z.ssum[s]+=w*y; z.cn[s][a]+=w; z.csum[s][a]+=w*y
    else:
        z.qgn+=w; z.qgs+=w*y; z.qan[a]+=w; z.qasum[a]+=w*y
        z.qsn[s]+=w; z.qssum[s]+=w*y; z.qcn[s][a]+=w; z.qcsum[s][a]+=w*y
def mean(t,s,a):
    z=ST
    if t=='i':
        g=z.gs/(z.gn+1e-9) if z.gn else 0.
        ar=rate(z.asum[a],z.an[a],g,KA); sr=rate(z.ssum[s],z.sn[s],g,KS)
        return (z.csum[s][a]+KC*(ar+sr-g))/(z.cn[s][a]+KC)
    g=z.qgs/(z.qgn+1e-9) if z.qgn else 0.
    ar=rate(z.qasum[a],z.qan[a],g,QA); sr=rate(z.qssum[s],z.qsn[s],g,QS)
    return (z.qcsum[s][a]+QC*(ar+sr-g))/(z.qcn[s][a]+QC)
def init(obs):
    z=ST
    cal={int(r[0]):r for r in obs.get('past_calendar',[])}; weeks=sorted(cal) or list(range(-15,1))
    hb={}
    for r in obs.get('history',[]): hb.setdefault(r[0],{})[int(r[1])]=r
    works={r[0]:r[1] for r in obs.get('listeners',[])}; stats={}
    for wid,wk in works.items():
        rows=hb.get(wid); c=[0.]*12; last=-99; auth=1
        for w in weeks:
            r=rows.get(w) if rows else None; msg=int(r[3]) if r else 0
            listen=1 if r and int(r[2])>0 else 0; paid=int(r[4]) if r else 0
            refund=int(r[5]) if r else 0; dis=int(r[6]) if r else 0
            gap=w-last if last>-90 else 16; elig=1 if auth and gap>=2 else 0
            j=[0,3,6][msg]; c[j]+=elig if msg==0 else 1; c[j+1]+=listen; c[j+2]+=1 if paid>0 and not refund else 0
            c[9]+=listen; c[10]+=1 if paid>0 and not refund else 0; c[11]+=refund+dis
            if listen: last=w
            if dis: auth=0
        stats[wid]=c
    tot=[0.]*9
    for c in stats.values():
        for j in range(9): tot[j]+=c[j]
    gl=[rate(tot[3*j+1],tot[3*j],.08,1000.) for j in range(3)]
    go=[rate(tot[3*j+2],tot[3*j],.02,1000.) for j in range(3)]
    ez={}
    for wid,c in stats.items():
        p=lambda n,d,p0,k:rate(d,n,p0,k)
        ez[wid]=2.3*p(c[0],c[2],go[0],15.)+1.5*p(c[3],c[5],go[1],10.)+.8*p(c[6],c[8],go[2],10.)+.7*p(c[0],c[1],gl[0],10.)+.4*p(c[3],c[4],gl[1],10.)+.2*p(c[6],c[7],gl[2],10.)+.008*c[10]+.004*c[9]-.02*c[11]
    order=sorted(ez,key=ez.get); n=max(1,len(order))
    for idx,wid in enumerate(order): z.eb[wid]=min(NB-1,idx*NB//n)
    z.ready=True
def ingest(obs):
    z=ST; rnd=int(obs['round']); cash={}; resp={}
    for e in obs.get('events',[]):
        wid=e[0]; cw=96.*int(e[7])*(1-int(e[8]))-45.*int(e[5])-38.*int(e[1])-165.*int(e[3]); cash[wid]=cw
        resp[wid]=(int(e[5]),1 if int(e[7])>0 and not int(e[8]) else 0,int(e[9]))
        a=z.prev_arm.get(wid,0)
        if a>0: z.dn[a]+=1.; z.ds[a]+=int(e[9])
    csum=[0.]*S; cn=[0.]*S
    for wid,a in z.prev_arm.items():
        if a==0: s=z.prev_seg.get(wid,0); csum[s]+=cash.get(wid,0.); cn[s]+=1.
    gmean=sum(csum)/max(1.,sum(cn)); b=[rate(csum[s],cn[s],gmean,20.) for s in range(S)]
    for wid,a in z.prev_arm.items():
        s=z.prev_seg.get(wid,0); add('i',s,a,cash.get(wid,0.)-b[s],1.)
        L,O,D=resp.get(wid,(0,0,0)); z.rn[a]+=1.; z.rl[a]+=L; z.ro[a]+=O; z.rd[a]+=D
    z.cash_actual+=sum(cash.values()); z.cash_base_est+=sum(b[z.prev_seg.get(wid,0)] for wid in z.prev_arm)
    op={}
    for wid,co in z.open.items():
        co[3]+=cash.get(wid,0.)-b[co[1]]; co[0]-=1
        if co[0]<=0: add('q',co[1],co[2],co[3],1.)
        else: op[wid]=co
    z.open=op; z.last=rnd
def struct(a):
    """Structural cash uplift from a message-induced order / listen / disable."""
    z=ST
    if a==0 or z.rn[a]<1: return 0.
    p0l=z.rl[0]/max(1.,z.rn[0]); p0o=z.ro[0]/max(1.,z.rn[0])
    pl=rate(z.rl[a],z.rn[a],p0l,150.); po=rate(z.ro[a],z.rn[a],p0o,150.)
    pd=rate(z.rd[a],z.rn[a],.003,200.)
    d=ARMS[a][3]; rev=96.*(29-d)
    # an order displaces future natural renewal; 2.2x immediate cash is conservative
    return 2.2*(rev*(po-p0o)-45.*(pl-p0l))-7000.*(pd-.003)
def effect(s,a):
    z=ST; di=mean('i',s,a); dq=mean('q',s,a); qw=clip(z.qgn/9000.,0.,.6)
    v=(1.-qw)*2.8*di+qw*dq
    st=struct(a); w=clip(z.rn[a]/400.,0.,.55)
    v=v*(1.-w)+st*w
    if a>0:
        pd=rate(z.ds[a],z.dn[a],.003,200.); v-=4000.*pd
        v+=550./math.sqrt(5.+z.cn[s][a])*clip(z.gn/6000.,.2,1.1)
    return v
def arm_global(a):
    z=ST; tot=0.; n=0.
    for s in range(S):
        w=z.cn[s][a]+1.; tot+=effect(s,a)*w; n+=w
    return tot/n
def horizon(rnd): return {1:1.,2:1.,3:.95,4:.9,5:.82,6:.72,7:.55,8:.38}[rnd]
def decide(observation):
    z=ST; obs=observation
    if isinstance(obs,str): obs=json.loads(obs)
    rnd=int(obs['round'])
    if not z.ready: init(obs)
    elif rnd>1: ingest(obs)
    latest=obs.get('latest',[1,1]); up=[int(bool(x)) for x in obs.get('updates',[0,0])]
    rv=[int(bool(x)) for x in obs.get('rival_releases',[0,0])]
    elig=[]
    for r in obs.get('listeners',[]):
        wid,wk,last,prog,mem,auth,contact=r[:7]
        if not contact or not auth: continue
        gap=rnd-last
        if gap<2: continue
        eb=z.eb.get(wid,2); ab=1 if mem>=rnd else 0; s=seg(eb,gapbin(gap),ab)
        elig.append((wid,s,eb,ab,up[wk],rv[wk],max(0,int(latest[wk])-int(prog))))
    n=len(elig); gl=[0.]+[arm_global(a) for a in range(1,A)]
    gb=max(gl[1:]); av=z.gs/max(1.,z.gn); realized=z.cash_actual-z.cash_base_est
    nt=sum(z.an[1:]); conf=clip(av/(160./math.sqrt(40.+nt)+25.),-2.,4.)
    base={1:.13,2:.20,3:.29,4:.39,5:.47,6:.49,7:.42,8:.32}[rnd]
    scale=clip(.82+conf*.70+gb/1200.,.25,4.0)*horizon(rnd)
    if rnd>=3 and realized>8000.: scale*=1.45+clip(realized/100000.,0.,1.0)
    elif rnd>=3 and realized<-10000.: scale*=.45
    if rnd>=4 and realized<-25000.: scale*=.5
    cap=int(n*base*scale)
    if rnd>=3 and av<-10. and gb<150.: cap=int(cap*.5)
    if rnd>=4 and realized<-15000. and av<5.: cap=int(cap*.35)
    if rnd>=5 and realized<-25000. and av<8.: cap=0
    er={1:.88,2:.68,3:.44,4:.28,5:.18,6:.12,7:.09,8:.07}[rnd]
    mx=max(gl[1:]); ew=[0.]+[.25+math.exp(clip((gl[a]-mx)/650.,-4.,4.)) for a in range(1,A)]
    ew[11]*=.3; ew[12]*=.3
    if rnd<=2:
        for a in range(1,11): ew[a]=max(ew[a],1.)
    cache={}; ch=[]; pa={}; ps={}
    for wid,s,eb,ab,u,rr,bl in elig:
        key=(s,u,rr,min(bl,5)); vals=cache.get(key)
        if vals is None:
            vals=[0.]+[effect(s,a)*horizon(rnd) for a in range(1,A)]
            if ab: vals=[vals[0],vals[1],vals[2]]+[-1e9]*(A-3)
            decay=max(0.,1.-z.gn/45000.)
            vals[2]+=(40.*u+12.*min(bl,5)-25.*rr)*decay
            for a in (4,6,8,10,12): vals[a]+=(30.*u+10.*min(bl,5)-20.*rr)*decay
            cache[key]=vals
        pa[wid]=0; ps[wid]=s; x=z.rng.random()
        if x<er:
            allowed=[1,2] if ab else list(range(1,A))
            w=[.16*sum(ew[a] for a in allowed)/.84]+[ew[a] for a in allowed]
            t=z.rng.random()*sum(w); acc=0.; a=0
            for aa,weight in zip([0]+allowed,w):
                acc+=weight
                if t<=acc: a=aa; break
        else:
            a=max(range(len(vals)),key=vals.__getitem__)
            if vals[a]<50.: a=0
        if a>0: pa[wid]=a; ch.append((vals[a],wid,a,z.rng.random()))
    if len(ch)>cap:
        ch.sort(reverse=True); ch=ch[:cap]; keep={wid for _,wid,_,_ in ch}
        for wid,a in list(pa.items()):
            if a>0 and wid not in keep: pa[wid]=0
    groups={}
    for _,wid,a,_ in ch: groups.setdefault(a,[]).append(wid)
    z.prev_arm=pa; z.prev_seg=ps
    for wid,s,eb,ab,u,rr,bl in elig:
        if wid not in z.open: z.open[wid]=[4,s,pa[wid],0.]
    out=[]
    for a,ids in groups.items():
        sent,theme,trial,d=ARMS[a]; b={'ids':ids}
        if theme: b['message']='release'
        if trial: b['trial']=True
        if d: b['discount_yuan']=int(d)
        out.append(b)
    return {'batches':out}
