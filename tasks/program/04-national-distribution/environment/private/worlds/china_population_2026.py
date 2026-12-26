"""2026 基础市场开局的内地 31 省人口，采用 2025 年末已发布数据。

国家统计局“国家数据”→ 分省年度数据 → 人口 → 总人口 → 年末常住人口。
https://data.stats.gov.cn/dg/website/page.html#/pc/national/home
2025YY，分省年度指标目录 755d5f6efbcf41a6a411ad819aa93c17，
指标 4810ad6e9ddc41fc804a66134afe587f。原值为整数万人，31 行合计
140,289 万人。全国公报的 140,489 万人还包括现役军人，保留两者口径。
https://www.stats.gov.cn/xxgk/sjfb/tjgb2020/202602/t20260228_1962662.html

复查官方公开查询时，分省年度库 rootId 为 c4d82af16c3d4f0cb4f09d4af7d5888e。
在 https://data.stats.gov.cn/dg/website/publicrelease/web/external 下，
GET getDasByDaCatalogId?daCid=a10dceae75d245008bf4b9a0e6fe1d55 得到地区列表。
POST stream/esData 使用上述目录 cid、单项 indicatorIds 和 rootId，daCatalogId 留空，
das 取各区的 {text: show_name, value: name_value}，showType 为 "2"，
dts 为 ["2025YY-2025YY"]，逐省读 data[].values[0].value（万人）。

各省城镇人数保留地方公报的发布精度。四行只采用年末城镇人口比重，依
_URBAN_BASIS_POINTS 估算。乡村取省总数减城镇数。城镇内部以七普本省
城市和镇的相对人数拆分，四舍五入到人并保持总数；这些拆分数均为模拟值。
"""
from .china_population import populations as census_populations


# 省、年末常住人口（万人）、年末城镇人口（人，None 表示按公布比重估算）、城镇数据出处。
_PROVINCES = (
    ("北京", 2180, 19_249_000, "https://www.beijing.gov.cn/cs/gncs/zcwj/202603/t20260327_4568228.html"),
    ("天津", 1363, 11_750_000, "https://www.tj.gov.cn/sq/tjgb/202603/t20260327_7271193.html"),
    ("河北", 7354, None, "https://www.hbshgzb.gov.cn/2026-04/13/content_9499919.htm"),
    ("山西", 3424, 23_060_900, "https://tjj.shanxi.gov.cn/tjsj/tjgb/ndtjgb/202603/t20260325_10086634.shtml"),
    ("内蒙古", 2374, 16_970_000, "https://tj.nmg.gov.cn/tjyw/tjgb/ndtjgb/202604/t20260409_2886936.html"),
    ("辽宁", 4131, 30_830_000, "https://www.ln.gov.cn/web/sqgk/rkymz/2026040909454235369/index.shtml"),
    ("吉林", 2297, 15_348_800, "https://tjj.jl.gov.cn/tjsj/tjgb/ndgb/202604/t20260427_3627028.html"),
    ("黑龙江", 3001, 20_700_000, "https://tjj.hlj.gov.cn/tjj/c106779/202603/c00_31925539.shtml"),
    ("上海", 2485, None, "https://paper.people.com.cn/rmrbhwb/pc/content/202611/19/content_30192193.html"),
    ("江苏", 8518, None, "https://tj.jiangsu.gov.cn/art/2026/3/19/art_85764_11744302.html"),
    ("浙江", 6701, 51_170_000, "https://zjzd.stats.gov.cn/zwgk/zfxxgkml/tjxx/tjgb/art/2026/art_48c3c7315981425f9c25b53eab4d65d0.html"),
    ("安徽", 6082, 38_680_000, "https://ah.anhuinews.com/szxw/202603/t20260319_9164280.html"),
    ("福建", 4190, 30_410_000, "https://fj.gov.cn/zwgk/sjfb/tjgb/202603/t20260313_7109476.htm"),
    ("江西", 4474, 28_990_000, "https://epaper.jxxw.com.cn/html/2026-03/27/content_7_88438.htm"),
    ("山东", 10043, None, "https://www.sdxc.gov.cn/jryw/snzdxw/202603/t20260303_17499908.htm"),
    ("河南", 9744, 58_420_000, "https://www.hnwx.gov.cn/2026/04-17/75329.html"),
    ("湖北", 5811, 39_160_000, "https://tjj.hubei.gov.cn/tjsj/tjgb/ndtjgb/qstjgb/202603/t20260318_5894639.shtml"),
    ("湖南", 6492, 40_900_000, "https://tjj.hunan.gov.cn/hntj/tjgz/tjyw/sjyw/202603/t20260325_33940711.html"),
    ("广东", 12859, 98_470_000, "https://epaper.nfnews.com/nfdaily/html/202603/31/content_10166728.html"),
    ("广西", 4989, 28_980_000, "https://tjj.gxzf.gov.cn/tjsj/tjgb/qqgb/t27449418.shtml"),
    ("海南", 1055, 6_762_200, "https://stats.hainan.gov.cn/tjj/ywdt/xwfb/202605/t20260509_4071972.html"),
    ("重庆", 3187, 23_273_400, "https://tjj.cq.gov.cn/zwgk_233/fdzdgknr/tjxx/sjjd_55469/202603/t20260326_15568538.html"),
    ("四川", 8318, 51_060_000, "https://sczgb.org.cn/nd.jsp?id=3969"),
    ("贵州", 3857, 22_240_000, "https://kjt.guizhou.gov.cn/xwzx/mtjj/202601/t20260122_89325017.html"),
    ("云南", 4644, 25_550_000, "https://stats.yn.gov.cn/zwgk/zfxxgk/fdzdgknr/tjsj/tjgb/202603/t20260331_3052712.html"),
    ("西藏", 374, 1_500_000, "https://www.xizang.gov.cn/zwgk/zfsj/ndtjgb/202603/t20260331_532204.html"),
    ("陕西", 3936, 26_440_000, "https://esb.sxdaily.com.cn/pad/content/202604/15/content_2045480.html"),
    ("甘肃", 2443, 14_190_000, "https://ydyl.gansu.gov.cn/gsydyl/news/gsdt/202603/t20260323_34819.html"),
    ("青海", 592, 3_830_000, "https://epaper.tibet3.com/qhrb/html/202602/28/content_261332.html"),
    ("宁夏", 732, 5_060_000, "https://tj.nx.gov.cn/tjsj_htr/tjgb_htr/202604/t20260409_5213277.html"),
    ("新疆", 2639, 16_260_000, "https://www.xinjiang.gov.cn/xinjiang/tjgb/202607/2bb53ad182344d03a31714993ecd71af.shtml"),
)

# 1 基点 = 0.01 个百分点。上海采用《中国统计年鉴2026》表 2-6。
_URBAN_BASIS_POINTS = {"河北": 6454, "上海": 8994, "江苏": 7620, "山东": 6754}


def populations_2026() -> dict[str, dict[str, int]]:
    """保留省级年末人口约束，生成城市、镇、乡村三个互斥模拟层。"""
    census = census_populations()
    result = {}
    for province, total_10k, urban, _source in _PROVINCES:
        if urban is None:
            urban = total_10k * _URBAN_BASIS_POINTS[province]
        old_city = census[province]["城市"]
        old_urban = old_city + census[province]["镇"]
        city = (urban * old_city + old_urban // 2) // old_urban
        result[province] = {"城市": city, "镇": urban - city, "乡村": total_10k * 10_000 - urban}
    return result
