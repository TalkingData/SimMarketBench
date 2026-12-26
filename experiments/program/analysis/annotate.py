"""Join the adjudicated source excerpts to task scores and compare groups."""
from audit import HERE, OUT, run, rows, save, mean

NAMES=['程序组织','方案选择','市场判断','试探与修正','收益与风险','执行与容错']
LABELS=[dict(C='对象控制',F='函数协作',S='集中函数'),
        dict(J='组合比较',V='逐项估值',R='条件规则',T='固定日程'),
        dict(M='响应估计',D='行情驱动',I='内部状态'),
        dict(E='主动探索',A='估计更新',R='反馈规则',O='未见修正'),
        dict(X='替代价值或风险',P='净额比较',G='代理指标'),
        dict(R='方案修复',B='生成时约束',F='仅有兜底',O='未见控制')]
METRICS="""授权广告天数 前七日广告授权元 后七日广告授权元
后26期授权推广期数 固定技师申请人次 完工单数
全期发券天数 试验申请次数 留单差笔
上架申请店次 撤柜申请店次 期末自有库存台数
首日申请改签份数 实际改签份数 零售留单数
发券天数 日均券额元 期末库存双数
全期普通邀约次 专场申请次 实际续投次
投放申请次 其中搜索申请次 留单差台
全期活动场 跟进工单次 通过验收数
开播申请天 常规申购件 期末余货件
主推款种数 组合段数 留单数
日均券价元 售出张数 核销张数
首周日均报价元 末周日均报价元 留订人数
发消息人次 前4周试听人次 试听总人次
正奖励空间次 辅导空间次 席位数
全期邀约次 零逐单补贴邀约次 新增送达单数
司机奖兑付笔数 乘客券兑付笔数 净增完单数
导师人日 连续核销商户数 新增核销笔数
全期正式报价次 全额订金正式报价次 空置间夜
基础价表相邻日变更次 预核验申请份 成交台数""".splitlines()

def main():
    programs = run()
    questions = sorted({p['题号'] for p in programs})
    decisions = {(r['题号'],r['模型']):r['决策说明'] for r in rows(HERE/'coding/decisions.csv')}
    proof = rows(OUT/'evidence.csv')
    labels = {(r['题号'],r['模型'],r['维度']):r for r in proof}
    metrics = {(q,r['模型']):r for q in questions for r in rows(OUT/'ledger'/(q+'_mean.csv'))}
    assert len(proof)==len(labels)==1320 and len(decisions)==len(programs)==220
    for p in programs:
        q,m = p['题号'],p['模型']
        for d,codes in zip(NAMES,LABELS):
            r = labels[q,m,d]
            assert all(r[k] in codes.values() for k in ('首遍','复核','标签'))
            p[d] = r['标签']
        p['决策说明'] = decisions[q,m]
        p['有效局行为均值'] = '，'.join(f"{k} {float(metrics[q,m]['指标·'+k]):,.2f}" for k in METRICS[int(q)-1].split())
    save('strategies',programs)
    totals = {r['模型']:float(r['总分']) for r in rows(OUT/'summary.csv')}
    counts, contrasts = [], []
    for m in totals:
        counts.append(dict(模型=m,**{v:sum(p[d]==v and p['模型']==m for p in programs) for d,c in zip(NAMES,LABELS) for v in c.values()}))
    save('styles',counts)
    for q in questions:
        task = [p for p in programs if p['题号']==q]
        for d,c in zip(NAMES,LABELS):
            for tag in c.values():
                left = [p for p in task if p[d]==tag]
                right = [p for p in task if p[d]!=tag]
                if not left or not right: continue
                def diff(fn):
                    return mean(map(fn,left))-mean(map(fn,right))
                contrasts.append(dict(题号=q,维度=d,标签=tag,该组数量=len(left),其余数量=len(right),
                    该组模型=' / '.join(p['模型'] for p in left),本题分差=diff(lambda p:float(p['题均分'])),
                    同批模型另19题分差=diff(lambda p:(totals[p['模型']]*20-float(p['题均分']))/19)))
    save('contrasts',contrasts)
    target = [x for x in contrasts if x['标签']=='响应估计']
    print('Agreement',sum(int(x['一致']) for x in proof))
    print('Response estimates',sum(x['响应估计'] for x in counts),len(target),sum(x['本题分差']>0 for x in target),
        mean(x['本题分差'] for x in target),mean(x['同批模型另19题分差'] for x in target))
    print(counts[2])
if __name__=='__main__':
    main()
