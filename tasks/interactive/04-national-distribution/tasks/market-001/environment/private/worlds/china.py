"""中国内地消费市场基础设定。统计人口按人，运行时资金按人民币分，时间按周。"""
from datetime import date, timedelta

from marketing_sim.attention import Pool, Slot
from marketing_sim.macro import ChannelPolicy, MacroEnvironment
from marketing_sim.world import WorldDefinition

from .china_population import populations


# 2025 ISO 周。日期仅供配置对齐档期，需求和交付效应由品类与渠道另设。
# 国办发明电〔2024〕12号，起止日均包含；618 和双11仅标记名义日期。
CALENDAR_2025 = {
    "元旦": ("2025-01-01", "2025-01-01"),
    "春节假期": ("2025-01-28", "2025-02-04"),
    "清明假期": ("2025-04-04", "2025-04-06"),
    "劳动节假期": ("2025-05-01", "2025-05-05"),
    "端午假期": ("2025-05-31", "2025-06-02"),
    "618": ("2025-06-18", "2025-06-18"),
    "国庆中秋假期": ("2025-10-01", "2025-10-08"),
    "双11": ("2025-11-11", "2025-11-11"),
}

# 国办发明电〔2025〕7号，2025-11-04 公布。区间包含起止日。
# https://www.gov.cn/zhengce/zhengceku/202511/content_7047091.htm
# 618 和双11是商业活动的名义日期，具体销售窗口由经营场景设定。
CALENDAR_2026 = {
    "元旦": ("2026-01-01", "2026-01-03"),
    "春节假期": ("2026-02-15", "2026-02-23"),
    "清明假期": ("2026-04-04", "2026-04-06"),
    "劳动节假期": ("2026-05-01", "2026-05-05"),
    "618": ("2026-06-18", "2026-06-18"),
    "端午假期": ("2026-06-19", "2026-06-21"),
    "中秋假期": ("2026-09-25", "2026-09-27"),
    "国庆假期": ("2026-10-01", "2026-10-07"),
    "双11": ("2026-11-11", "2026-11-11"),
}
MAKEUP_WORKDAYS_2026 = (
    "2026-01-04", "2026-02-14", "2026-02-28", "2026-05-09", "2026-09-20", "2026-10-10",
)

# 合成媒体参数。每次实交的单价（分），以及每周每千名居民可供的接触上限。
_MEDIA = (
    ("内容媒体", 2, {"城市": 45, "镇": 40, "乡村": 35}),
    ("货架媒体", 3, {"城市": 30, "镇": 25, "乡村": 20}),
    ("线下媒体", 4, {"城市": 20, "镇": 25, "乡村": 30}),
)


def _media_pools(sizes):
    pools = []
    for province, layers in sizes.items():
        providers = {"内容媒体": "内容平台", "货架媒体": "货架电商", "线下媒体": f"{province}本地媒体"}
        for channel, price, per_thousand in _MEDIA:
            capacity = {layer: (people * per_thousand[layer] // 1000, 0.8)
                        for layer, people in layers.items()}
            pools.append(Pool(province, channel, providers[channel], price, 1, capacity))
    return tuple(pools)


def china_base(*, year=2026, weeks=None, brand_cash_fen=0, tracked_brand="焦点品牌") -> WorldDefinition:
    """默认运行完整 2026 ISO 年。指定 year=2025 可用原版定义重放旧存档。"""
    if type(year) is not int or year not in (2025, 2026):
        raise ValueError("year must be 2025 or 2026")
    if weeks is None:
        weeks = date(year, 12, 28).isocalendar().week
    if type(weeks) is not int or weeks < 1:
        raise ValueError("weeks must be a positive integer")
    if type(brand_cash_fen) is not int or brand_cash_fen < 0:
        raise ValueError("brand_cash_fen must be a nonnegative integer amount in fen")
    if year == 2025:
        sizes = populations()
        version = "1"
    else:
        from .china_population_2026 import populations_2026
        sizes = populations_2026()
        version = "2"
    first_monday = date.fromisocalendar(year, 1, 1)
    slots = []
    for t in range(weeks):
        iso = (first_monday + timedelta(weeks=t)).isocalendar()
        slots.append(Slot(f"{iso.year}-W{iso.week:02d}", t, t + 1, _media_pools(sizes)))
    balances = {pool.provider: 0 for pool in slots[0].pools}
    balances.update({"品牌方": brand_cash_fen, "线下零售": 0})
    policies = tuple(ChannelPolicy(channel, "基础合同-v1", effective_period=0,
                                   settlement_lag=lag, announced_at=0, public_at=0)
                     for channel, lag in (("货架电商", 1), ("线下零售", 0)))
    return WorldDefinition(
        id="china-mainland", version=version, populations=sizes, slots=tuple(slots), days_per_time_unit=7,
        balances=balances, budgets={"品牌方": brand_cash_fen}, tracked_brand=tracked_brand,
        thresholds={(tracked_brand, "通用素材"): 1}, memory_half_life_days=28,
        macro=MacroEnvironment(policies=policies),
    )


if __name__ == "__main__":
    from .china_economy import REGIONAL_RETAIL_TRILLION_CNY_2025, RETAIL_JAN_OCT_2026
    from .china_geography import ADMINISTRATIVE_DIVISIONS, LOCAL_POPULATION_REFERENCES
    from .china_population import REGIONS

    base = china_base()
    population = sum(sum(layers.values()) for layers in base.populations.values())
    print(f"中国基础市场 2026｜资料截至 2026-11-27｜行政名录 {len(ADMINISTRATIVE_DIVISIONS)} 个省级行政区")
    print(f"内地经营范围 {len(base.populations)} 个省区市｜期初居民 {population:,} 人｜"
          f"{base.slots[0].id} 至 {base.slots[-1].id}")
    print("地区    2025年末分省人口合计（人）    2025全年社零（万亿元）")
    for region, retail in REGIONAL_RETAIL_TRILLION_CNY_2025.items():
        people = sum(sum(layers.values()) for province, layers in base.populations.items()
                     if REGIONS[province] == region)
        print(f"{region}    {people:>15,}    {retail:>8.1f}")
    retail = RETAIL_JAN_OCT_2026
    print(f"内地2026年1—10月社零 {retail['total_retail_100m_cny'] / 10000:.4f} 万亿元，"
          f"其中网上商品零售额 {retail['online_goods_100m_cny'] / 10000:.4f} 万亿元。")
    print("港澳台当地统计参照（各自口径、分别列示）")
    for name, ref in LOCAL_POPULATION_REFERENCES.items():
        print(f"{name}｜{ref['period']}｜{ref['people']:,} 人｜{ref['currency']}｜{ref['definition']}")
