# Strategy for 42-day outdoor equipment store.
PRICE=[699,599,129,89]
COST=[390,335,65,43]
BASE=[18,13,18,26]
ST={'sales':[],'rd':0,'cw':-1}

def _i(x,d=0):
    try:return int(x)
    except:return d

def _v(x,c=False):
    if not isinstance(x,(list,tuple)) or len(x)<4:return [0,0,0,0]
    a=[_i(x[i]) for i in range(4)]
    return [max(0,z) for z in a] if c else a

def _sales(r):
    if not isinstance(r,dict) or not r:return None
    o=r.get('orders')
    if isinstance(o,(list,tuple)) and len(o)>=4:
        o=_v(o);return [o[0],o[1],o[2],o[3]+o[0]]
    d=r.get('dispatched')
    if isinstance(d,(list,tuple)) and len(d)>=4:return _v(d)
    return None

def _dem():
    h=ST['sales'][-7:]
    if not h:return BASE[:]
    out=[]
    for i in range(4):
        v=(sum(x[i] for x in h)+2*BASE[i])/(len(h)+2)
        out.append(int(max(1,min(BASE[i]*5,round(v)))))
    return out

def _decide(o):
    o=o if isinstance(o,dict) else {}
    day=max(1,min(42,_i(o.get('round'),1)))
    if day==1:ST.update(sales=[],rd=0,cw=-1)
    cash=_i(o.get('cash_fen'))
    stock=_v(o.get('stock'),True)
    sup=_v(o.get('supplier'),True)
    exp=_v(o.get('expedited'),True)
    lead=max(0,_i(o.get('lead_days'),3))
    left=43-day
    crew=max(0,_i(o.get('crew_hours'),0))
    prep=max(0,_i(o.get('prepared_hours'),0))
    quote=max(1,_i(o.get('media_quote_index'),100))
    try:week=float(o.get('weekend_outlook',1))
    except:week=1
    r=o.get('receipt')
    if isinstance(r,dict) and r and _i(r.get('day'))>ST['rd']:
        s=_sales(r)
        if s is not None:
            ST['sales'].append(s);ST['sales']=ST['sales'][-14:]
        ST['rd']=_i(r.get('day'))
    dem=_dem()
    arr=[[0,0,0,0] for _ in range(7)]
    for j,row in enumerate((o.get('inbound') or [])[:7]):arr[j]=_v(row,True)
    arrtot=[sum(arr[j][i] for j in range(7)) for i in range(4)]
    sess=sorted(set(_i(x) for x in (o.get('sessions') or []) if 1<=_i(x)<=42))
    ri=o.get('reservation_interest') or {}
    rit=_v(ri.get(str(day)) or ri.get(day),True)
    buf=15000*100*min(7,left)+20000*100
    bundle=stock[3]>0
    # end-of-run clearance
    prices=PRICE[:]
    if left<=3:
        for i in range(4):
            rem=max(1,dem[i]*left)
            if stock[i]>rem*1.1:
                prices[i]=max(1,int(PRICE[i]*(0.72 if left==1 and stock[i]>rem*2 and i<2 else 0.84)))
    a={'prices':prices,'buy':[0,0,0,0],'rush':[0,0,0,0],'reserve':[0,0,0,0],'live':False,'content':False,'bundle':bundle,'cancel':0,'announce':0,'media':0}
    occ=set(sess)
    for d in range(day+1,43):
        if d not in occ:a['announce']=d;break
    if sum(stock)>0 and crew+prep>0:a['live']=True
    wk=(day-1)//7;pos=(day-1)%7+1
    cand=(ST['cw']!=wk) and sum(stock)>0 and (pos==6 or (pos==7 and sum(rit)>=8))
    hrs=(crew-5>=3) if a['live'] else crew>=3
    if cand and hrs and cash-buf>=80000:a['content']=True
    # modest replenishment: cover lead+7 days using known arrivals
    reg=[0,0,0,0];rush=[0,0,0,0]
    for i in range(4):
        h=min(left,lead+7) if lead<left else 0
        inb=sum(arr[j][i] for j in range(min(7,h)))
        nr=max(0,dem[i]*h-stock[i]-inb) if h else 0
        rd=2 if day%2==0 else 3
        rn=0
        if rd<left:
            crit=max(0,dem[i]*(rd+1)-stock[i]-sum(arr[j][i] for j in range(min(7,rd+1))))
            if False:rn=min(crit,exp[i],sup[i])
        reg[i]=min(nr,sup[i]);rush[i]=rn
        if rush[i]>reg[i]:reg[i]=min(reg[i],sup[i]-rush[i])
        else:reg[i]=max(0,reg[i]-rush[i])
    # budget, priority lamps/tents/depending demand; cap by cash after buffer
    budget=max(0,cash-buf-(80000 if a['content'] else 0))
    for i in [0,1,3,2]:
        have=reg[i]+rush[i]
        if have<=0:continue
        # buy regular first; only rush when crit already set and budget permits
        can=min(reg[i]+rush[i],sup[i])
        # total cost of up to can units at this item's average observed priority
        rc=COST[i]*100
        x=min(can,budget//rc)
        reg[i]=min(reg[i],x);rush[i]=min(rush[i],max(0,x-reg[i]))
        budget-=x*rc + rush[i]*COST[i]*12 # rush premium approx
        if budget<0:
            reg[i]=rush[i]=0;break
    a['buy']=reg;a['rush']=rush
    pc=sum(reg[i]*COST[i]*100+rush[i]*COST[i]*112 for i in range(4))
    media=0
    if sum(stock)>5 and left>=1 and quote<=150:
        base=1800 if quote<=80 else (1200 if quote<=100 else (700 if quote<=120 else 200))
        if week>1.05: base=int(base*1.2)
        if pos in (6,7): base=int(base*1.2)
        media=max(0,min(base,(cash-buf-(80000 if a['content'] else 0)-pc)//100,3000))
    a['media']=int(media)
    # final cash safety
    known=pc+(80000 if a['content'] else 0)+a['media']*100
    if known>max(0,cash):
        a['media']=0;a['content']=False
        if pc>max(0,cash):a['buy']=[0,0,0,0];a['rush']=[0,0,0,0]
    if a['content']:ST['cw']=wk
    a['reserve']=[0,0,0,0]
    return a


def decide(o):
    try:
        return _decide(o)
    except Exception:
        return {'prices':[699,599,129,89],'buy':[0,0,0,0],'rush':[0,0,0,0],'reserve':[0,0,0,0],'live':False,'content':False,'bundle':True,'cancel':0,'announce':0,'media':0}
