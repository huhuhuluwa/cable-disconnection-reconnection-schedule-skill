#!/usr/bin/env python3
"""识别带横排 B 端子格的电度表柜和电度表重动继电器屏。"""
import argparse
from bisect import bisect_right
from collections import defaultdict
import json
from pathlib import Path
import re

from detect_big_frames import detect, strip_candidates
from dwg_model import load
from extract_cable_graph import (
    CONTACT_TOLERANCE, drawing_information, graph_segments, identify_routes,
    strict_drop_records, triangle_drop_candidates,
)
from recognize_fault_recorder import SIGNAL, cable_labels

CABLE_ID = re.compile(r"[A-Z0-9]+[-－][A-Z0-9]+")
SPEC = re.compile(r"(\d+)[xX×*]\d+(?:\.\d+)?(?:\((\d+)\))?")
TOP_BUS = re.compile(r"至[柜屏]顶小母线")
GRID_TOLERANCE = 0.08
BOUNDARY_TOLERANCE = 0.14


def split_label(parts):
    identifiers = [t for t in parts if CABLE_ID.fullmatch(t["text"])]
    specs = [t["text"] for t in parts if SPEC.fullmatch(t["text"])]
    destinations = [t["text"][1:].strip() for t in parts if t["text"].startswith("至") and t["text"][1:].strip()]
    if len(identifiers) == len(destinations) == 1 and len(specs) <= 1:
        text = identifiers[0]
        return dict(id=text["text"].replace("－", "-"), spec=next(iter(specs), None),
                    dest=destinations[0], label=dict(text))


def meter_cables(model):
    cables = cable_labels(model)
    for block in model.inserts:
        if block["name"].upper() == "CIRCUITL":
            cable = split_label(block["attribute_texts"])
            if cable:
                cables.append(cable)

    attributes = [t for t in model.cable_direction_attributes if t["rot"] % 180 == 0 and t["height"] > 0]
    for text in attributes:
        if not CABLE_ID.fullmatch(text["text"]):
            continue
        height = text["height"]
        right = sorted(
            (p for p in attributes if abs(p["y"] - text["y"]) <= height / 6
             and 0 < p["x"] - text["x"] <= 20 * height),
            key=lambda p: p["x"],
        )
        end = next((i for i, part in enumerate(right) if CABLE_ID.fullmatch(part["text"])), len(right))
        cable = split_label([text] + right[:end])
        if cable:
            cables.append(cable)
    for text in model.texts + attributes:
        if text["rot"] % 180 == 0 and TOP_BUS.fullmatch(text["text"]):
            cables.append(dict(id=text["text"], dest=text["text"][1:], spec=None,
                               label=dict(text), display_id=None))
    return cables


def vertical_chain(model, x, bottom, top):
    intervals = sorted((lo, hi) for xx, lo, hi in model.vlines if abs(xx - x) <= GRID_TOLERANCE)
    end = bottom
    for lo, hi in intervals:
        if lo <= end + GRID_TOLERANCE:
            end = max(end, hi)
    return end >= top - GRID_TOLERANCE


def meter_table(model):
    approximate, _ = detect(model)
    candidates = {
        (strip["x"], strip["y"], tuple(strip["number_run"]))
        for frame in approximate for strip in strip_candidates(model, frame) if strip["code"] == "B"
    }
    if len(candidates) != 1:
        raise ValueError("未检出唯一带连续端子序号的 B 端子排。")
    x, y, _ = next(iter(candidates))
    # 找越过端子排代号的上下边线，再接到数字格的横线和右侧竖边。
    outlines = []
    for yy, a, b in model.hlines:
        if not a < x < b:
            continue
        rails = [(r, l) for ry, l, r in model.hlines if abs(ry - yy) <= GRID_TOLERANCE
                 and abs(l - b) <= GRID_TOLERANCE]
        if rails:
            right, grid_left = max(rails)
            outlines.append((yy, a, grid_left, right))
    matches = [(lo, hi) for lo in outlines for hi in outlines if lo[0] < y < hi[0]
               and all(abs(a - b) <= GRID_TOLERANCE for a, b in zip(lo[1:], hi[1:]))
               and vertical_chain(model, lo[1], lo[0], hi[0])
               and vertical_chain(model, lo[3], lo[0], hi[0])]
    if not matches:
        raise ValueError("B 端子排缺少可闭合的外边线。")
    lo, hi = max(matches, key=lambda pair: pair[1][0] - pair[0][0])
    bottom, left, grid_left, right = lo
    top = hi[0]
    rails = sorted({bottom, top} | {yy for yy, a, b in model.hlines
                                    if bottom < yy < top and a <= grid_left + GRID_TOLERANCE
                                    and b >= right - GRID_TOLERANCE})
    band = bisect_right(rails, y)
    low, high = rails[band - 1:band + 1]
    edges = []
    midpoint = (low + high) / 2
    for xx, a, b in sorted(model.vlines):
        if grid_left - GRID_TOLERANCE <= xx <= right + GRID_TOLERANCE and a < midpoint < b:
            if not edges or xx - edges[-1] > GRID_TOLERANCE:
                edges.append(xx)
    texts = [t for t in model.texts if t["rot"] % 180 == 90
             and grid_left < t["x"] < right and bottom < t["y"] < top]
    numbers = defaultdict(set)
    for t in texts:
        if low < t["y"] < high and t["text"].isdigit():
            numbers[bisect_right(edges, t["x"]) - 1].add(int(t["text"]))
    if sum(len(items) == 1 for items in numbers.values()) < 3:
        raise ValueError("未能由格线确认 B 排端子序号。")
    frame = dict(id="B1", box=[left, right, bottom, top])
    return frame, edges, numbers, rails, band, texts, (x, y)


def landing(table, drop):
    frame, edges, numbers, rails, band, texts, _ = table
    x, y = drop.get("terminal_point", drop["a"])
    if drop.get("cross_cable_connection"):
        return None, None, f"落线接到另一根电缆 {drop['cross_cable_connection']} 的主干。"
    cell = bisect_right(edges, x) - 1
    if not 0 <= cell < len(edges) - 1 or drop["frame_ids"] != [frame["id"]]:
        return None, None, "落点未唯一接入 B 排数字格。"
    border = min((cell, cell + 1), key=lambda i: abs(edges[i] - x))
    if abs(edges[border] - x) <= BOUNDARY_TOLERANCE:
        adjacent = [numbers[i] for i in (border - 1, border)]
        if any(len(items) != 1 for items in adjacent):
            return None, None, "公共边线的相邻端子格不明确。"
        cell = min((border - 1, border), key=lambda i: min(numbers[i]))
    if len(numbers[cell]) != 1:
        return None, None, "落点所在格没有唯一端子序号。"
    terminal = f"B:{next(iter(numbers[cell]))}"
    # 本布局回路号在靠电缆接入侧的相邻栏。只读该格和该栏的文字。
    bottom, top = rails[0], rails[-1]
    signal_band = rails[band:band + 2] if y > (bottom + top) / 2 else rails[max(0, band - 2):band]
    if len(signal_band) != 2:
        return terminal, None, "端子格的接线侧没有可确认的回路栏。"
    low, high = signal_band
    # 竖写文字的插入点在字形右边，用格宽的一部分校正到字形内部。
    inset = (edges[cell + 1] - edges[cell]) / 8
    labels = sorted({t["text"] for t in texts if edges[cell] < t["x"] - inset < edges[cell + 1]
                     and low < t["y"] < high})
    signals = [v for v in labels if SIGNAL.fullmatch(v)]
    if len(signals) == 1:
        return terminal, signals[0], None
    note = f"图上标注「{'、'.join(labels)}」，" if labels else ""
    return terminal, None, f"{note}回路号待核。"


def recognize(path):
    model = load(path)
    table = meter_table(model)
    frame, _, numbers, _, _, _, marker = table
    frames = [frame]
    segments = graph_segments(model, frames)
    title, page = drawing_information(model, segments, frames)
    cables = meter_cables(model)
    triangles = triangle_drop_candidates(model)
    drops = strict_drop_records(model, frames, frame_tolerance=CONTACT_TOLERANCE, candidates=triangles)
    conflicts, unassigned, _ = identify_routes(
        cables, segments, frames, drops, title, page, triangle_candidates=triangles,
    )
    issues = [[None, None, "主干归属冲突", str(item)] for item in conflicts]
    issues.extend([None, None, "落线归属待核", str(item)] for item in unassigned)
    trunks, cores = [], []
    for cable in sorted(cables, key=lambda c: -c["label"]["y"]):
        cid, spec, dest = cable.get("display_id", cable["id"]), cable["spec"], cable["dest"]
        cable_drops = sorted(cable["drops"], key=lambda d: d.get("terminal_point", d["a"])[0])
        trunks.append([cid, spec, dest, cable["status"], len(cable["trunk"]), len(cable_drops),
                       frame["id"] if any(d["frame_ids"] for d in cable_drops) else None])
        if not cable_drops:
            issues.append([cid, None, cable["status"] if cable["status"] != "ok" else "no_drop",
                           "未识别到可归属的落线。"])
        if spec and (match := SPEC.fullmatch(spec)):
            total, spare = int(match[1]), match[2]
            if len(cable_drops) != total - int(spare or 0):
                detail = f"落线 {len(cable_drops)} 条，规格 {spec}。"
                issues.append([cid, None, "芯数差异" if spare is not None else "芯数说明", detail])
        if not spec:
            issues.append([cid, None, "规格未标注", f"至{dest}。"])
        seen = set()
        for i, drop in enumerate(cable_drops, 1):
            terminal, loop, note = landing(table, drop)
            issue_type = "回路号待核" if terminal else "端子号待核"
            if terminal in seen:
                note = f"同缆已有落线接入 {terminal}。"
                terminal = loop = None
                issue_type = "同缆端子重复"
            elif loop and re.search(r"%%\d{3}", loop):
                note = "回路号含 CAD 自定义字符，保留图元原码。"
                issue_type = "CAD 字符待核"
            if terminal:
                seen.add(terminal)
            if note:
                x, y = drop.get("terminal_point", drop["a"])
                issues.append([cid, i, issue_type, f"({x:.3f}, {y:.3f}) {note}"])
            cores.append([cid, spec, dest, i, frame["id"] if drop["frame_ids"] else None,
                          terminal, loop, "ok" if terminal else "terminal_unresolved", note])
    number_values = {n for items in numbers.values() for n in items}
    bounds = [round(v, 1) for v in frame["box"]]
    return {
        "大框识别": [[frame["id"], str(bounds), len(number_values), 1, 1, None]],
        "端子排代号候选": [[frame["id"], "B", f"{min(number_values)}–{max(number_values)}", *marker]],
        "主干落线": trunks, "逐芯台账": cores, "问题记录": issues,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    args.out.write_text(json.dumps(recognize(args.dxf), ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
