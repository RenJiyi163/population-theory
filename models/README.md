# 附录甲复算 · Reproducing Appendix A

从仓库根目录运行以下命令。只需 Python 3.10 或更高版本的标准库，运行时请保留断言。

~~~sh
python -X utf8 models/check.py
~~~

程序按年逐笔折现，与原模型的闭式年金公式比较成本、代理收益和净现值，然后重写 [scenarios.csv](scenarios.csv)。前 32 行为八个经济体各四组情景，末 12 行改变中国算例的最后计入年龄、增长率与份额。所有金额用当地货币，比例以小数保存。工作结束年龄在程序中不含当年，CSV 的末笔年龄包含当年。

[2026 年 8 月 27 日模型](population_npv_model.py)保留原参数卡和历史注释。注释中的旧节号仅指早期手稿。解释请以[附录甲](../manuscript.md#appa)为准。口径混用警告是预期输出。输入参数的来源分类有差异，不能直接按净现值对国家排序。

Run the command from the repository root with Python 3.10+ and assertions enabled. It compares annual sums with the original annuity formula in 44 scenarios. Amounts are in local currency. The last age shown in the CSV is inclusive. The non-household share is a proxy. These calculations establish arithmetic consistency only and cannot identify fiscal receipts, additional births or social welfare.
