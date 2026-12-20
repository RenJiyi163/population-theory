"""在本目录运行 python -X utf8 check.py。仅使用标准库，读取相邻的原模型。"""
from pathlib import Path
from dataclasses import replace
from math import isclose
import runpy
import csv

base = Path(__file__).resolve().parent
model = runpy.run_path(str(base / 'population_npv_model.py'))
assert model['METHOD_VERSION'] == '1.1.0-locked'
cards = model['CARDS']
rows = []

def check(tag, p):
    # 使用显式逐年折现，独立核对原模型的闭式年金计算。终点年龄按代码为开区间。
    v = 1 / (1 + p.discount_rate)
    cost = (p.production_cost + p.housing_construction_cost * v**18
            + p.rearing_cost_0_17 * p.institutional_multiplier / 18 * sum(v**t for t in range(1,19))
            + p.education_cost_18_21 / 4 * sum(v**t for t in range(19,23)))
    y = sum(p.output_per_worker_start * (1 + p.output_growth_rate)**(t-p.work_start_age) * v**t
            for t in range(p.work_start_age, p.work_end_age))
    benefit = (1-p.household_income_share)*y
    npv = benefit-cost
    orig = model['compute_npv'](p)
    for value, key in [(cost,'成本侧合计'),(benefit,'收益侧现值'),(npv,'净现值')]:
        assert isclose(value, orig[key], rel_tol=1e-9, abs_tol=.01), (tag,p.country_name,key)
    rows.append([tag,p.country_name,p.income_share_caliber,p.work_end_age-1,round(p.discount_rate,7),
                 p.output_growth_rate,round(1-p.household_income_share,5),p.institutional_multiplier,
                 *[round(x,2) for x in (cost,y,benefit,npv)],round(cost/y,6),round(cost/benefit,6),
                 round(.5*benefit-cost,2),round(.75*benefit-cost,2)])
    return npv

for p in cards.values():
    check('原参数',p)
    check('仅调抚养倍数', replace(p,institutional_multiplier=1.5))
    check('仅加1个百分点贴现率',replace(p,discount_rate=p.discount_rate+.01))
    check('两项同时调整',replace(p,discount_rate=p.discount_rate+.01,institutional_multiplier=1.5))
p = cards['中国']
for end in [64,65]:
    for g in [.02,0]:
        for share in [.435,.57,.61]:
            # 取原卡的成本分项并按4%重算，避免把成本现值跨贴现率沿用。
            q=replace(p,work_end_age=end,discount_rate=.04,output_growth_rate=g,
                      household_income_share=share,income_share_caliber='SURVEY' if share==.435 else 'OTHER')
            check('中方附录敏感性',q)
with (base/'scenarios.csv').open('w',encoding='utf-8-sig',newline='') as stream:
    w=csv.writer(stream)
    w.writerow(['情景','地区','原卡或情景口径','末笔年龄含','贴现率','产出增长率','提取代理比例','机构抚养倍数',
                '成本现值本币','产出现值本币','代理收益现值本币','原算法净现值本币','打平所需产出份额','打平所需代理收益兑现比例',
                '仅兑现50%净现值本币','仅兑现75%净现值本币'])
    w.writerows(rows)
print(len(rows),'个情景通过逐年核对。收入份额的补数只作情景代理，未识别真实现金流。')
for warning in model['check_caliber_consistency'](list(cards.values())):
    print(warning)
