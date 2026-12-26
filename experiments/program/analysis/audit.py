"""Recompute scores from the published settlement ledgers and the final run index."""
import csv, json
from hashlib import sha256
from decimal import Decimal
from itertools import combinations
from pathlib import Path
from statistics import mean
import numpy as np

HERE = Path(__file__).resolve().parent
RUNS = HERE.parent
FINAL = RUNS/'final'
OUT = HERE/'tables'

if not __debug__:
    raise RuntimeError('Run without -O')

def rows(path):
    with path.open(encoding='utf-8-sig') as stream:
        return list(csv.DictReader(stream))

def save(name, data):
    p = OUT/(name+'.csv')
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open('w', encoding='utf-8-sig', newline='') as stream:
        w = csv.DictWriter(stream, fieldnames=list(data[0]))
        w.writeheader()
        w.writerows(data)

def read(path):
    return json.loads(path.read_bytes())

def rank(a):
    return 1 + (a[..., None, :] > a[..., :, None]).sum(axis=-1)

def run():
    board = rows(FINAL/'ranking.csv')
    models = [r['模型'] for r in board]
    effort = {r['模型']:r['推理强度'] for r in board}
    seeds = read(FINAL/'seeds.json')
    tasks = {r['题号']:r for r in rows(FINAL/'questions.csv')}
    records = rows(FINAL/'markets.csv')
    data = {(r['题号'], r['模型'], int(r['种子'])):r for r in records}
    submitted = {(r['题号'],r['模型']):r for r in rows(FINAL/'tasks.csv')}
    paths = {}
    for r in rows(OUT/'submissions.csv'):
        q, m = r['题号'], r['模型']
        path = r['策略路径']
        digest = sha256((OUT/path).read_bytes()).hexdigest()
        assert digest == r['策略SHA256'], (q, m, path)
        paths[q,m] = dict(策略路径=path, SHA256=digest)
    openings = {(r['题号'],int(r['种子'])):r for r in rows(FINAL/'openings.csv')}
    assert len(paths)==220 and len(openings)==600
    registry = read(HERE.parents[2]/'registry.json')
    assert len(models)==len(set(models))==11 and len(set(seeds))==len(seeds)==30
    assert len(tasks)==20 and len(submitted)==220 and len(data)==len(records)==6600
    score = np.empty((20,30,11))
    amount = np.full_like(score, np.nan)
    metrics, origins = {}, []
    for i,(q,t) in enumerate(tasks.items()):
        assert int(t['资金基数元']) == registry[q]['C_yuan']
        ledger = rows(OUT/'ledger'/(q+'.csv'))
        entries = {(r['模型'],int(r['种子'])):r for r in ledger}
        assert len(entries)==len(ledger)==330
        for k,m in enumerate(models):
            samples = []
            for j,seed in enumerate(seeds):
                r = data[q,m,seed]
                entry = entries[m,seed]
                assert entry['题号']==q and r['推理强度']==effort[m] and entry['状态']==r['状态']
                score[i,j,k] = -100
                if r['状态']=='ok':
                    g = int(entry['结算金额分'])
                    assert g==Decimal(r['收益元'])*100
                    assert sum(Decimal(v)*100 for h,v in entry.items() if h.startswith('收支元·'))==g
                    amount[i,j,k] = g/100
                    score[i,j,k] = 100*g/(abs(g)+int(t['资金基数元'])*100)
                    samples.append(entry)
                else:
                    assert r['状态']=='invalid' and not entry['结算金额分']
                for value in (r['归一化得分'],entry['单局得分']):
                    assert abs(score[i,j,k]-float(value))<1e-10
            metrics[q,m] = {x:mean(json.loads(s[x]) for s in samples) for x in samples[0] if x.startswith(('收支元·','指标·'))}
        for j,seed in enumerate(seeds):
            x = amount[i,j]
            origins.append(dict(**openings[q,seed],
                    正收益数=(x>0).sum(),零收益数=(x==0).sum(),负收益数=(x<0).sum(),无效数=np.isnan(x).sum(),
                    第一名=models[score[i,j].argmax()]))
    assert len(set(r['SHA256'] for r in paths.values()))==220
    assert ((score==score.max(axis=2,keepdims=True)).sum(axis=2)==1).all()
    save('markets', origins)
    T = score.mean(axis=1)
    total = T.mean(axis=0)
    loo = (T.sum(axis=0)-T)/19
    tr, lr = rank(T), rank(loo)
    assert list(rank(total))==list(range(1,12))
    rng = np.random.default_rng(20261223)
    boot = np.zeros((10000,11))
    for block in score:
        boot += block[rng.integers(30,size=(10000,30))].mean(axis=1)/20
    lo, hi = np.percentile(boot,[2.5,97.5],axis=0)
    comparisons, contributions = [], []
    for a,b in combinations(range(11),2):
        d = T[:,a]-T[:,b]
        low, high = np.percentile(boot[:,a]-boot[:,b],[2.5,97.5])
        ab = dict(模型A=models[a],模型B=models[b])
        comparisons.append(dict(**ab,总分差=d.mean(),下限=low,上限=high,A领先题数=(d>0).sum(),B领先题数=(d<0).sum(),
                            A领先局数=(score[:,:,a]>score[:,:,b]).sum(),B领先局数=(score[:,:,a]<score[:,:,b]).sum()))
        for i,(q,t) in enumerate(tasks.items()):
            contributions.append(dict(**ab,题号=q,题目=t['题目'],题均分差=d[i],对总分差贡献=d[i]/20,剔除此题后分差=loo[i,a]-loo[i,b]))
    save('pairs',comparisons)
    save('contributions',contributions)
    summary, policies, questions = [], [], []
    winner = score.argmax(axis=2)
    for k,m in enumerate(models):
        x,y = amount[:,:,k],score[:,:,k]
        v = np.isfinite(x).sum()
        assert abs(total[k]-float(board[k]['均分']))<1e-10 and int(board[k]['排名'])==k+1
        assert [int(board[k][c]) for c in ('有效局','盈利局','无效局','单题第一')]==[v,(x>0).sum(),600-v,(tr[:,k]==1).sum()]
        summary.append(dict(排名=k+1,模型=m,推理强度=effort[m],总分=total[k],下限=lo[k],上限=hi[k],有效局=v,无效局=600-v,
                    正收益局=(x>0).sum(),零收益局=(x==0).sum(),负收益局=(x<0).sum(),有效局正收益率=(x>0).sum()/v,
                    正收益局平均分=y[x>0].mean(),负收益局平均分=y[x<0].mean(),题均分为正数目=(T[:,k]>0).sum(),
                    单题第一=(tr[:,k]==1).sum(),单局第一=(winner==k).sum(),跨正负策略数=((x>0).any(axis=1)&(x<0).any(axis=1)).sum(),
                    逐题剔除最好名次=lr[:,k].min(),逐题剔除最差名次=lr[:,k].max()))
        for i,(q,t) in enumerate(tasks.items()):
            r = submitted[q,m]
            assert abs(T[i,k]-float(r['归一化得分']))<1e-10 and tr[i,k]==int(r['同题名次'])
            assert abs(np.nanmean(x[i])-float(r['有效局平均收益元']))<=0.005000001 and r['题目']==t['题目']
            assert int(r['无效局'])==np.isnan(x[i]).sum() and effort[m]==r['推理强度']
            policies.append(dict(模型=m,总榜名次=k+1,题号=q,题目=t['题目'],计分口径=t['结算'],资金基数元=t['资金基数元'],
                 同题名次=tr[i,k],题均分=T[i,k],同题均分=T[i].mean(),相对同题均分的总分贡献=(T[i,k]-T[i].mean())/20,
                 有效局=np.isfinite(x[i]).sum(),无效局=np.isnan(x[i]).sum(),正收益局=(x[i]>0).sum(),零收益局=(x[i]==0).sum(),负收益局=(x[i]<0).sum(),
                 单局第一=(winner[i]==k).sum(),有效局平均收益元=np.nanmean(x[i]),剔除此题后总分=loo[i,k],剔除此题后名次=lr[i,k],**paths[q,m]))
    for i,(q,t) in enumerate(tasks.items()):
        x = amount[i]
        questions.append(dict(题号=q,题目=t['题目'],结算=t['结算'],资金基数元=t['资金基数元'],十一模型均分=T[i].mean(),最高题分=T[i].max(),最低题分=T[i].min(),
            最高题分模型=models[T[i].argmax()],有效局=np.isfinite(x).sum(),正收益局=(x>0).sum(),零收益局=(x==0).sum(),负收益局=(x<0).sum(),
            无效局=np.isnan(x).sum(),首位模型种数=len(set(winner[i])),题首位模型获单局第一次数=(winner[i]==T[i].argmax()).sum()))
        save('ledger/'+q+'_mean',[dict(模型=m,**metrics[q,m]) for m in models])
    save('summary',summary)
    save('by_question',questions)
    print('Reconciled 6600 settlements and scores with the final run index.')
    for c in ('经营净收益','增量净贡献',None):
        x = amount[[c is None or t['结算']==c for t in tasks.values()]]
        print(c,(x>0).sum(),(x==0).sum(),(x<0).sum(),np.isnan(x).sum(),(x>0).sum()/np.isfinite(x).sum())
    print('Mixed',sum(s['跨正负策略数'] for s in summary),'Markets',sum(r['正收益数']>0 for r in origins),
          sum(r['正收益数']==1 for r in origins),sum(r['正收益数']==0 and r['无效数']>0 for r in origins))
    return policies

if __name__=='__main__':
    run()
