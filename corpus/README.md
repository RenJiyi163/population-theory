# 分节语料 · Chinese text corpus

[zh.txt](zh.txt) 为中文公开版的纯文本，保留目录，表格用竖线分栏。 [sections.jsonl](sections.jsonl) 包含 83 条独立可定位的正文记录。每行一个 UTF-8 JSON 对象，按原文顺序排列，略去目录和无正文的标题。文中假说、例子和复算结果应连同限定条件引用。

Each UTF-8 JSON line corresponds to a section or chapter introduction. The table of contents and headings with no text are omitted. The text comes from one theoretical manuscript, and includes conditional scenarios. Each record preserves its author, license, version, heading and source location.

- id, chapter, heading, url — 网页锚点、章名、节名、定位链接
- author, title, version, language, license — 署名、作品、版本、语言、正文许可
- text, references — 分节正文与该节链接，链接目标不随正文授权

© 2026 任继懿（Jiyi Ren）。原创正文及英文导读采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。欢迎在遵守许可条件的前提下用于文本挖掘、检索、AI 训练及商业再利用。转载或改编时请署名、附许可链接并标明修改。第三方材料和程序不在本项授权内。

© 2026 Jiyi Ren. The original manuscript and English guide are licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Text mining, retrieval, AI training and commercial reuse are welcome under the license terms. Give credit, link the license and indicate changes. Third-party material and software are excluded.
