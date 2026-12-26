"""Build editable, standalone Chinese SVGs from the unrounded analysis tables."""
from html import escape
from pathlib import Path
import csv

HERE = Path(__file__).resolve().parent
OUT = HERE.parents[2]/'docs/figures'
OUT.mkdir(exist_ok=True)
ink, mute, teal, pale, line, amber = '#15383e','#47616a','#08695f','#e5f4ef','#d8e3e4','#9a4a21'


def records(name):
    with (HERE/'tables'/(name+'.csv')).open(encoding='utf-8-sig') as f:
        return list(csv.DictReader(f))


summary = records('summary')
names = [v['模型'] for v in summary]
tasks = records('by_question')
cells = {(x['题号'],x['模型']):x for x in records('strategies')}


def fmt(v, n=2):
    return f'{float(v):.{n}f}'.replace('-','−')


def text(x, y, s, size=20, color=ink, weight=450, anchor='start'):
    body.append(f'<text x="{x:g}" y="{y:g}" text-anchor="{anchor}" font-size="{size}" font-weight="{weight}" fill="{color}">{escape(str(s))}</text>')


def rect(x,y,w,h,fill,stroke='none',sw=0):
    body.append(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>')


def rule(x,y,end,bottom,color=line,width=1):
    body.append(f'<line x1="{x:g}" y1="{y:g}" x2="{end:g}" y2="{bottom:g}" stroke="{color}" stroke-width="{width}"/>')


def dot(x,y,r,color,stroke='white',width=1.7):
    body.append(f'<circle cx="{x:g}" cy="{y:g}" r="{r:g}" fill="{color}" stroke="{stroke}" stroke-width="{width}"/>')


def start(no,title,sub,w=1360,h=790):
    global body,W,H
    W,H=w,h
    body=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" xml:lang="zh-CN" role="img" aria-labelledby="title desc">',
          f'<title id="title">{escape(title)}</title><desc id="desc">{escape(sub)}</desc>',
          '<style>text{font-family:"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;font-variant-numeric:tabular-nums}</style>']
    rect(0,0,w,h,'white')
    rect(42,29,22,6,teal)
    text(76,39,f'SimMarketBench    /    程序模式    /    图 {no}',17,teal,650)
    text(w-42,39,'2026.12.24      ·      v0.5',16,mute,500,'end')
    text(40,88,title,34,ink,680)
    text(42,126,sub,20,mute)
    rule(42,149,w-42,149,ink,1.5)


def finish(name,foot):
    rule(42,H-65,W-42,H-65,ink,1.4)
    text(42,H-26,foot,18,mute)
    body.append('</svg>')
    (OUT/(name+'.svg')).write_text('\n'.join(body)+'\n')


def interval(x,y,low,high,value,c):
    rule(x(low),y,x(high),y,c,3.2)
    for a in [low,high]:
        rule(x(a),y-6,x(a),y+6,c,2)
    dot(x(value),y,7,c)


def ranking():
    start(5,'11 个模型的经营表现','圆点表示 20 题等权总分，横线为 95% 市场重采样区间。每题使用一份选定策略，在 30 个共享市场中复评。',h=818)
    x=lambda a: 393+(a+23)*19.6
    for a,label,anc in [(42,'名次','start'),(99,'模型','start'),(941,'总分','end'),(1054,'有效局','end'),(1197,'正收益率','end'),(1316,'单题第一','end')]:
        text(a,185,label,18,mute,550,anc)
    rule(42,203,1318,203)
    rect(42,204,1276,49,pale)
    for t in [-20,-15,-10,-5,0]:
        rule(x(t),203,x(t),751,line if t else '#8ca1a5',1.4)
        text(x(t),185,fmt(t,0),18,mute,500,'middle')
    for i,r in enumerate(summary):
        y=229+i*49.6
        c=teal if i==0 else ink
        text(63,y+7,i+1,20,mute,500,'middle')
        text(99,y+7,r['模型'],20,c,650 if not i else 500)
        interval(x,y,float(r['下限']),float(r['上限']),float(r['总分']),teal)
        text(941,y+7,fmt(r['总分'],2),21,c,650,'end')
        text(1054,y+7,r['有效局']+'/600',19,c,500,'end')
        text(1197,y+7,f"{float(r['有效局正收益率']):.2%}",20,c,500,'end')
        text(1316,y+7,r['单题第一'],20,c,500,'end')
        if i<10: rule(42,y+24.6,1318,y+24.6)
    finish('program-performance','正收益率以有效局为分母。无效局按 −100 分计入总分。')


def heatmap():
    start(6,'20 道经营任务的策略得分','每格为 30 局平均分。深框标出按未舍入值确定的单题第一。',w=1510,h=1215)
    colors=['#733627','#a95034','#d88156','#f3ba8e','#fcdfc5','#fcf2e7','#e4f4ee','#a6dccc','#4ea998','#08685d']
    breaks=[-50,-35,-20,-10,-5,0,5,10,20]
    for i,c in enumerate(colors):
        rect(783+i*68,84,68,15,c)
    for i,t in enumerate(breaks):
        text(783+(i+1)*68,121,fmt(t,0),15,mute,550,'middle')
    # Two lines for the model identifiers, sorted by the main table.
    heads=[('GPT-6.3','Astra'),('MiniMax','M4'),('Seed','Evolving'),('Qwen','4 Max'),('Gemini','4 Carbon'),('HY','4'),('GLM','5.4'),('DeepSeek','V4.1 Flash'),('Claude','Fable 5.2'),('Claude','Opus 5.6'),('Kimi','K3.1 Pro')]
    assert all((a+b).replace(' ','').replace('-','')==m.replace(' ','').replace('-','') for (a,b),m in zip(heads,names))
    text(42,194,'题号与经营任务',19,mute,550)
    x0,dx,y0,dy = 277,108,223,45.5
    for j,(a,b) in enumerate(heads):
        x=x0+(j+.5)*dx
        text(x,179,a,18,ink,600,'middle')
        text(x,203,b,18,ink,600,'middle')
    for i,t in enumerate(tasks):
        y=y0+i*dy
        q=t['题号']
        text(42,y+29,q,19,mute,500)
        text(86,y+29,t['题目'],20,ink,500)
        for j,m in enumerate(names):
            r=cells[q,m]
            v=float(r['题均分'])
            best=r['同题名次']=='1'
            ix=sum(v>=n for n in breaks)
            x=x0+dx*j
            rect(x+1,y+1,dx-2,dy-2,colors[ix])
            if best: rect(x+2.5,y+2.5,dx-5,dy-5,'none',ink,3)
            text(x+dx/2,y+29,fmt(v,2),20,'#fff' if ix in (0,1,9) else '#102f33',700 if best else 475,'middle')
    finish('program-task-scores','色阶按图例分段，暖色为负分，绿色为非负分。经营净收益题的零点为收支平衡，增量题的零点为与自然或日常经营持平。')


