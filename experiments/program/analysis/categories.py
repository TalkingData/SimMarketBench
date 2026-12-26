"""Section 6.3. Group the audited task scores without changing the 20-task weights."""
import csv
from decimal import Decimal
from html import escape
from pathlib import Path
from statistics import mean

HERE = Path(__file__).resolve().parent
GROUPS = {
    '品牌推广与获客': ('01', '03', '07', '08'),
    '商品经营': ('04', '05', '06', '10', '11', '20'),
    '数字产品增长': ('09', '13', '14', '15'),
    '本地服务与平台运营': ('02', '12', '16', '17', '18', '19'),
}


def standings():
    with (HERE/'tables/strategies.csv').open(encoding='utf-8-sig') as src:
        scores = {(r['模型'], r['题号']): Decimal(r['题均分']) for r in csv.DictReader(src)}
    models = {m for m, _ in scores}

    def board(questions):
        values = {m: mean(scores[m, q] for q in questions) for m in models}
        return {m: (1 + sum(x > values[m] for x in values.values()), values[m])
                for m in sorted(models, key=lambda m: (-values[m], m))}

    overall = board(sum(GROUPS.values(), ()))
    groups = {name: board(tasks) for name, tasks in GROUPS.items()}
    return overall, groups


def heatmap(dest):
    overall, groups = standings()
    palette = ['#064e46', '#09685c', '#137b6c', '#48a696', '#77bfb0', '#98cfc3',
               '#b5dbd1', '#cde6de', '#dceee8', '#e8f3ef', '#f2f7f5']
    title = '四类经营任务中的模型排名'
    desc = '行按总榜排列。数字表示组内名次，颜色越深，名次越靠前。'
    svg = ['<svg xmlns="http://www.w3.org/2000/svg" width="1120" height="760" viewBox="0 0 1120 760" xml:lang="zh-CN" role="img" aria-labelledby="title desc">',
           f'<title id="title">{title}</title><desc id="desc">{desc}</desc>',
           '<style>text{font-family:"Helvetica Neue",Arial,"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif;font-variant-numeric:tabular-nums}</style>',
           '<rect width="1120" height="760" fill="white"/>']
    ink, muted, teal = '#15383e', '#47616a', '#08695f'

    def text(x, y, label, size=20, fill=ink, weight=500, align='start'):
        svg.append(f'<text x="{x}" y="{y}" text-anchor="{align}" font-size="{size}" font-weight="{weight}" fill="{fill}">{escape(str(label))}</text>')

    svg.append(f'<rect x="36" y="29" width="22" height="6" fill="{teal}"/>')
    text(68, 39, 'SimMarketBench    /    程序模式    /    图 7', 17, teal, 650)
    text(1084, 39, '2026.12.24      ·      v0.5', 16, muted, 500, 'end')
    text(34, 89, title, 32, ink, 680)
    text(36, 125, desc, 19, muted)
    for i, color in enumerate(palette):
        svg.append(f'<rect x="{784+i*27}" y="84" width="27" height="14" fill="{color}"/>')
    text(784, 123, '第 1 名', 16, muted)
    text(1081, 123, '第 11 名', 16, muted, 500, 'end')
    svg.append(f'<path d="M36 151H1084 M36 721H1084" stroke="{ink}" stroke-width="1.5"/>')
    text(61, 192, '总榜', 18, muted, 550, 'middle')
    text(112, 192, '模型', 18, muted, 550)
    for i, name in enumerate(groups):
        x = 428 + 187*i
        text(x, 184, name, 18, ink, 600, 'middle')
        text(x, 207, f'{len(GROUPS[name])} 题', 16, muted, 500, 'middle')
    compact = ['<table class="rank-grid" aria-label="四类经营任务中的模型排名，按总榜排列"><thead><tr>',
               '<th>模型</th><th>品牌<br>推广</th><th>商品<br>经营</th><th>数字<br>产品</th><th>本地服务<br>与平台</th></tr></thead><tbody>']
    for m, (pos, _) in overall.items():
        y = 221 + 45*(pos-1)
        svg.append(f'<g data-model="{escape(m)}"><path d="M36 {y-2}H326" stroke="#d8e3e4"/>')
        text(61, y+28, pos, 19, muted, 500, 'middle')
        text(112, y+28, m, 20, ink, 550)
        compact.append(f'<tr><th scope="row">{escape(m)}</th>')
        for i, (name, board) in enumerate(groups.items()):
            rank = board[m][0]
            x = 428 + 187*i
            fg = 'white' if rank <= 3 else '#102f31'
            compact.append(f'<td style="background:{palette[rank-1]};color:{fg}">{rank}</td>')
            svg.append(f'<g data-group="{name}"><rect x="{x-92}" y="{y}" width="184" height="42" fill="{palette[rank-1]}"/>')
            text(x, y+29, rank, 23, fg, 650, 'middle')
            svg.append('</g>')
        svg.append('</g>')
        compact.append('</tr>')
    text(36, 747, '各组按题目等权计算平均分，按未舍入的平均分排名。总榜按全部 20 题等权计算。', 17, muted)
    svg.append('</svg>')
    dest.write_text('\n'.join(svg)+'\n')
    return ''.join(compact)+'</tbody></table>'
