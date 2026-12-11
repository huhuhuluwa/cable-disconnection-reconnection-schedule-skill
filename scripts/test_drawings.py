#!/usr/bin/env python3
"""逐图试跑识别规则，导出五表数据和按输入文件对账的测试汇总。"""
import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path

from detect_big_frames import detect, strip_candidates
from dwg_model import load
from extract_cable_graph import (
    drawing_information, graph_segments, identify_routes, parse_cables,
    strict_drop_records, triangle_drop_candidates,
)
import recognize_fault_recorder
import recognize_gis
import recognize_meter
import recognize_switchgear_table


def classify(model, name):
    texts = {t["text"] for t in model.texts}
    titles = sorted((s for s in texts if "端子排图" in s and not s.startswith(("至", "到"))),
                    key=lambda s: (-len(s), s))
    title = titles[0] if titles else ""
    clue = f"{name} {title}"
    if "电度表" in clue or (
        model.cable_direction_attributes and any(t["text"] == "B" and t["rot"] % 180 == 90 for t in model.texts)
    ):
        return title, "电度表横排 B", recognize_meter.recognize
    if "WGL9000" in clue.upper() or (
        "端子号" in texts and texts.intersection({"内部线号", "内部接线线号"})
    ):
        return title, "故障录波器", recognize_fault_recorder.recognize
    if "端子号" in texts and "外引电缆" in texts:
        return title, "接线表式开关柜", switchgear_rows
    if "GIS汇控柜" in clue.replace(" ", "") or any(
        t["rot"] % 180 == 0 and recognize_gis.VERTICAL_TAG.fullmatch(t["text"]) for t in model.texts
    ):
        return title, "GIS 汇控柜", recognize_gis.recognize
    return title, "通用图元诊断", None


def switchgear_rows(path):
    rows, _ = recognize_switchgear_table.recognize(path)
    return rows


def diagnostic(model):
    frames, _ = detect(model)
    segments = graph_segments(model, frames)
    triangles = triangle_drop_candidates(model)
    drops = strict_drop_records(model, frames, candidates=triangles)
    cables = parse_cables(model)
    title, page = drawing_information(model, segments, frames)
    conflicts, unassigned, _ = identify_routes(
        cables, segments, frames, drops, title, page, triangle_candidates=triangles,
    )
    issues = [[None, None, "布局待核", "通用图元诊断仅定位大框、主干和落线候选。需确认端子格布局及回路号栏。"]]
    issues.extend([None, None, "主干归属冲突", str(item)] for item in conflicts)
    issues.extend([None, None, "落线归属待核", str(item)] for item in unassigned)
    if not frames:
        issues.append([None, None, "未定位端子排", "未检出符合常规横排特征的大框。"])
    trunks, cores = [], []
    for c in cables:
        frame_ids = {f for d in c["drops"] for f in d["frame_ids"]}
        trunks.append([c["id"], c["spec"], c["dest"], c["status"], len(c["trunk"]),
                       len(c["drops"]), "、".join(sorted(frame_ids)) or None])
        if not c["drops"]:
            issues.append([c["id"], None, "落线待核", c["status"] if c["status"] != "ok" else "未检出落线"])
        for i, drop in enumerate(c["drops"], 1):
            x, y = drop.get("terminal_point", drop["a"])
            frame = drop["frame_ids"][0] if len(drop["frame_ids"]) == 1 else None
            cores.append([c["id"], c["spec"], c["dest"], i, frame, None, None, "terminal_unresolved",
                          f"落点 ({x:.3f}, {y:.3f})，端子格待核。"])
    return {
        "大框识别": [[f["id"], str(f["box"]), f["numeric_count"], f["top_coverage"],
                    f["bottom_coverage"], f["score"]] for f in frames],
        "端子排代号候选": [[f["id"], s["code"], "–".join(s["number_run"]), s["x"], s["y"]]
                       for f in frames for s in strip_candidates(model, f)],
        "主干落线": trunks, "逐芯台账": cores, "问题记录": issues,
    }


def test_drawing(path, name):
    model = load(path)
    title, layout, recognizer = classify(model, name)
    fallback = ""
    if recognizer:
        try:
            tables = recognizer(path)
        except ValueError as error:
            fallback = str(error)
        else:
            if not any(r[3] is not None for r in tables["逐芯台账"]):
                fallback = "专用规则未输出逐芯落线。"
    if not recognizer or fallback:
        tables = diagnostic(model)
    if fallback:
        tables["问题记录"].insert(0, [None, None, "专用布局待核", fallback])

    mapped = [r for r in tables["逐芯台账"] if r[3] is not None]
    status = "专用规则试跑" if recognizer and not fallback else "仅图元诊断"
    names = Counter(row[2] for row in tables["问题记录"])
    return tables, dict(title=title, layout=layout, status=status, frames=len(tables["大框识别"]),
                        cables=len(tables["主干落线"]), drops=len(mapped),
                        terminals=sum(bool(r[5]) for r in mapped),
                        loops=sum(bool(r[6]) for r in mapped),
                        issues=sum(names.values()), issue_types=dict(names), detail=fallback)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="含原始 DWG/DXF 的目录，递归枚举")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dxf-dir", type=Path, help="DWG 转换后的 DXF，按原相对路径或唯一同名文件匹配")
    parser.add_argument("--cache", type=Path, help="DWG SHA-256 至已核对 DXF 的映射 JSON")
    parser.add_argument("--workbooks", action="store_true", help="同时输出原版式单图清册")
    args = parser.parse_args()
    if not args.input.is_dir():
        parser.error("输入目录不存在。")
    if args.out.resolve().is_relative_to(args.input.resolve()):
        parser.error("输出目录必须位于原图目录外。")
    cache = json.loads(args.cache.read_text(encoding="utf-8")) if args.cache else {}
    sources = sorted(p for p in args.input.rglob("*") if p.is_file() and p.suffix.lower() in {".dwg", ".dxf"})
    if not sources:
        parser.error("输入目录中没有 DWG 或 DXF。")
    # 批量平铺转换只允许唯一同名，以免同名图的结果互相覆盖。
    dwg_stems = Counter(p.stem.casefold() for p in sources if p.suffix.lower() == ".dwg")
    args.out.mkdir(parents=True, exist_ok=True)
    reports = []
    if args.workbooks:
        from export_intermediate_xlsx import export_rows
    for index, source in enumerate(sources, 1):
        relative = source.relative_to(args.input)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        record = dict(file=relative.as_posix(), sha256=digest)
        reports.append(record)
        entry = cache.get(digest, {})
        record["name"] = entry.get("name", source.stem)
        dxf = source if source.suffix.lower() == ".dxf" else None
        if dxf is None and args.dxf_dir:
            mirrored = args.dxf_dir / relative.with_suffix(".dxf")
            flat = args.dxf_dir / mirrored.name
            if mirrored.is_file():
                dxf = mirrored
            elif dwg_stems[source.stem.casefold()] == 1 and flat.is_file():
                dxf = flat
        if dxf is None and entry.get("dxf") and Path(entry["dxf"]).is_file():
            dxf = Path(entry["dxf"])
        if dxf is None:
            record.update(status="待转换", detail="缺少与该 DWG 对应的 DXF。")
            continue
        record["dxf"] = str(dxf)
        try:
            tables, summary = test_drawing(dxf, record["name"])
            result_file = args.out / "逐图数据" / f"{index:03d}_{source.stem}.json"
            result_file.parent.mkdir(exist_ok=True)
            result_file.write_text(json.dumps(tables, ensure_ascii=False, indent=2), encoding="utf-8")
            if args.workbooks:
                workbook = args.out / "单图清册" / result_file.with_suffix(".xlsx").name
                export_rows(tables, workbook)
                record["workbook"] = workbook.relative_to(args.out).as_posix()
            record.update(summary, result=result_file.relative_to(args.out).as_posix())
        except Exception as error:
            record.update(status="识别失败", detail=f"{type(error).__name__}: {error}")
        print(f"{index}/{len(sources)} {record['status']} {record['name']}", flush=True)
    (args.out / "逐图测试汇总.json").write_text(json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    columns = dict(file="源文件", name="已知图名", title="图内标题", status="试跑状态", layout="规则",
                   frames="大框数", cables="电缆或主干标注数", drops="已归属落线数",
                   terminals="已定位端子数", loops="已读回路号数", issues="问题数",
                   detail="说明", result="逐图数据", workbook="单图清册")
    with (args.out / "逐图测试汇总.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(columns.values())
        writer.writerows([[r.get(key, "") for key in columns] for r in reports])
    print(dict(Counter(r["status"] for r in reports)))


if __name__ == "__main__":
    main()
