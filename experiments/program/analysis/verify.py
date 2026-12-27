"""Cross-check scores, manuscript, independent resampling, rendered charts and links."""
from pathlib import Path
from decimal import Decimal as D
from statistics import mean
from xml.etree import ElementTree as ET
from bs4 import BeautifulSoup
import numpy as np
from audit import HERE, RUNS, FINAL, OUT, rows, read
from categories import GROUPS

if not __debug__:
    raise RuntimeError('Run without -O')

docs = RUNS.parent.parent/'docs'
html = HERE/'SimMarketBench-Experiments.html'
paper = (docs/'SimMarketBench_技术报告.md').read_text()
index = HERE/'report.html'
pages = {p:BeautifulSoup(p.read_text(),'html.parser') for p in (html,index)}
chapter,notes = pages.values()
def table(name):
    return rows(OUT/(name+'.csv'))

board = rows(FINAL/'ranking.csv')
models = [r['模型'] for r in board]
qs = [f'{i:02}' for i in range(1,21)]
seeds = read(FINAL/'seeds.json')
assert sorted(sum(GROUPS.values(),())) == qs
assert len(set(models))==11
submissions = table('submissions')
assert len(submissions) == 220 and sum(int(r['作答超时']) for r in submissions) == 20
assert [sum(r['是否补跑'] == flag for r in submissions) for flag in ('是','否','未标注')] == [27,18,175]
assert [r['模型'] for r in table('models')] == models
for config in table('models'):
    group = [r for r in submissions if r['模型'] == config['模型']]
    assert len(group) == int(config['交卷数']) == 20
    assert sum(r['单次输出参数'] == '未核实' for r in group) == int(config['上限未核实数'])
    assert sum(int(r['作答超时']) for r in group) == int(config['超时数'])
    assert all(r['推理强度'] == config['推理强度'] for r in group)
    for field, flag, key in [('是否补跑','是','已知补跑题号'), ('作答超时','1','超时题号')]:
        assert ('、'.join(r['题号'] for r in group if r[field] == flag) or '—') == config[key]
assert sum(int(r['上限未核实数']) for r in table('models'))==24
caps = {r['题号']:D(r['资金基数元']) for r in table('by_question')}
scores, payouts = {}, {}
for r in rows(FINAL/'markets.csv'):
    q,m,seed = r['题号'],r['模型'],int(r['种子'])
    key = (q,m,seed)
    assert key not in scores
    if r['状态']=='ok':
        gain = D(r['收益元'])
        payouts[key] = gain
        scores[key] = 100*gain/(caps[q]+abs(gain))
    else:
        assert r['状态']=='invalid' and q=='04'
        scores[key] = D(-100)
assert len(scores)==6600 and len(payouts)==6580 and sum(x>0 for x in payouts.values())==1114
t = {(q,m):mean(scores[q,m,s] for s in seeds) for m in models for q in qs}
av = {m:mean(t[q,m] for q in qs) for m in models}
assert sorted(models,key=av.get,reverse=True)==models
assert sum(min(scores[q,m,s] for s in seeds)<0<max(scores[q,m,s] for s in seeds) for q,m in t)==144
programs = table('strategies')
assert len(programs)==220
fingerprints = {(r['题号'],r['模型']):r['策略SHA256'] for r in table('submissions')}
assert len(set(fingerprints.values()))==220
for r in programs:
    q,m = r['题号'],r['模型']
    assert abs(D(r['题均分'])-t[q,m])<D('1e-10')
    assert int(r['同题名次'])==1+sum(t[q,z]>t[q,m] for z in models)
    assert int(r['剔除此题后名次'])==1+sum(20*av[z]-t[q,z]>20*av[m]-t[q,m] for z in models)
    assert fingerprints[q,m]==r['SHA256']
    assert len([s for s in seeds if (q,m,s) in payouts])==int(r['有效局'])
assert len(table('contributions'))==1100 and len(table('pairs'))==55
# Same random draws as audit.py, now aggregate by frequencies.
rng = np.random.default_rng(20261223)
draws = np.zeros((10000,11))
for q in qs:
    a = np.array([[float(scores[q,m,s]) for m in models] for s in seeds])
    counts = np.array([np.bincount(row,minlength=30) for row in rng.integers(30,size=(10000,30))])
    draws += counts@a/600
for r in table('summary')+table('pairs'):
    m = r.get('模型',r.get('模型A'))
    x = draws[:,models.index(m)]
    if '模型B' in r:
        x = x-draws[:,models.index(r['模型B'])]
        assert abs(float(av[m]-av[r['模型B']])-float(r['总分差']))<1e-10
    else:
        assert abs(float(av[m])-float(r['总分']))<1e-10
    assert np.allclose(np.quantile(x,[.025,.975]),[float(r['下限']),float(r['上限'])],atol=1e-10,rtol=0)
print('PASS 6600 scores, 220 programs, 220 leave-one-out ranks, 11 intervals and 55 paired intervals')

proof = table('evidence')
assert len(proof)==1320 and sum(int(r['一致']) for r in proof)==1262
assert len({(r['题号'],r['模型'],r['维度']) for r in proof})==1320
sources = {(r['题号'],r['模型']):(OUT/r['策略路径']).read_text().splitlines() for r in submissions}
for r in proof:
    lines = sources[r['题号'],r['模型']]
    start, end = int(r['起始行']), int(r['结束行'])
    assert 1 <= start <= end <= len(lines)
    assert r['源码摘录'] == '\n'.join(lines[start-1:end])
    assert r['一致']==str(int(r['首遍']==r['复核']))
    if r['一致']=='0': assert r['裁定依据']
response = {(r['题号'],r['模型']) for r in programs if r['市场判断']=='响应估计'}
assert len(response)==164
diff, ref = [], []
for q in qs:
    a = {m for m in models if (q,m) in response}
    b = set(models)-a
    if not a or not b: continue
    diff.append(mean(t[q,m] for m in a)-mean(t[q,m] for m in b))
    ref.append(mean(t[x,m] for m in a for x in qs if x!=q)-mean(t[x,m] for m in b for x in qs if x!=q))
assert (len(diff),sum(x>0 for x in diff),round(mean(diff),2),round(mean(ref),2))==(16,12,D('6.30'),D('3.08'))

def sample(q,i):
    return [r for r in table('ledger/'+q) if r['模型']==models[i-1]]

def avg(q,i,k):
    return mean(D(r[k]) for r in sample(q,i) if r['状态']=='ok')

def money(q,i):
    return avg(q,i,'结算金额分')/100

assert round(money('12',3)-money('12',1))==4866
assert sum(int(a['结算金额分'])>int(b['结算金额分']) for a,b in zip(sample('12',3),sample('12',1)))==25
assert round(avg('05',3,'指标·实际改签份数'))==6995
assert round(avg('05',3,'指标·零售留单数')-avg('05',1,'指标·零售留单数'))==2682
assert round(t['06',models[2]]-t['06',models[0]],2)==D('0.08') and round(money('06',1)-money('06',3))==2519
assert all(avg('06',3,'指标·留单数')>avg('06',i,'指标·留单数') and avg('06',3,'指标·期末库存双数')<avg('06',i,'指标·期末库存双数') for i in range(1,12) if i!=3)
shoes = rows(HERE/'cases/06/SeedEvolvingMax.csv')
for d in range(1,14):
    combos = {tuple(r[k] for k in ('客群','鞋款','页面','券额元')) for r in shoes if int(r['天'])==d}
    if d<=12: assert len(combos)==1 and next(iter(combos))[-1]=='20'
    else: assert len(combos)==11
rides = rows(HERE/'cases/17/SeedEvolvingMax.csv')
phases = [sum(D(r['扣补贴后新增贡献元']) for r in rides if start<=int(r['天'])<=end)/30 for start,end in [(1,8),(9,14)]]
assert list(map(round,phases))==[-12680,782] and round(money('17',3))==-24219
assert abs(sum(phases)-12320-money('17',3))<D('1e-8')
assert round(money('09',5)-money('09',3),2)==D('66425.67')
assert round(money('13',4)-money('13',3),-2)==12000
assert all(int(a['结算金额分'])<int(b['结算金额分']) for a,b in zip(sample('02',11),sample('02',3)))
assert sum(-D(r['收支元·留单优惠'])*95>35205*int(r['增加量']) for r in sample('03',11))==27
print('PASS 1320 code excerpts, classifications, matched comparisons, case-study ledgers')

def svg(name):
    return ET.parse(docs/'figures'/f'program-{name}.svg').getroot()

def fmt(v):
    return f'{v:.2f}'.replace('-','−')

fig5,fig6,fig7 = map(svg,['performance','task-scores','category-ranks'])
assert [Path(img['src']).name for img in chapter.select('figure img')] == [
    'program-performance.svg', 'program-task-scores.svg', 'program-category-ranks.svg']
grid = chapter.select('.rank-grid tbody tr')
for i,m in enumerate(models):
    vals = [x.text for x in fig5.findall('{*}text') if abs(float(x.get('y'))-236-i*49.6)<.01]
    pos = sum(g>0 for (q,z,s),g in payouts.items() if z==m)
    n = sum(z==m for q,z,s in payouts)
    assert vals==[str(i+1),m,fmt(av[m]),f'{n}/600',f'{pos/n:.2%}',board[i]['单题第一']]
    assert abs(float(fig5.findall('{*}circle')[i].get('cx'))-(393+(23+float(av[m]))*19.6))<.001
    ranks = []
    for group in GROUPS.values():
        u = {z:mean(t[q,z] for q in group) for z in models}
        ranks.append(str(1+sum(v>u[m] for v in u.values())))
    assert [x.text for x in fig7.findall('{*}g')[i].findall('{*}g/{*}text')]==ranks
    assert [x.get_text() for x in grid[i].select('th,td')]==[m,*ranks]
for i,q in enumerate(qs):
    cells = [x for x in fig6.findall('{*}text') if float(x.get('y'))==252+i*45.5][-11:]
    assert [x.text for x in cells]==[fmt(t[q,m]) for m in models]
    assert [x.get('font-weight')=='700' for x in cells]==[t[q,m]==max(t[q,z] for z in models) for m in models]
    assert any(x.get('stroke-width')=='3' and float(x.get('y'))==225.5+45.5*i and float(x.get('x'))==279.5+108*max(range(11),key=lambda j:t[q,models[j]]) for x in fig6.findall('{*}rect'))
assert len(notes.select('article'))==len(notes.select('details'))==220 and len(notes.select('pre'))==1320
assert [x.get_text() for x in chapter.select('.strategies tbody tr td:first-child')]==models
assert len(chapter.select('.strategies td'))==44
for p,doc in pages.items():
    assert len(doc.select('[id]'))==len({a['id'] for a in doc.select('[id]')})
    for a in doc.select('[href],[src]'):
        url = a.get('href') or a.get('src')
        link,_,anchor = url.partition('#')
        file = (p.parent/link).resolve() if link else p
        assert file.is_file(),url
        if anchor and file.suffix == '.md':
            assert '## ' + anchor in file.read_text().splitlines(),url
        elif anchor:
            assert pages[file].find(id=anchor),url
    assert all('**' not in x.get_text() for x in doc.select('p, h3, h4, td'))
assert '技术报告（中文版）' in paper and '144 份' in paper and '1,114' in paper
print('PASS all chart values and winners, all section anchors and file links')
