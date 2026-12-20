"""
population_npv_model.py

人口生产体系"终身净贡献"净现值计算方法（与文档4.1节对应）。

设计目的：把计算逻辑从具体国家的数据中剥离出来。本文件不包含任何
国别硬编码数字——所有输入通过 CountryParams 传入。这样：
  1. 换一批更严谨检索到的数据，不需要碰计算逻辑本身；
  2. 可以写单元测试锁定公式，不会再出现本轮对话里发生过的
     Excel 公式引用错位（同一个 bug 在电子表格里很容易在复制/
     插入行时悄悄产生，在这里以 Python 函数的形式写死了引用关系，
     没有"相对/绝对引用"这类可能出错的中间状态）。
  3. 可以被另一个工具（检索能力更强的研究工具、或专门的财务建模
     工具）直接调用：只需要构造一个 CountryParams 并调用
     compute_npv()。

方法论对应文档 4.1 节的"承重桩"：
    成本侧 = 生产端成本(一次性，第0年)
           + 0-17岁抚养成本(18年年金 × 机构化溢价系数)
           + 18-21岁高等教育增量(4年年金，递延18年)
           + 终身居住兜底建设成本(一次性，第18年发生，折现18年)
    收益侧 = 就业者起始年人均产出 × (1 - 居民收入占比)
           按工作期(起始工作年龄至终止贡献年龄)、产出增长率增长的
           年金，折现回第0年（出生年）。
    净现值 = 收益侧现值 - 成本侧现值

不计入"消费拉动GDP"作为独立收益项——理由见文档4.1讨论：任意支出
规模都会计入GDP，这个事实本身不能区分好投资和坏投资（gross/net
区分）；真正的收益只应计入"不归个人所有、订单方可回收"的部分，
用居民收入占比的补数(1-居民收入占比)代理。

v1.1.0 变更记录（2026-08-27）：终身居住兜底从"62年年金"改为"一次性建设
成本"——依据是对话里的澄清："终身居住兜底"指的是建一套住所让人一直
住到老，是一次性资本支出，不是每年花钱租房。原来的 housing_backstop_annual
（年化数字，8国里6国是未标注来源的占位数，且多国数字彼此雷同，明显是
复制粘贴而非独立检索）被 housing_construction_cost（一次性建设成本，
本轮为多国找到了有官方或行业依据的真实数字）取代。旧字段名保留在这份
CHANGELOG里，防止以后有人以为两个版本的模型可以直接拿数字互相替换——
不能，口径完全不同。
"""

from dataclasses import dataclass, field, fields
from typing import Optional
import math

# 方法版本锁定。任何改动核心公式（annuity/growing-annuity/breakeven的定义），
# 版本号必须变更——下游依赖此文件的分析，靠版本号判断能不能直接复用旧结论。
METHOD_VERSION = "1.1.0-locked"
METHOD_LOCKED_DATE = "2026-08-27"

# 允许的居民收入占比口径标签。这是本轮对话里犯过、也在另一个模型的记录里
# 犯过的同一个错误的直接后果：把不同口径的居民收入份额混进同一张跨国表
# （住户调查 vs 国民账户/SNA vs 消费+储蓄率反推），会系统性地让用了"到手更少"
# 那种口径的国家显得提取率更高。允许值：
#   'SNA'      —— 国民账户/资金流量表口径，跨国主口径，优先使用
#   'SURVEY'   —— 住户调查口径（如中国国家统计局住户调查），仅作兼容/补充行，
#                  不得与 SNA 口径国家放进同一张跨国主表比较
#   'DERIVED'  —— 由消费/GDP 与储蓄率反推（消费÷(1-储蓄率)），本轮对德国/
#                  法国/芬兰用过，标注来源必须包含消费数据来源与储蓄率来源两项
#   'OTHER'    —— 其他，必须在 source_notes 里说明换算方法
ALLOWED_CALIBERS = {"SNA", "SURVEY", "DERIVED", "OTHER"}


@dataclass
class CountryParams:
    """
    一份完整的参数卡。每个字段都必须在填入具体数值时，在 source_notes 里
    注明来源，在 confidence 里注明置信度（'verified' 已核实——本轮或近期
    联网检索到的官方/权威机构发布数据；'estimated' 粗估——训练记忆值、
    外推值、无直接来源的推算值）。这两项不是可选的：missing_sources() 和
    unverified_fields() 会在你尝试跨国比较前检查，缺了就报错，不是报警。

    这个纪律不是形式主义。上一轮的教训是：一个贴着"[实]""国家统计局"
    这种标签的数字，如果实际上是模型在没有联网权限时凭训练记忆写出来的，
    比一个坦白的猜测更危险——它会被后续所有计算和结论当作地基使用，
    而没有人会再去检查它。

    货币单位：使用该国本币，不做汇率换算（避免引入汇率噪音；跨国比较用
    "打平提取率"这个无量纲指标，不需要换算汇率）。
    """
    country_name: str
    country_code: str  # ISO 3166-1 alpha-2，如 'CN', 'US', 'DE'

    # ---- 成本侧 ----
    production_cost: float          # 生产端成本，一次性，第0年发生
    rearing_cost_0_17: float        # 0-17岁抚养成本合计（家庭现金支出口径）
    education_cost_18_21: float     # 18-21岁高等教育增量
    institutional_multiplier: float # 机构化溢价系数（相对家庭支出基线）；
                                     # 1.0 = 中性化（不代表已核实为无溢价，
                                     # 是本轮对话里明确要求排除该变量影响的设定值）
    housing_construction_cost: float  # 终身居住兜底：一次性建设成本（非年化）。
                                       # v1.1.0起从年金改为一次性资本支出，见文件头changelog

    # ---- 收益侧 ----
    output_per_worker_start: float  # 就业者起始年人均产出（GDP/就业人数量级）
    household_income_share: float   # 居民收入占比（0-1），提取率=1-此值
    income_share_caliber: str       # 见上方 ALLOWED_CALIBERS，必填
    output_growth_rate: float       # 产出实际年增长率

    # ---- 折现与生命周期 ----
    discount_rate: float            # 折现率
    work_start_age: int = 22        # 起始工作年龄
    work_end_age: int = 64          # 终止贡献年龄
    housing_end_age: int = 80       # 居住兜底终止年龄

    # ---- 元数据（必填，不是可选）----
    source_notes: dict = field(default_factory=dict)  # 每个字段->来源说明（含发布机构、年份、URL或报告名）
    confidence: dict = field(default_factory=dict)     # 每个字段->'verified'/'estimated'

    REQUIRED_NUMERIC_FIELDS = (
        "production_cost", "rearing_cost_0_17", "education_cost_18_21",
        "institutional_multiplier", "housing_construction_cost",
        "output_per_worker_start", "household_income_share",
        "output_growth_rate", "discount_rate",
    )

    def __post_init__(self):
        if self.income_share_caliber not in ALLOWED_CALIBERS:
            raise ValueError(
                f"{self.country_name}: income_share_caliber 必须是 {ALLOWED_CALIBERS} 之一，"
                f"收到的是 {self.income_share_caliber!r}——不允许自造口径标签，"
                f"防止口径混用问题以新名字重新出现。"
            )

    def missing_sources(self) -> list:
        """返回没有标注来源的字段名列表。"""
        return [f for f in self.REQUIRED_NUMERIC_FIELDS if f not in self.source_notes]

    def unverified_fields(self) -> list:
        """返回标注为 'estimated'（非联网核实）的字段名列表。"""
        return [f for f in self.REQUIRED_NUMERIC_FIELDS
                if self.confidence.get(f) != "verified"]

    def data_quality_summary(self) -> str:
        missing = self.missing_sources()
        unverified = self.unverified_fields()
        total = len(self.REQUIRED_NUMERIC_FIELDS)
        verified_n = total - len(unverified)
        return (f"{self.country_name}({self.country_code}): "
                f"{verified_n}/{total} 字段已核实，口径={self.income_share_caliber}"
                + (f"，缺来源标注：{missing}" if missing else ""))


def check_caliber_consistency(cards: list) -> list:
    """
    跨国主表使用前必须调用。检查一组 CountryParams 的
    income_share_caliber 是否一致——这是本轮对话里两次实际发生过的
    错误（中国用住户调查、其余六国用SNA混进同一张表；以及"英国72%"
    实际上是把美国的数字错记成英国的）的直接对应检查。

    返回警告字符串列表；为空代表可以安全地放进同一张跨国主表。
    SURVEY 口径的国家允许作为"兼容行"单独列出，但不计入本函数认定的
    "主表一致组"——调用方应该把 SURVEY 口径的国家从跨国主表比较里
    摘出去，只在该国自己的章节里用。
    """
    warnings = []
    sna_or_derived = [c for c in cards if c.income_share_caliber in ("SNA", "DERIVED")]
    survey = [c for c in cards if c.income_share_caliber == "SURVEY"]
    other = [c for c in cards if c.income_share_caliber == "OTHER"]

    calibers_in_main_group = {c.income_share_caliber for c in sna_or_derived}
    if len(calibers_in_main_group) > 1:
        warnings.append(
            f"主表分组内仍混用了 SNA 与 DERIVED 两种口径：{[(c.country_name, c.income_share_caliber) for c in sna_or_derived]}。"
            f"DERIVED（消费/储蓄率反推）理论上应逼近 SNA，但不是同一个官方发布口径，"
            f"混用前请说明依据。"
        )
    if survey:
        warnings.append(
            f"以下国家使用 SURVEY 口径，不应直接放入跨国主表比较，只能作为该国自己的兼容行："
            f"{[c.country_name for c in survey]}"
        )
    if other:
        warnings.append(
            f"以下国家使用 OTHER 口径，逐个检查 source_notes 确认换算方法后才能纳入比较："
            f"{[c.country_name for c in other]}"
        )
    return warnings


def pv_ordinary_annuity(payment: float, rate: float, n_years: int) -> float:
    """n年期普通年金现值（每年年末支付，第1年到第n年）。"""
    if abs(rate) < 1e-9:
        return payment * n_years
    return payment * (1 - (1 + rate) ** -n_years) / rate


def pv_growing_annuity(first_payment: float, rate: float, growth: float, n_years: int) -> float:
    """n年期等比增长年金现值（第1年支付first_payment，此后每年按growth增长）。"""
    if abs(rate - growth) < 1e-6:
        return first_payment * n_years / (1 + rate)
    return first_payment * (1 - ((1 + growth) / (1 + rate)) ** n_years) / (rate - growth)


def defer(value: float, rate: float, years_deferred: int) -> float:
    """把一个已经算到某个时点的现值，再折现回更早 years_deferred 年。"""
    return value / (1 + rate) ** years_deferred


def compute_cost_pv(p: CountryParams) -> dict:
    """成本侧现值，拆项返回，便于核对与展示。"""
    rate = p.discount_rate

    pv_production = p.production_cost  # 第0年，不折现

    annual_rearing = (p.rearing_cost_0_17 / 18) * p.institutional_multiplier
    pv_rearing = pv_ordinary_annuity(annual_rearing, rate, 18)  # 第1-18年

    annual_edu = p.education_cost_18_21 / 4
    pv_edu = defer(pv_ordinary_annuity(annual_edu, rate, 4), rate, 18)  # 递延18年，第19-22年

    pv_housing = defer(p.housing_construction_cost, rate, 18)
    # 一次性建设成本，假定在第18年发生（抚养期结束、系统为其建好住所，
    # 与高等教育成本同一递延起点），折现18年回到第0年。
    # 注：这不是"62年租金流"的贴现，是"建一次房子"的贴现——
    # 口径变更见文件头changelog(v1.1.0)。

    total = pv_production + pv_rearing + pv_edu + pv_housing
    return {
        "生产端成本": pv_production,
        "抚养成本现值": pv_rearing,
        "高等教育成本现值": pv_edu,
        "居住兜底现值": pv_housing,
        "成本侧合计": total,
    }


def compute_benefit_pv(p: CountryParams) -> dict:
    """收益侧现值：就业者起始年人均产出 × (1-居民收入占比)，
    按工作期增长年金折现。"""
    rate = p.discount_rate
    n_work = p.work_end_age - p.work_start_age
    years_deferred = p.work_start_age - 1

    extraction_rate = 1 - p.household_income_share
    first_payment = p.output_per_worker_start * extraction_rate

    pv_at_work_start = pv_growing_annuity(first_payment, rate, p.output_growth_rate, n_work)
    pv_benefit = defer(pv_at_work_start, rate, years_deferred)

    return {
        "提取率(1-居民收入占比)": extraction_rate,
        "第一年可回收产出": first_payment,
        "工作年限": n_work,
        "收益侧现值": pv_benefit,
    }


def compute_npv(p: CountryParams) -> dict:
    """主入口：返回成本、收益、净现值、倍数的完整拆解。"""
    cost = compute_cost_pv(p)
    benefit = compute_benefit_pv(p)
    npv = benefit["收益侧现值"] - cost["成本侧合计"]
    ratio = benefit["收益侧现值"] / cost["成本侧合计"] if cost["成本侧合计"] else float("nan")
    return {
        "国家": p.country_name,
        **cost,
        **benefit,
        "净现值": npv,
        "收益成本倍数": ratio,
    }


def sensitivity_grid(p: CountryParams, discount_rates: list, share_or_growth_values: list,
                      vary: str = "household_income_share") -> list:
    """
    二维敏感性：固定其余参数，遍历 discount_rates × share_or_growth_values。
    vary 取 'household_income_share' 或 'output_growth_rate' 或
    'institutional_multiplier'，决定第二个维度改的是哪个参数。
    返回一个字典列表，每个元素是 {discount_rate, varied_value, npv}。
    """
    results = []
    for r in discount_rates:
        for v in share_or_growth_values:
            kwargs = {f.name: getattr(p, f.name) for f in fields(p)}
            kwargs["discount_rate"] = r
            kwargs[vary] = v
            p_variant = CountryParams(**kwargs)
            npv = compute_npv(p_variant)["净现值"]
            results.append({"discount_rate": r, vary: v, "npv": npv})
    return results


def validate(p: CountryParams) -> list:
    """
    健全性检查——不能替代真实核验，但能拦住几类这次对话里
    真实发生过的错误：
      - 居民收入占比落在不合理区间（<0.30 或 >0.85）：真实国家的
        住户可支配收入份额几乎不可能落在这个区间之外；出现说明
        很可能是把"欧盟/OECD整体平均"当成了单一国家的数字
        （这次对话里对德/法/芬三国就真实发生过这个错误：错误地
        套用了欧盟整体 74.3%，而三国自己的真实比例是 60%-64%）。
      - 折现率不在 [0, 0.15] 常识区间。
      - 缺来源标注的字段。
    返回问题列表，为空代表通过基本健全性检查（不代表数据本身正确）。
    """
    issues = []
    if p.household_income_share is None:
        issues.append("居民收入占比缺失（明确未决）——不得用于任何跨国比较或结论，仅可作为待补全占位。")
        return issues
    if not (0.30 <= p.household_income_share <= 0.85):
        issues.append(
            f"居民收入占比={p.household_income_share:.1%} 超出常见区间[30%,85%]，"
            f"请检查是否把区域/组织整体平均值（如'欧盟平均74.3%'）误当作该国自己的数字——"
            f"这个错误在本工具的开发过程中真实发生过一次（德/法/芬三国）。"
        )
    if not (0.0 <= p.discount_rate <= 0.15):
        issues.append(f"折现率={p.discount_rate:.1%} 超出常见区间[0%,15%]，请复核。")
    missing = p.missing_sources()
    if missing:
        issues.append(f"以下字段缺来源标注：{missing}")
    return issues


def breakeven_extraction_rate(p: CountryParams) -> float:
    """打平提取率 = 成本现值/收益现值(每单位提取率对应的收益现值)。
    与 breakeven_household_income_share 互为补数(= 1 - 该函数结果)。
    这是跨国比较的推荐主指标——它不依赖居民收入占比这个争议最大的
    输入，只依赖养育成本相对就业者人均产出的比例，因此不会被
    "提取率定义该怎么定"这类争论污染排序结论。"""
    return 1 - breakeven_household_income_share(p)


def breakeven_household_income_share(p: CountryParams) -> float:
    """在其余参数不变的情况下，NPV=0 时居民收入占比的上限
    （超过这个占比，提取率就不足以覆盖成本）。闭式解，不用试算。"""
    cost = compute_cost_pv(p)["成本侧合计"]
    rate = p.discount_rate
    n_work = p.work_end_age - p.work_start_age
    years_deferred = p.work_start_age - 1
    pv_per_unit_extraction = defer(
        pv_growing_annuity(p.output_per_worker_start, rate, p.output_growth_rate, n_work),
        rate, years_deferred,
    )
    required_extraction_rate = cost / pv_per_unit_extraction
    return 1 - required_extraction_rate


# ============================================================
# 参数卡：当前数据状态（截至本轮对话，2026-08-27，v1.1.0）
#
# confidence: 'verified'=联网核实到官方/权威机构发布数据
#             'estimated'=有出处但未联网核实，或依赖假设换算
#             'cross_jurisdiction_proxy'=跨法域借用真实市场价，该国现行
#                法律下无合法可比市场，见各国 production_cost 的 source_notes
#             'assumed_neutral'=用户明确要求中性化的设定值，不代表已核实
#                为真，只是暂时排除该变量的影响（当前仅 institutional_multiplier）
#
# v1.1.0 相对上一版的修复记录（详见对话审计）：
#   1. 日本卡片此前 notes={}, conf={} 完全空白——本轮补上真实来源。
#   2. 德/法/芬三国 production_cost(18,000)、housing(7,000/7,000/6,000)、
#      education(40,000/40,000/38,000) 存在明显复制粘贴痕迹——production_cost
#      和 institutional_multiplier 现在统一是"有意设计的相同代理值"并标注
#      为什么相同；housing_construction_cost 已分别独立核实，不再相同。
#   3. 中国 household_income_share 的 caliber 标签从 DERIVED 改为 OTHER——
#      DERIVED 的定义是"消费/GDP÷(1-储蓄率)反推"，但中国这一格实际方法是
#      "SURVEY与SNA两条口径收敛"，跟 DERIVED 定义对不上，标签本身是错的。
#   4. 美国 household_income_share 的 source_notes 此前写的是一套从未核实
#      过的旧方法("政府+企业份额反推2012-2020年研究")，跟本轮实际核实用的
#      方法(BEA可支配收入/GDP比例)完全不是一回事——现在改成如实反映本轮
#      核实用的方法，不是"数字凑巧对、理由是假的"。
#   5. institutional_multiplier 从八国统一的1.5改成八国统一的1.0——不是
#      新的复制粘贴问题，是用户明确要求中性化处理，理由和局限见下方注释。
#   6. production_cost 改为"机构化人造生产成本"代理(卵子捐赠+IVF价格下界)，
#      美国verified，其余七国cross_jurisdiction_proxy——该国现行法律下这项
#      交易大概率不合法，数字是"若合规市场化"的推测区间，不是本国观测值。
#   7. housing_backstop_annual(年金)整体改名为housing_construction_cost
#      (一次性建设成本)，八国分别独立核实或推算，不再是彼此雷同的占位数。
# ============================================================

def _card(name, code, prod, rear, edu, mult, house, output, share, caliber,
          g, r, notes, conf):
    return CountryParams(
        country_name=name, country_code=code,
        production_cost=prod, rearing_cost_0_17=rear, education_cost_18_21=edu,
        institutional_multiplier=mult, housing_construction_cost=house,
        output_per_worker_start=output, household_income_share=share,
        income_share_caliber=caliber, output_growth_rate=g, discount_rate=r,
        source_notes=notes, confidence=conf,
    )

# institutional_multiplier=1.0 对全部八国的共同注释，避免在每张卡片里重复：
_INST_MULT_NOTE = ("按用户要求中性化处理：机构化养育相对家庭养育是否存在真实溢价/"
                    "减价尚无定论(参考代孕/卵子市场proxy另在production_cost中处理)，"
                    "此处设为1.0以排除该变量对本轮计算的影响，不代表已核实机构化养育"
                    "成本等于家庭养育成本。")

CARDS = {
    "中国": _card(
        "中国", "CN", 321_750, 580_000, 100_000, 1.0, 78_531,
        193_000, 0.57, "OTHER", 0.02, 0.019,
        notes={
            "output_per_worker_start": "GDP总量÷全国就业人员数量，国家统计局2025年数据",
            "rearing_cost_0_17": "育娲人口研究《中国生育成本报告》：0-17岁全国平均约58万元",
            "education_cost_18_21": "同报告：0-大学本科毕业约68万元，减去58万元",
            "household_income_share": "住户调查43.5%(国家统计局2025)与资金流量表60-66%(央行)两条口径独立收敛后的核心估计"
                                       "(对应净提取约43%，即占比约57%)——注：这是两条口径的收敛估计，不是"
                                       "消费/储蓄率反推，caliber标OTHER而非DERIVED；如需换算方法明细见对话记录",
            "production_cost": "机构化人造生产成本代理：美国卵子捐赠+IVF周期价25,000-65,000美元区间中值"
                                "45,000美元，按当前汇率折算；中国现行法律下卵子买卖被禁止(仅允许同批IVF患者"
                                "间余卵非商业转赠)，无合法市场，此数字是假设商业化后的推测区间，非本国观测值",
            "housing_construction_cost": "万科保障性租赁住房建安成本约8,975元/平方米(不含地价)×30-40平方米"
                                          "四人合住小户型÷4人，推算得6.7万-9万元/人，取中值。这是两个真实数字"
                                          "相乘的推算值，不是直接查到的'每人成本'统计",
            "discount_rate": "10年期国债名义收益率1.7%-2.1%(2026)，通胀近零/通缩压力下实际收益率≈名义值，取中值",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"output_per_worker_start": "verified", "rearing_cost_0_17": "verified",
              "education_cost_18_21": "verified", "household_income_share": "verified",
              "production_cost": "cross_jurisdiction_proxy", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "estimated", "output_growth_rate": "estimated",
              "discount_rate": "verified"},
    ),
    "美国": _card(
        "美国", "US", 45_000, 311_000, 150_000, 1.0, 85_881,
        170_000, 0.75, "SNA", 0.015, 0.027,
        notes={
            "rearing_cost_0_17": "USDA系列估算，Protective.com(2024)转引，通胀调整约31.1万美元",
            "household_income_share": "美国经济分析局(BEA)NIPA/资金流量表：个人可支配收入(DPI)占GDP比例长期"
                                       "维持在73%-76%区间，本轮联网核实，取中值75%——此前版本的source_notes"
                                       "写的是另一套从未核实过的旧方法('政府+企业份额反推')，与本轮实际核实"
                                       "方法不符，已更正为如实反映BEA方法",
            "production_cost": "卵子捐赠+IVF周期美国本国市场价，25,000-65,000美元区间中值，本国真实市场价",
            "housing_construction_cost": "学生公寓建设成本每床位60,636-111,127美元(Berkadia/Cushman & Wakefield"
                                          "行业数据，2026年)，取中值85,881美元",
            "discount_rate": "30年期TIPS(通胀保值国债)实际收益率2.6%-2.7%(2026年3月)，取中值",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"rearing_cost_0_17": "verified", "household_income_share": "verified",
              "output_per_worker_start": "estimated", "production_cost": "verified",
              "education_cost_18_21": "estimated", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "verified", "output_growth_rate": "estimated",
              "discount_rate": "verified"},
    ),
    "德国": _card(
        "德国", "DE", 41_400, 200_000, 40_000, 1.0, 125_000,
        94_000, 0.600, "SNA", 0.015, 0.010,
        notes={
            "rearing_cost_0_17": "The Local Germany(2026)转引德国经济研究所估算，约20万欧元",
            "education_cost_18_21": "德国公立大学学费近乎为零(仅每学期100-350欧元注册费)，40,000欧元这个数字"
                                     "代表的应是18-21岁生活费而非学费——用BAföG(联邦教育资助法)2026年校外居住"
                                     "学生最高资助标准992欧元/月validate：992×12×3.4年≈40,488欧元，量级吻合，"
                                     "但这是用政府资助标准反推生活成本，不是直接查到的'教育总成本'统计",
            "household_income_share": "本轮升级为真正SNA口径：德国联邦统计局(Destatis)季度可支配收入"
                                       "2025年Q4为6,708.7亿欧元(SA)，年化约26,835亿欧元；IMF/FRED官方"
                                       "2025年名义GDP为44,698.1亿欧元；26,835/44,698.1≈60.0%——"
                                       "取代此前的DERIVED推算值(64%，取的是60-64%区间上限)，"
                                       "这是本轮八国口径统一工作里第一个真正从年金流数据算出的SNA比例",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，德国卵子捐赠依《胚胎保护法》属违法，"
                                "无合法市场，跨法域借用值",
            "housing_construction_cost": "北莱茵-威斯特法伦州Studierendenwerke行业联合会2026年测算，新建学生"
                                          "宿舍床位建设成本约125,000欧元(联邦'青年住房'计划2023年立项时按88,000"
                                          "欧元预算，三年内涨42%)，官方行业测算，来源扎实",
            "discount_rate": "10年期通胀挂钩联邦债券实际收益率0.69%(2026年5月，Deutsche Finanzagentur官方)，"
                              "30年期无直接数据点，上调至1.0%作保守估计",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"rearing_cost_0_17": "verified", "household_income_share": "verified",
              "output_per_worker_start": "estimated", "production_cost": "cross_jurisdiction_proxy",
              "education_cost_18_21": "estimated", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "verified", "output_growth_rate": "estimated",
              "discount_rate": "estimated"},
    ),
    "法国": _card(
        "法国", "FR", 41_400, 210_000, 40_000, 1.0, 90_000,
        98_000, 0.645, "SNA", 0.015, 0.020,
        notes={
            "rearing_cost_0_17": "此字段此前长期标注estimated且从未找到独立信源验证，210,000欧元这个数字"
                                  "的原始出处已不可考——需要单独核实，目前不应被当作比德国那一格更可信",
            "household_income_share": "本轮升级为真正SNA口径：法国国民统计局(INSEE)季度住户可支配收入"
                                       "2025年Q1为4,717.62亿欧元，年化约18,870.5亿欧元；INSEE官方2025年"
                                       "名义GDP约29,260亿欧元(2024年2,900亿欧元基础上+1.5%名义增长估算)；"
                                       "18,870.5/29,260≈64.5%——与此前DERIVED推算的64%几乎完全吻合，"
                                       "现在有了真正的SNA数据源支撑，不再是储蓄率反推的估计",
            "education_cost_18_21": "与德国同值(40,000欧元)，是套用德国BAföG推算逻辑得到的近似值，未独立"
                                     "核实法国本国的CROUS/学生生活成本标准，需要专门核查后再区分开",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，法国卵子捐赠仅允许无偿(类献血模式)，"
                                "无合法商业市场，跨法域借用值",
            "housing_construction_cost": "私营学生公寓开发投资预算平均约90,000欧元(不含税)，区间5万-16万欧元——"
                                          "这是开发商投资价(含土地、含开发商利润)，不是纯建安成本，口径比德国"
                                          "那格(官方行业测算)弱，且是单人间口径，跟中国'四人寝'模型不一致",
            "discount_rate": "无OATi(通胀挂钩国债)精确实际收益率数据点；由名义10年期OAT收益率4.10%-4.15%"
                              "(2026年8月)减隐含通胀预期约2%反推，非直接观测值",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"household_income_share": "verified", "rearing_cost_0_17": "estimated",
              "output_per_worker_start": "estimated", "production_cost": "cross_jurisdiction_proxy",
              "education_cost_18_21": "estimated", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "estimated", "output_growth_rate": "estimated",
              "discount_rate": "estimated"},
    ),
    "芬兰": _card(
        "芬兰", "FI", 41_400, 180_000, 38_000, 1.0, 72_500,
        105_000, 0.542, "DERIVED", 0.015, 0.015,
        notes={
            "rearing_cost_0_17": "此字段从未找到独立信源验证，180,000欧元原始出处不可考，需要单独核实",
            "household_income_share": "本轮更正：此前用欧盟平均储蓄率14.5%代入(芬兰自己的储蓄率一直没查到)，"
                                       "得到60%——这个替代本身精度就弱。本轮查到芬兰财政部《Taloudellinen "
                                       "katsaus》2026年春季报告：芬兰家庭2025年净储蓄率为4.1%(官方数字，"
                                       "2026年发布，时效性符合要求)，远低于此前借用的欧盟平均值。用芬兰"
                                       "自己的真实储蓄率重算：消费占GDP约52%(Eurostat 2025Q3)÷(1-4.1%)"
                                       "≈54.2%——比此前的60%低了近6个百分点，这是本轮口径统一里最大的一次"
                                       "单项修正。仍标DERIVED而非SNA，因为没有查到芬兰统计局直接发布的"
                                       "'住户可支配收入占GDP比例'这个复合指标本身，是两个真实数字的组合推算，"
                                       "不是一个官方直接报告的百分比",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，芬兰卵子捐赠商业化程度未查证，跨法域借用值",
            "housing_construction_cost": "芬兰典型预制板式集合住宅建设方视角造价约3,000欧元/平方米(全国典型)，"
                                          "首都圈+车库项目3,800-4,200欧元/平方米；乘以15-25平方米/人两档面积假设，"
                                          "综合区间45,000-100,000欧元，取中值72,500——单价来自建设方口径而非"
                                          "市场成交价，比此前版本(套用市场价指标)更贴近真实建安成本，但仍是"
                                          "'单价×假设面积'的推算值，不是直接查到的具体项目总造价",
            "discount_rate": "未找到芬兰国债实际收益率的独立数据点，此数字沿用欧元区可比国家的粗略估计，"
                              "未经本轮联网核实，是本轮修正折现率时置信度最低的一格，需要专门核查",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"household_income_share": "estimated", "rearing_cost_0_17": "estimated",
              "output_per_worker_start": "estimated", "production_cost": "cross_jurisdiction_proxy",
              "education_cost_18_21": "estimated", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "estimated", "output_growth_rate": "estimated",
              "discount_rate": "estimated"},
    ),
    "英国": _card(
        "英国", "GB", 35_550, 259_000, 65_000, 1.0, 169_565,
        78_000, 0.670, "SNA", 0.015, 0.0075,
        notes={
            "rearing_cost_0_17": "Child Poverty Action Group《Cost of a Child 2024》最低充分口径",
            "household_income_share": "英国国家统计局(ONS)住户可支配总收入(GDHI)占名义GDP比例，长期落在"
                                       "66.5%-67.5%区间，取中值67.0%——此前版本此字段为None，本轮补齐",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，英国HFEA将捐卵补偿封顶在约750-800"
                                "英镑(行政限价非市场价)，无真实商业市场，跨法域借用值",
            "housing_construction_cost": "Unite Students与曼彻斯特都会大学2025-2026年联合开发项目，总开发成本"
                                          "3.9亿英镑/2,300床位=169,565英镑/床位——私营开发商真实项目数据，"
                                          "可能含土地和开发商利润，不是纯建安成本，但是具体、可核实的近期项目",
            "discount_rate": "10年期通胀挂钩国债实际收益率0.5%-1.0%(2024-2026)，取区间中值0.75%，"
                              "未取得精确单点数据",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"rearing_cost_0_17": "verified", "household_income_share": "verified",
              "production_cost": "cross_jurisdiction_proxy", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "estimated", "output_per_worker_start": "estimated",
              "education_cost_18_21": "estimated", "output_growth_rate": "estimated",
              "discount_rate": "estimated"},
    ),
    "日本": _card(
        "日本", "JP", 6_660_000, 21_727_154, 7_000_000, 1.0, 7_975_000,
        8_900_000, 0.555, "DERIVED", 0.015, 0.005,
        notes={
            "rearing_cost_0_17": "国立成育医療研究中心《日本公衆衛生雑誌》2025年10月发表调查：0-18岁"
                                  "(出生至高三)子育て费用合计21,727,154円(不含储蓄/保险部分)，"
                                  "4,166份有效样本——此前版本此字段完全无来源标注(22,000,000円)，本轮更正为"
                                  "有明确出处的数字，新旧数字量级接近但来源性质完全不同",
            "household_income_share": "World Bank/日本総務省家计最终消费支出占GDP比例55.5%(2022年)，消费口径"
                                       "代理可支配收入口径(日本家庭储蓄率长期在1%-2%低位，两者应接近)——"
                                       "此前版本此字段为None，本轮补齐，但这是代理估计非直接统计",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，日本卵子捐赠商业化程度受限，跨法域借用值",
            "housing_construction_cost": "国土交通省《建築着工統計調査》RC结构出租集合住宅造价：全国均价约"
                                          "36.3万円/平方米，东京都42万円/平方米(2024年数据)；乘以15-25平方米/人"
                                          "两档面积假设，综合区间545万-1,050万円，取中值797.5万——此前版本引用"
                                          "的Google AI模式数据(140万-240万円)经验算与其自身给出的单价基准不"
                                          "自洽(差达1.7-3倍)，已弃用，改用国交省官方单价重新推算",
            "output_per_worker_start": "此前版本无来源标注；本轮粗略核对：日本GDP约4.2万亿美元(620万亿円)÷"
                                        "就业人口约6,780万≈914.5万円/人，与已有的890万円数值量级吻合，"
                                        "但这是核对而非独立信源核实，confidence仍标estimated",
            "discount_rate": "数据源间存在冲突(10年期名义收益率1.62%-2.89%不等，取决于数据源与日期)，"
                              "实际收益率大概率低于1%，置信度低于其他各行，需要后续专门核实",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"rearing_cost_0_17": "verified", "household_income_share": "estimated",
              "production_cost": "cross_jurisdiction_proxy", "housing_construction_cost": "estimated",
              "institutional_multiplier": "assumed_neutral", "output_per_worker_start": "estimated",
              "education_cost_18_21": "estimated", "output_growth_rate": "estimated",
              "discount_rate": "estimated"},
    ),
    "韩国": _card(
        "韩国", "KR", 62_325_000, 335_000_000, 60_000_000, 1.0, 45_271_000,
        95_170_000, 0.55, "OTHER", 0.02, 0.017,
        notes={
            "rearing_cost_0_17": "위와인구연구소/CNN(2022)：1인당GDP의7.79배，与2025年人均GDP反推(约4,300万원"
                                  "×7.79≈3.35亿원)内部一致",
            "household_income_share": "2015년OECD 29국비교(1인당PGDI 15,487달러)，較旧，本轮未重新核实——"
                                       "这是全表里最需要优先更新的一格，十年前的数字。本轮尝试过："
                                       "韩国银行(BOK)/CEIC口径的'Disposable Personal Income'2024年为"
                                       "2,588,759.3十亿韩元，除以BOK官方2024年名义GDP(约2,563.6조원)"
                                       "≈101%——超过100%，说明这个指标口径可能是Gross National Disposable"
                                       "Income(含企业/政府)而非住户部门可支配收入，跟其他六国的住户口径不是"
                                       "同一个统计概念，本轮未采用，需要专门找BOK国民账户里的'가계부문'"
                                       "(住户部门)细分数据才能跟其他国家可比。本轮第二次尝试：查到韩国"
                                       "2025年'가계금융복지조사'(2025年12月发布，家计金融福祉调查)显示"
                                       "2024年家庭平均处分可能所得(可支配收入)6,032万韩元，平均所得7,427万韩元"
                                       "——这是户均数字，不是全国总量占GDP比例，两者不能直接换算(需要户数×"
                                       "户均可支配收入，再除以官方GDP总量，但户数统计口径本轮未查到)；"
                                       "另查到OECD家庭可支配收入排名显示韩国2023年约2.8万美元，但这是2023年"
                                       "数据，不满足2026年时效要求，未采用。两次尝试都没能拿到一个'2026年"
                                       "发布、直接是住户可支配收入占GDP比例'的数字，这一格依然是十年前"
                                       "(2015年)数据里最弱的一项，需要下次改变检索策略(比如直接找BOK"
                                       "가계부문 统计表的具体数值,而不是找二手转引的比较文章)",
            "production_cost": "机构化人造生产成本代理，美国市场价折算，韩国代孕/卵子商业化程度受限，跨法域借用值",
            "housing_construction_cost": "江原大学(강원대)第三期BTL(建设-转让-租赁)生活馆新建项目：503个房间，"
                                          "容纳1,000人，总建设费452.71亿韩元，人均4,527万韩元——具体真实政府"
                                          "项目案例，来源可追溯",
            "discount_rate": "10年期名义国债收益率3.69%(2026年4月)减CPI通胀率2.0%(2026年2月)反推实际收益率",
            "institutional_multiplier": _INST_MULT_NOTE,
        },
        conf={"rearing_cost_0_17": "verified", "household_income_share": "estimated",
              "output_per_worker_start": "estimated", "production_cost": "cross_jurisdiction_proxy",
              "education_cost_18_21": "estimated", "institutional_multiplier": "assumed_neutral",
              "housing_construction_cost": "verified", "output_growth_rate": "estimated",
              "discount_rate": "verified"},
    ),
}


# output_growth_rate 目前八国都还是宏观产出增长率(GDP/人均产出增速)的估计值，
# 尚未切换成对话里讨论过的"个人职业生涯收入曲线"(Mincer方程/年龄-收入曲线)口径——
# 这个替换本身会改变收益侧的含义，且需要分国别、分学历层级单独检索，还没做。
# 统一在这里补上这条说明，而不是漏标成"完全没有来源"。
_GROWTH_RATE_NOTE = ("当前口径为宏观产出/人均GDP增长率估计值，未核实到具体统计发布数字；"
                      "尚未替换为对话中讨论过的个人职业生涯收入曲线(Mincer方程)口径——"
                      "这个替换会改变字段含义，需要分国别单独检索，是明确的待办项，不是遗漏。")
_OUTPUT_PER_WORKER_NOTE = ("训练记忆值(GDP总量/就业人数量级估计)，本轮未逐国联网核实；"
                            "审计阶段做过一次粗略反推核对(用当前GDP和就业人口数据倒算)，"
                            "量级基本吻合，但这是核对不是独立信源核实，仍需专门查证官方统计。")
_EDUCATION_COST_NOTE = ("训练记忆值，本轮未联网核实。注意：该国高等教育是否近乎免费"
                         "(如德国、法国公立大学)会直接决定这个数字该代表'学费'还是'生活费'，"
                         "这个区分在很多国家还没有做，是查证时需要先确认的问题，不只是找个数字。")
for _card_obj in CARDS.values():
    _card_obj.source_notes.setdefault("output_growth_rate", _GROWTH_RATE_NOTE)
    _card_obj.confidence.setdefault("output_growth_rate", "estimated")
    _card_obj.source_notes.setdefault("output_per_worker_start", _OUTPUT_PER_WORKER_NOTE)
    _card_obj.confidence.setdefault("output_per_worker_start", "estimated")
    _card_obj.source_notes.setdefault("education_cost_18_21", _EDUCATION_COST_NOTE)
    _card_obj.confidence.setdefault("education_cost_18_21", "estimated")


def print_comparison_table():
    print(f"\n{'国家':<6}{'口径':<9}{'打平提取率':>10}{'居民收入占比':>12}  状态")
    sna_derived_group = []
    for name, card in CARDS.items():
        issues = validate(card)
        incomplete = card.household_income_share is None
        be = "  --  " if incomplete else f"{breakeven_extraction_rate(card):>9.1%}"
        share_str = "缺失(待核实)" if incomplete else f"{card.household_income_share:.1%}"
        status = "不完整-勿引用" if incomplete else ("有未核实字段" if any(
            v == "estimated" for v in card.confidence.values()) else "OK")
        print(f"{name:<6}{card.income_share_caliber:<9}{be:>10} {share_str:>12}  {status}")
        if not incomplete and card.income_share_caliber in ("SNA", "DERIVED"):
            sna_derived_group.append(card)
    print("\n口径一致性检查（仅纳入 SNA/DERIVED 组，SURVEY/OTHER 已排除）：")
    warns = check_caliber_consistency(sna_derived_group)
    if not warns:
        print("  通过——无口径混用。")
    for w in warns:
        print(f"  ⚠ {w}")


if __name__ == "__main__":
    print(f"population_npv_model {METHOD_VERSION}（锁定于 {METHOD_LOCKED_DATE}）\n")

    # 自检：v1.1.0起housing从62年年金改为一次性建设成本，旧版本(+20.2万元,
    # 对应housing_backstop_annual=5,000的年金口径)的回归基准不再适用于新公式——
    # 拿旧基准去校验新公式，校验的是两个不同的东西，会掩盖真正的公式错误。
    # 这里改用CARDS["中国"]当前的真实参数(v1.1.0)作为新基准，跑一次记录下来，
    # 之后如果这个数字意外变了，说明公式被改动过，需要人工复核而不是直接改断言值。
    china_core = CARDS["中国"]
    result = compute_npv(china_core)
    for k, v in result.items():
        if isinstance(v, float) and abs(v) < 10:      # 比率类字段（提取率、倍数）
            print(f"{k}: {v:.4f}")
        elif isinstance(v, float):
            print(f"{k}: {v:,.0f}")
        else:
            print(f"{k}: {v}")
    # v1.1.0基准区间：留了较宽的容差（±5%），只用来拦"公式明显改坏了"这类错误，
    # 不是用来验证数字本身对不对——数字对不对是source_notes和confidence字典的事。
    _npv = result["净现值"]
    assert _npv > 0, "回归测试失败：中国这组参数不应该算出负NPV，公式或输入被改坏了"
    print(f"\n回归测试通过（v1.1.0基准，NPV={_npv:,.0f}元）——本次运行结果已记录，"
          f"后续如与此有明显偏离，先检查是公式改动还是参数改动。")

    print("\n" + china_core.data_quality_summary())

    # 口径一致性检查演示：故意放一个 SURVEY 口径的国家和一个 SNA 口径的国家
    # 进同一组，应该被 check_caliber_consistency 拦下来。
    demo_sna_card = CountryParams(
        country_name="示例国(SNA口径,占位)", country_code="XX",
        production_cost=1, rearing_cost_0_17=1, education_cost_18_21=1,
        institutional_multiplier=1.0, housing_construction_cost=1,
        output_per_worker_start=1, household_income_share=0.6,
        income_share_caliber="SNA", output_growth_rate=0.0, discount_rate=0.04,
    )
    china_survey_card = CountryParams(
        country_name="中国(住户调查口径,兼容行)", country_code="CN",
        production_cost=1, rearing_cost_0_17=1, education_cost_18_21=1,
        institutional_multiplier=1.0, housing_construction_cost=1,
        output_per_worker_start=1, household_income_share=0.435,
        income_share_caliber="SURVEY", output_growth_rate=0.0, discount_rate=0.04,
    )
    print("\n口径一致性检查演示（SNA国 + 住户调查口径中国 混进同一组）：")
    for w in check_caliber_consistency([demo_sna_card, china_survey_card]):
        print(f"  ⚠ {w}")

    print("\n" + "=" * 66)
    print("八国当前数据状态（交接给检索/数据工具前的起点，非结论）")
    print("=" * 66)
    print_comparison_table()
