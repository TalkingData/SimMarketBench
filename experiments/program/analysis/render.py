"""Build chapter 6 and its linked source notes offline."""
from html import escape
from pathlib import Path
from statistics import mean
import re
from os.path import relpath
import figures
from categories import heatmap
HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[2]/'docs'
from publish import page, convert
from figures import records

def chapter():
    figures.ranking()
    figures.heatmap()
    compact = heatmap(DOCS/'figures/program-category-ranks.svg')
    s=(DOCS/'SimMarketBench_技术报告.md').read_text()
    section=s[s.index('## 6　实验与分析'):s.index('## 7　讨论与结论')]
    heading,md=section.split('\n',1)
    md=md.replace('$C_j>0$','<i>C</i><sub>j</sub> &gt; 0').replace('$j$','<i>j</i>').replace('$P$','<i>P</i>')
    eq=r'S_j(P)=100\frac{P}{|P|+C_j}.'
    assert eq in md
    math='<math display="block" aria-label="单局得分等于一百乘以收益除以收益绝对值与资金基数之和"><msub><mi>S</mi><mi>j</mi></msub><mo stretchy="false">(</mo><mi>P</mi><mo stretchy="false">)</mo><mo>=</mo><mn>100</mn><mfrac><mi>P</mi><mrow><mrow><mo stretchy="false" rspace="0.05em">|</mo><mi>P</mi><mo stretchy="false" lspace="0.05em">|</mo></mrow><mo>+</mo><msub><mi>C</mi><mi>j</mi></msub></mrow></mfrac></math>'
    md=md.replace('$$\n'+eq+'\n$$','MATHBLOCK')
    for original, generated in [('05-performance.svg', 'program-performance.svg'),
                                ('06-scores.png', 'program-task-scores.svg'),
                                ('07-ranks.svg', 'program-category-ranks.svg')]:
        md = md.replace('figures/' + original, 'figures/' + generated)
    html=convert(md).replace('<p>MATHBLOCK</p>',math)
    html=re.sub(r'<div class="accounts">(?=<table>\s*<thead>\s*<tr>\s*<th>模型</th>\s*<th>风格</th>\s*<th>优势</th>\s*<th>局限</th>)',
                '<div class="accounts strategies">',html)
    html=re.sub(r'<h3>6\.(\d)',r'<h3 id="s6-\1">6.\1',html)
    html=re.sub(r'<p>(<img alt="[^"]*" src="([^"]+)" />)</p>',r'<figure><a href="\2" aria-label="打开原尺寸图表">\1</a></figure>',html)
    html=html.replace('<figure><a href="figures/program-category-ranks.svg"',
                      '<figure class="category">'+compact+'<a href="figures/program-category-ranks.svg"')
    # Chapter links originate in docs/, but the HTML lives beside the analysis.
    def rebase(match):
        attr, path = match.groups()
        return attr + relpath(DOCS/path, HERE)
    html = re.sub(r'((?:href|src)=")(?![a-z]+:)([^"#]+)', rebase, html)
    nav=[('../../../docs/SimMarketBench_技术报告.md','← 技术报告'),('#s6-1','6.1　实验设置与测评协议'),
         ('#s6-2','6.2　模型经营表现'),('#s6-3','6.3　不同经营任务中的模型表现'),('#s6-4','6.4　经营策略与行为分析')]
    page(HERE/'SimMarketBench-Experiments.html',heading[3:],'技术报告 v0.35 · 2026 年 12 月 24 日 · 6.1–6.4',nav,html,
         '<a href="report.html">策略与逐题账目</a>　·　<a href="report.html#audit">数据审计与统计附表</a>')


def appendix():
    scores = records('summary')
    strategies = records('strategies')
    evidence = {}
    for e in records('evidence'):
        evidence.setdefault((e['模型'],e['题号']),[]).append(e)
    body = [convert("""### <span id="audit">交卷与复评</span>

[最终榜单](../README.md#最终榜单)包含 11 个模型，每个模型每题选一份程序。脚本将 220 份源码的 SHA-256 与交卷记录比对，并按题号和种子关联 600 个市场的起点摘要。每个市场只提供一组摘要，无法逐份复核原始观测。

有效局按收支项目核到人民币分，再用资金基数计算分数。20 个无效局没有结算金额，统一按 −100 分计入成绩。正文正收益率以完成结算的局数为分母。最终归档 ranking.csv 的“盈利率”以计划局数为分母，遇到无效局时两个百分比会有差别。两者的正收益局数、综合分和排名一致。

[选用交卷](tables/submissions.csv) · [实验配置](tables/models.csv) · [600 个市场](tables/markets.csv) · [逐题统计](tables/by_question.csv) · [综合分与区间](tables/summary.csv) · [配对分差](tables/pairs.csv) · [逐题剔除](tables/strategies.csv) · [复核步骤](../README.md#复算步骤)

### <span id="models">按模型查阅 220 份策略</span>

每份程序列出主要决策、有效局行动均值、得分和对应源码摘录。每题的收支表包含 11 个模型，可以按相同种子对照。点击模型名称可跳到该模型的 20 道题。
""")]
    body.append('<p>'+'　·　'.join(f'<a href="#m{int(r["排名"]):02}">{r["模型"]}</a>' for r in scores)+'</p>')
    body.append(convert("""### <span id="method">从代码到经营行为</span>

两遍标注按同一份[六维手册](coding/guide.md)进行。对照程序最后实际调用的决策路径，每个维度选一个最能概括主要做法的标签。标签是类别，各标签之间没有高低次序。标注时的模型身份可见性见手册。 1,320 项中有 1,262 项一致（95.6%）。这里衡量两遍分类的一致程度，无法据此判断分类正确率。

[逐项标签与源码证据](tables/evidence.csv) · [逐题策略与得分](tables/strategies.csv)

### <span id="dimensions">同题估计市场反应的两组程序</span>

对每一题，先算明确估计顾客或同行反应的一组与其余程序的平均分差，再将这两组模型在其余 19 题上的分差列在旁边。只列两组都有程序的题，末行对这些题等权平均。程序的其他选择也可能影响得分，分差不代表加入一个预测公式能提高多少分。[复算六维比较](../README.md#复算步骤)
"""))
    selected = [r for r in records('contrasts') if r['标签']=='响应估计']
    fields = ['本题分差','同批模型另19题分差']
    matrix = ['|题号|估计反应|其余|本题分差|其余 19 题分差|','|---|---:|---:|---:|---:|']
    for r in selected:
        matrix.append('|'.join([r['题号'],r['该组数量'],r['其余数量'],*[f'{float(r[k]):+.2f}' for k in fields]]))
    matrix.append('平均| | |'+'|'.join(f'{mean(float(r[k]) for r in selected):+.2f}' for k in fields))
    body.append(convert('\n'.join(matrix)))
    special = {('03','06'):('SeedEvolvingMax','每日客群、商品和券额'),('03','17'):('SeedEvolvingMax','逐日收支'),('04','13'):('Qwen-4-Max','每日订阅报价')}
    for model in scores:
        m = model['模型']
        idx = f"{int(model['排名']):02}"
        block = [r for r in strategies if r['模型']==m]
        body.append(f'<section id="m{idx}"><h2>{m}</h2><p>总榜第 {int(idx)} 名　综合分 {float(model["总分"]):.2f}　正收益 {model["正收益局"]} / {model["有效局"]} 局　<a href="#models">返回模型索引</a></p>')
        body.append('<p>'+'　'.join(f'<a href="#m{idx}-{r["题号"]}">{r["题号"]}</a>' for r in block)+'</p>')
        for r in block:
            q = r['题号']
            body.append(f'<article id="m{idx}-{q}"><h4>{q}　{r["题目"]} · {m}</h4>')
            body.append(f'<p>同题第 {r["同题名次"]} 名　{float(r["题均分"]):.2f} 分　平均{r["计分口径"]} {float(r["有效局平均收益元"]):,.2f} 元　正收益 {r["正收益局"]} / {r["有效局"]} 局</p>')
            body.append(f'<p>{escape(r["决策说明"])}</p><p>有效局均值　{escape(r["有效局行为均值"])}</p>')
            body.append('<details><summary>展开六项标注和源码依据</summary>')
            for e in evidence[m,q]:
                span = e['起始行'] if e['起始行']==e['结束行'] else e['起始行']+'–'+e['结束行']
                body.append(f'<p><strong>{e["维度"]}　{e["标签"]}</strong>　<span>第 {span} 行</span></p><pre>{escape(e["源码摘录"])}</pre>')
                if e['裁定依据']:
                    body.append('<p>'+escape(e['裁定依据'])+'</p>')
            body.append(f'</details><p><a href="tables/evidence.csv">源码摘录与裁定</a> · <a href="tables/ledger/{q}.csv">逐局明细</a>')
            if (idx,q) in special:
                path,text = special[idx,q]
                body.append(f' · <a href="cases/{q}/{path}.csv">{text}</a>')
            body.append(f' · <a href="#m{idx}">返回题号</a></p></article>')
        body.append('</section>')
    nav = [('SimMarketBench-Experiments.html#s6-4','← 第六章'),('#models','模型索引'),('#method','标注复核'),('#dimensions','分组比较')]
    import publish
    publish.STYLE += """article{border-top:1px solid #cfdfdc;scroll-margin-top:1em}article h4{margin-top:1em}
article p{margin:.55em 0}article p:nth-child(2),article p:nth-child(4),article p:last-child{font-size:15px;color:#496562}
details{padding:.5em 1em;background:#f2f7f6}summary{cursor:pointer;color:#165a50}pre{white-space:pre-wrap;overflow-wrap:anywhere;padding:0}"""
    page(HERE/'report.html','策略与逐题账目','技术报告 v0.35 · 第六章附录 · 2026 年 12 月 24 日',nav,''.join(body),
         '<a href="#models">返回模型索引</a>　·　<a href="SimMarketBench-Experiments.html">返回第六章</a>')

if __name__=='__main__':
    chapter()
    appendix()
