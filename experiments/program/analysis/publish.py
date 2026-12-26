from markdown import markdown

STYLE = """
*{box-sizing:border-box}body{margin:0;padding:4vh 5vw 10vh;color:#20313a;font:17px/1.9 -apple-system,"PingFang SC",system-ui,sans-serif}
header,nav,main,footer{max-width:818px;margin:auto}
header{color:#176658;font-size:15px}h1{color:#193b37;font-size:clamp(28px,5vw,39px);margin:0;line-height:1.4}
header h2{text-wrap:balance;line-height:1.5;font-size:23px;color:#20313a;margin:8px 0 18px}
nav{display:flex;flex-wrap:wrap;gap:0 19px;padding:10px 0;border-block:1px solid #d6e5e0;font-size:15px}
nav a{text-decoration:none}a{color:#09685c;text-underline-offset:.2em;overflow-wrap:anywhere}
a:hover{text-decoration:underline}strong{color:#163d38}
main h2,main h3{font-size:clamp(22px,3vw,27px);line-height:1.45;margin:1.8em 0 .7em;color:#153d37;scroll-margin-top:1em;text-wrap:balance}
main h4{font-size:20px;line-height:1.5;margin:1.6em 0 .5em;color:#174e44}
p{margin:.95em 0}ul,ol{padding-left:1.5em}li+li{margin-top:.55em}
.accounts{overflow:auto;margin:1.45em 0}table{border-collapse:collapse;width:100%;font-size:15px;font-variant-numeric:tabular-nums;line-height:1.6}
th,td{text-align:right;padding:9px 10px;border-bottom:1px solid #d7e2df;white-space:nowrap;vertical-align:top}
th:first-child,td:first-child{text-align:left}th{background:#f1f7f4;color:#163a35;font-weight:600}
.prose :is(th,td){white-space:normal;text-align:left} .prose :is(th,td):first-child{min-width:8em;width:21%}
figure{margin:1.9em auto .35em}figure img{width:100%;height:auto;display:block;border:1px solid #d6e5e0}
blockquote{margin:1.7em 0;padding-left:1em;border-left:3px solid #b3d1c9}blockquote p{margin:.65em 0}
.accounts+p>em:only-child{display:block;font-style:normal}
blockquote,.accounts+p>em:only-child,figure+p,footer{font-size:15px;line-height:1.75;color:#46605e}figure+p{margin:8px 0 2em}
footer{border-top:1px solid #d6e5e0;padding-top:1em;margin-top:3em}
code{font-size:.92em;overflow-wrap:anywhere}pre{overflow:auto;background:#f2f7f6;padding:1em;font:14px/1.6 Menlo,monospace}
math{font-size:1.35em;margin:1em auto}
section{border-top:2px solid #18685c;margin-top:3em;padding-top:.1em}section h2{margin-top:.9em}section:target{scroll-margin:1em}
@media(min-width:1100px){figure{margin-inline:calc((818px - min(88vw,1120px))/2)}}
@media(max-width:620px){body{font-size:16px;padding:3vh 4vw 9vh}nav{font-size:14px;gap:4px 14px}table{font-size:14px}td,th{padding:8px}
.prose,.prose tbody,.prose td{display:block;width:100%!important}.prose thead{position:absolute;clip-path:inset(50%)}.prose td{border:0;padding:6px 0}
.prose td:first-child{color:#176658;font-weight:600;border-top:1px solid #d6e5e0;padding-top:12px}}
@media(max-width:620px){#s6-4{text-wrap:wrap}#s6-4 ~ .accounts :is(td,th){padding-inline:4px}}
#s6-3-ranks{scroll-margin-top:1.5em}
.rank-grid{display:none}
@media screen and (max-width:700px){
figure.category>a{display:none}
.rank-grid{display:table;border-collapse:separate;border-spacing:2px;line-height:1.35}
.rank-grid :is(th,td){padding:6px 4px;text-align:center;border:0;vertical-align:middle;font-size:14px}
.rank-grid :is(th,td):first-child{white-space:normal;text-align:left;width:42%}
.rank-grid tbody th{background:white;font-weight:500}
.rank-grid td{font-size:16px;font-weight:600}}
.strategies :is(th,td){text-align:left;white-space:normal;vertical-align:middle;padding:10px 14px;line-height:1.6;text-wrap:pretty}
.strategies :is(th,td):first-child{width:18%;white-space:nowrap}
.strategies td:first-child a{font-weight:650}
.strategies td:nth-child(3){background:#f3f9f6}
.strategies td:nth-child(4){background:#fcf8f1}
.strategies th:nth-child(4){background:#f6efe2;color:#75502b}
#s6-4 ~ h4 span{scroll-margin-top:1.5em}
.strategies tbody tr:hover{background:#f6faf8}
@media screen and (min-width:920px){.strategies{margin-inline:calc((818px - min(92vw,1030px))/2)}}
@media screen and (max-width:760px){
.strategies :is(table,tbody,tr){display:block}
.strategies thead{position:absolute;clip-path:inset(50%)}
.strategies tr{border-top:1px solid #c8dcd5;padding:12px 0}
.strategies tbody tr td:nth-child(n){display:grid;grid-template-columns:3.2em 1fr;width:auto;border:0;padding:4px 6px;font-size:15px}
.strategies td::before{font-weight:500;color:#46605e}
.strategies td:first-child::before{content:"模型"}
.strategies td:nth-child(2)::before{content:"风格"}
.strategies td:nth-child(3)::before{content:"优势";color:#176658}
.strategies td:nth-child(4)::before{content:"局限";color:#75502b}}
@media print{.strategies :is(th,td){padding:4px;font-size:9pt}}
@media print{body{padding:0;font-size:11pt}nav,footer{display:none}table{font-size:9pt}figure{margin-inline:auto;break-inside:avoid;break-after:avoid}figure+p{font-size:9pt}h2,h3,h4,tr{break-inside:avoid;break-after:avoid}a{color:inherit;text-decoration:none}th,td{white-space:normal;padding:4px}}
"""


def page(dest,title,subtitle,nav,body,footer):
    links=''.join(f'<a href="{url}">{caption}</a>' for url,caption in nav)
    dest.write_text(f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>SimMarketBench · {title}</title><style>{STYLE}</style></head>
<body><header><h1>SimMarketBench</h1>{subtitle}<h2>{title}</h2></header>
<nav aria-label="章节">{links}</nav>
<main>{body}</main><footer>{footer}</footer></body></html>
''')


def convert(md):
    html=markdown(md,extensions=['tables','fenced_code'])
    return html.replace('<table>', '<div class="accounts"><table>').replace('</table>', '</table></div>')
