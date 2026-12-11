# 🧵 电缆拆搭接清单 Skill

把 DWG 或 DXF 端子排图交给 Codex，它会沿落线找端子，按回路号逐芯核对电缆两端，再按你的 Excel 模板生成拆搭接清单。想先核对一张图，可以单独生成电缆清册。缺少对侧图纸或端子对应不明确时，已确认的照常填写，其余留空并注明原因。

---

## 🛠️ 软件准备

- 🧩 支持加载本地 skill 的 Codex。解压后将完整的 `secondary-drawing-recognition` 文件夹放入使用环境的 skill 目录。
- 🐍 Python 3.10 或更新版本。进入该文件夹，运行 `python -m pip install -r requirements.txt`。
- 🔄 处理 DWG 时安装 ODA File Converter。支持 Windows 和 macOS。命令行调用可将安装位置加入 PATH，或将可执行文件路径设为 `ODA_FILE_CONVERTER`。也可在 ODA 界面中先导出 DXF。 [ODA 官方下载](https://www.opendesign.com/guestfiles/oda_file_converter)
- 📊 用 Excel 或 WPS 查看结果。

---

## 🚀 用法

**🔍 单图核对。** 提供端子排图，指定设备和侧别，要求生成标准五表单图电缆清册。打开后用「主干落线」核对电缆和落线数，用「逐芯台账」查看实际端子与回路号。

> 💬 请读取这张保护柜端子排图，生成单图电缆清册。端子号或回路号有歧义的，请留空并写在问题记录中。

**🧩 正式拆搭接清单。** 提供本侧、已有对侧图纸及电缆范围。可上传正式 Excel 模板，或使用附带的空白模板。缺少对侧图时填写本侧，返回说明列出缺图。对侧图已提供但逐芯配对不唯一时，记录候选端子待核。

> 💬 请按附带的正式模板，生成本柜所选电缆的拆搭接清单。把配对不唯一、缺图和规格差异写到工作簿的「问题记录」。

**📚 批测目录。** 提供原图目录和对应的 DXF 目录，要求逐图试跑。结果列出所用版式、识别数量和待核项。需要逐图查看时可同时生成五表清册。

---

## 📦 附带模板

- 📋 [正式拆搭接清单模板](assets/正式拆搭接清单模板.xlsx)
- 📄 [单图电缆清册标准模板](assets/单图电缆清册标准模板.xlsx)

---

## 🗂️ 目前支持的屏柜

| 屏柜或设备 | 已覆盖的端子排图及使用条件 |
| --- | --- |
| 主变保护柜、主变测控柜 | 已处理保护柜 A、B、C 屏和测控柜左右侧图。常规横排版式需按本图格线确认端子格。 |
| 母联保护柜、母线保护柜、备自投柜 | 已处理 110 kV 母联保护柜、35 / 110 / 220 kV 母线保护柜及 35 kV 备自投柜。新图需核对端子排分段和回路号所在栏。 |
| GIS 汇控柜 | 支持主变 110 kV、220 kV 侧的横排和竖排版式，可读取落线旁的回路号。线路 GIS 的竖写标注需按图复核。 |
| 35 kV 开关柜 | 支持主变侧接线表式端子排图。线路开关柜的特殊表头和短落线已有单图复核，使用时需确认落点。 |
| 主变故障录波器 | 支持 WGL9000 左右侧端子排图，可处理格内分写的端子序号和跨框续号。 |
| 主变电度表柜、电度表重动继电器屏 | 支持横排 B 端子排版式，可从独立标注或图块属性读取电缆信息。 |
| 主变有载调压控制箱及在线滤油器 | 已完成单图清册。其他版式需按图核对主干归属和逐芯落点。 |

同类屏柜也可能采用不同画法。核对新版式时，可先生成单图清册，检查「逐芯台账」和「问题记录」，再用于正式拆搭接清单。

---

## 🌳 ZIP 目录结构

解压后，将整个文件夹作为 Skill 加载。

```text
secondary-drawing-recognition/
├── README.md
├── SKILL.md
├── requirements.txt
├── .gitignore
├── assets/   # 两份空白 Excel 模板
│   ├── 单图电缆清册标准模板.xlsx
│   └── 正式拆搭接清单模板.xlsx
├── references/   # 各版式的识图规则与填表说明
│   ├── fault-recorder.md
│   ├── formal-list.md
│   ├── gis-recognition.md
│   ├── recognition-model.md
│   ├── single-drawing.md
│   └── switchgear-table.md
└── scripts/   # 转换图纸、识别接线和导出清单的程序
    ├── build_intermediate_ledger.py
    ├── cad_conversion.py
    ├── detect_big_frames.py
    ├── dwg_model.py
    ├── export_intermediate_xlsx.py
    ├── extract_cable_graph.py
    ├── formal_template.py
    ├── generate_formal_list.py
    ├── recognize_fault_recorder.py
    ├── recognize_gis.py
    ├── recognize_meter.py
    ├── recognize_switchgear_table.py
    └── test_drawings.py
```

---

## 📖 名词解释

| 名词 | 说明 |
| --- | --- |
| 大框 | 端子排区域的外边界，可以包含多个端子排。 |
| 端子排代号 | 一段端子排的标识，例如通用示例 `XT-A`。 |
| 端子序号 | 端子在所属排内的位置编号，例如 `07`。 |
| 端子号 | 端子排代号与端子序号组合，例如 `XT-A:07`。 |
| 回路号 | 电气回路的标识，应从与实际落点对应的栏位或线旁读取。 |
| 内配线号 | 设备内部的接线标识，按格内位置和连线关系读取。 |
| 主干 | 同一根电缆的框外连通线，可以由多个线段组成。 |
| 落线 | 从主干接向端子格的分支线。落线序号用于引用清册行。 |
| 对侧 | 电缆的另一端所在设备。去向是图上标注的设备名称。 |

---

[🧭 完整识图工作流](SKILL.md)
