# 单图识别和清册

DWG 先转换为 DXF。转换和识图使用用户当前提供的文件，并根据本图的格线、标注和接线方式选择分支。

## 专用版式

按图使用 `recognize_gis.py`、`recognize_switchgear_table.py`、`recognize_fault_recorder.py` 或 `recognize_meter.py` 生成五表 JSON。

```sh
python scripts/recognize_meter.py drawing.dxf --out rows.json
python scripts/export_intermediate_xlsx.py --rows rows.json --out 单图电缆清册.xlsx
```

## 常规横排

大框数量默认为自动检出。核对图面确有外框线，必要时按图修正 `frames.json`，并在 `geometry` 内保存经复核的 `frame_tolerance`、`contact_tolerance`。数值使用本图坐标单位。

```sh
python scripts/detect_big_frames.py drawing.dxf --out frames.json
python scripts/extract_cable_graph.py drawing.dxf --frames frames.json --out graph.json
python scripts/build_intermediate_ledger.py --graph graph.json --frames frames.json --terminals terminals.json --dxf drawing.dxf --out ledger.json
python scripts/export_intermediate_xlsx.py --graph graph.json --frames frames.json --ledger ledger.json --out 单图电缆清册.xlsx
```

`terminals.json` 的 `structure.terminals` 为本图的端子格识别数据。每项包含 `code`、整数 `num`、端子号的 `x`、`num_y`，以及已经按图核实的 `loop` 或 `func`。结合格线、接线关系及文字位置核对这些数据。单图诊断入口的直线近邻候选需要回看真实格线，正式入口会要求格线能唯一定位。

## 批测目录

```sh
python scripts/test_drawings.py 原图目录 --dxf-dir 对应DXF目录 --out 批测输出
```

递归读取原图文件。DXF 按对应相对路径或唯一同名匹配。加 `--workbooks` 可分别导出五表。每图记录采用的规则、落线与端子数量和待核项。

[单图电缆清册空白模板](../assets/单图电缆清册标准模板.xlsx)
