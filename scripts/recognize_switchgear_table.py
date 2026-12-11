#!/usr/bin/env python3
"""从接线表式开关柜 DXF 识别表外电缆及逐行落点。"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

from dwg_model import load
from extract_cable_graph import (
    drawing_information, enters_frame, graph_segments, linked_components,
)


HEADERS = ("外引电缆", "连接设备", "线号", "端子号", "端子型号", "线号", "连接设备", "外引电缆")
TAG = re.compile(r"=?[A-Za-z0-9]+(?:[-+][A-Za-z0-9]+)+")
LABEL = re.compile(
    r"(?P<id>[A-Za-z0-9]+(?:[-－][A-Za-z0-9]+|'?))\s+"
    r"(?P<spec>\d+\s*[*×Xx]\s*\d+(?:\.\d+)?(?:\(\d+\))?(?:\+\d+[*×Xx]\d+(?:\.\d+)?)?)"
    r"(?:\s+[至到]\s*(?P<destination>.+))?"
)
EDGE_TOLERANCE = 0.25
CONTACT_TOLERANCE = 0.35


@dataclass
class Table:
    frame: dict
    tag: dict
    columns: list
    rows: list
    cells: dict

    def cell(self, row, column):
        return self.cells.get((row, column), ())


def merge_positions(values, tolerance=0.075):
    result = []
    for value in sorted(values):
        if not result or value - result[-1] > tolerance:
            result.append(value)
    return result


def table_at_header(model, heading, index):
    x, y = heading["x"], heading["y"]
    headers = [t for t in model.texts if t["text"] in HEADERS and abs(t["y"]-y) < 0.3]
    top_edges = {(yt, left, right) for yt,left,right in model.hlines if left < x < right and 1 < yt-y < 16}
    options = []
    for top,left,right in top_edges:
        local = sorted((t for t in headers if left-0.1 <= t["x"] <= right+0.1),key=lambda t:t["x"])
        if tuple(t["text"] for t in local) != HEADERS:
            continue
        rails = [(xx,lo) for xx,lo,hi in model.vlines
                 if left-0.08 <= xx <= right+0.08 and abs(hi-top) < 0.1 and lo < y-7]
        columns = merge_positions(xx for xx,_ in rails)
        if len(columns) != len(HEADERS)+1:
            continue
        if any(not columns[i]-0.15 <= t["x"] <= columns[i+1]+0.15 for i,t in enumerate(local)):
            continue
        bottoms = Counter(round(lo,3) for xx,lo in rails if columns[0] <= xx <= columns[-1])
        bottom, count = bottoms.most_common(1)[0]
        if count <= len(columns)//2:
            continue
        rows = merge_positions(yy for yy,l,r in model.hlines if bottom-0.002 <= yy <= top+0.002
                               and abs(l-left) < 0.15 and abs(r-right) < 0.15)
        if len(rows) < 4 or abs(rows[0]-bottom) > 0.05 or abs(rows[-1]-top) > 0.05:
            continue
        options.append((left,right,columns,rows))
    if len(options) != 1:
        return None
    left,right,columns,rows = options[0]
    tag_row = len(rows)-3
    tags = [t for t in model.texts if columns[3] <= t["x"] < columns[4]
            and rows[tag_row] <= t["y"] < rows[tag_row+1] and TAG.fullmatch(t["text"])]
    if len(tags) != 1:
        return None
    cells = defaultdict(set)
    for t in model.texts:
        if not (left <= t["x"] < right and rows[0] <= t["y"] < rows[tag_row]):
            continue
        row = bisect_right(rows,t["y"])-1
        # Some CAD attributes start a fraction of a unit to the left of their column edge.
        col = min(bisect_right(columns,t["x"]+EDGE_TOLERANCE)-1,len(HEADERS)-1)
        cells[row,col].add(t["text"])
    frame = {"id":f"B{index}", "box":[left,right,rows[0],rows[-1]]}
    return Table(frame,tags[0],columns,rows,{key:sorted(texts) for key,texts in cells.items()})


def find_tables(model):
    heads = sorted((t for t in model.texts if t["text"] == "端子号" and t["rot"] % 180 == 0),
                   key=lambda t:(-round(t["y"]),t["x"]))
    tables = []
    for heading in heads:
        table = table_at_header(model,heading,len(tables)+1)
        if table:
            tables.append(table)
    return tables


def within(point, frame, pad=0):
    x,y = point
    l,r,b,t = frame["box"]
    return l-pad <= x <= r+pad and b-pad <= y <= t+pad


def external_segments(model,tables):
    frames = [table.frame for table in tables]
    segments = graph_segments(model,frames)
    title,borders = drawing_information(model,segments,frames)
    frames_to_exclude = frames + ([title] if title else [])
    return {
        s["i"]:s for s in segments if s["i"] not in borders and
        not any(enters_frame(s,f) or all(within(s[end],f,EDGE_TOLERANCE) for end in ("a","b"))
                for f in frames_to_exclude)
    }


def label_segments(model, segments, tables):
    headings = []
    destinations = []
    for t in model.texts:
        point = t["x"],t["y"]
        if t["rot"] % 180 or any(within(point,table.frame) for table in tables):
            continue
        if match := LABEL.fullmatch(t["text"]):
            headings.append((t,match))
        elif t["text"].startswith(("至","到")) and len(t["text"]) > 1:
            destinations.append(t)
    horizontal = {
        sid:s for sid,s in segments.items()
        if abs(s["a"][1]-s["b"][1]) < EDGE_TOLERANCE and abs(s["a"][0]-s["b"][0]) >= 8
    }

    def seeds(t, above, max_end_gap):
        x,y = t["x"],t["y"]
        choices = []
        for sid,s in horizontal.items():
            a,b = s["a"],s["b"]
            left,right = sorted((a[0],b[0]))
            h = (a[1]+b[1])/2
            gap = (y-h)*above
            if 0 < gap < 6 and left-max_end_gap <= x <= right+max_end_gap:
                outside = max(left-x,x-right,0)
                choices.append((outside > EDGE_TOLERANCE,gap,outside,sid))
        return sorted(choices)

    def lead(t, above, max_end_gap=2):
        choices = seeds(t,above,max_end_gap)
        if choices and (len(choices)==1 or choices[0][:3] != choices[1][:3]):
            return choices[0][-1]
        return None

    cables = []
    used = set()
    for t,match in sorted(headings,key=lambda pair:-pair[0]["y"]):
        seed = lead(t,1,13)
        destination = match["destination"]
        nearby = [d for d in destinations if abs(d["x"]-t["x"]) < 4 and 0 < t["y"]-d["y"] < 7
                  and lead(d,-1) == seed] if seed is not None else []
        if len(nearby)==1 and not destination:
            destination = nearby[0]["text"][1:].strip()
            used.add((nearby[0]["x"],nearby[0]["y"]))
        cables.append({"id":match["id"].replace("－","-"),"spec":match["spec"],"destination":destination,
                       "seed":seed,"label":t})
    for t in destinations:
        if (t["x"],t["y"]) in used:
            continue
        seed = lead(t,1)
        if seed is not None:
            reference_notes = [n["text"] for n in model.texts if n["text"].startswith("电缆编号详见")
                               and abs(n["x"]-t["x"]) < 8 and 0 < t["y"]-n["y"] < 8]
            cables.append({"id":None,"spec":None,"destination":t["text"][1:].strip(),"seed":seed,
                           "label":t,"reference_note":reference_notes[0] if len(reference_notes)==1 else None})
    return cables


def contacts_at_table(segments, tables):
    contacts = {}
    for sid,s in segments.items():
        if abs(s["a"][1]-s["b"][1]) > EDGE_TOLERANCE:
            continue
        ends = ((s["a"],s["b"]), (s["b"],s["a"]))
        for table in tables:
            left,right,bottom,top = table.frame["box"]
            for p,q in ends:
                if not bottom < p[1] < top:
                    continue
                side = None
                if abs(p[0]-left) <= EDGE_TOLERANCE and q[0] < left-EDGE_TOLERANCE:
                    side = 0
                elif abs(p[0]-right) <= EDGE_TOLERANCE and q[0] > right+EDGE_TOLERANCE:
                    side = len(HEADERS)-1
                if side is not None:
                    contacts.setdefault(sid,[]).append((table,side,p))
    return contacts


def terminal_and_loop(table, side, point):
    y = point[1]
    rows = table.rows
    row = bisect_right(rows,y)-1
    at_boundary = [i for i in (row,row+1) if 0 <= i < len(rows) and abs(rows[i]-y) <= EDGE_TOLERANCE]
    if at_boundary:
        if len(at_boundary) != 1:
            return None,None,"落点邻近多条行界",None
        boundary = at_boundary[0]
        adjacent = [number_in_row(table,i) for i in (boundary-1,boundary)]
        if not all(adjacent):
            return None,None,"行界两侧未确认端子序号",None
        row = boundary-1 if int(adjacent[0]) < int(adjacent[1]) else boundary
    number = number_in_row(table,row)
    if number is None:
        return None,None,"接入行未确认唯一端子序号",None
    terminal = f"{table.tag['text']}:{number}"
    loops = table.cell(row,side)
    if len(loops) != 1:
        return terminal,None,"同侧外引电缆列未确认唯一回路号",row
    return terminal,loops[0],None,row


def number_in_row(table, row):
    values = [v for v in table.cell(row,3) if v.isdigit()]
    return values[0] if len(values) == 1 else None


def line_groups(segments, cables, contacts, tolerance):
    _, component_by_segment = linked_components(segments,tolerance)
    members = defaultdict(list)
    owners = defaultdict(list)
    landings = defaultdict(list)
    for sid,component in component_by_segment.items():
        members[component].append(sid)
    for index,c in enumerate(cables):
        if c["seed"] is not None:
            owners[component_by_segment[c["seed"]]].append(index)
    for sid,items in contacts.items():
        landings[component_by_segment[sid]].extend((sid,*item) for item in items)
    return members,owners,landings


def summarize(tables,cables,groups):
    members,owners,landings = groups
    frame_rows,strip_rows,trunks,cores,issues = [],[],[],[],[]
    evidence = []
    for table in tables:
        frame = table.frame
        box = "["+", ".join(f"{v:.1f}" for v in frame["box"])+"]"
        nums = [int(number) for row,col in sorted(table.cells) if col==3 and (number := number_in_row(table,row))]
        frame_rows.append([frame["id"],box,len(nums),1,1,None])
        tag = table.tag
        strip_rows.append([frame["id"],tag["text"],f"{min(nums)}-{max(nums)}" if nums else None,
                           round(tag["x"],1),round(tag["y"],1)])
        if duplicate := [str(n) for n,count in Counter(nums).items() if count>1]:
            issues.append([None,None,"图面重号",f"{tag['text']} 重复标注端子序号 {'、'.join(duplicate)}。"])

    component_by_index = {i:group for group,indexes in owners.items() for i in indexes}
    for group,indices in owners.items():
        if len(indices)>1:
            identifiers = "、".join(cables[i]["id"] or cables[i]["destination"] for i in indices)
            issues.append([identifiers,None,"主干归属冲突",f"同一连通主干关联 {identifiers}，线段编号 {group}。"])
    for group,items in landings.items():
        if group in owners:
            continue
        for _,table,side,point in items:
            terminal,loop,_,_ = terminal_and_loop(table,side,point)
            x,y = point
            note = f"{'左' if side == 0 else '右'}侧落点 ({x:.3f}, {y:.3f})，{terminal or '端子待核'}"
            if loop:
                note += f"，外引标注 {loop}"
            issues.append([None,None,"表外接线归属待核",note+"。该连通线组未找到电缆标注。"])
    for i,c in enumerate(cables):
        cid,spec,dest = c["id"],c["spec"],c["destination"]
        group = component_by_index.get(i)
        prefix = [cid,spec,dest]
        status = "ok"
        if group is None:
            status = "no_trunk_seed"
        elif len(owners[group]) != 1:
            status = "shared_trunk_conflict"
        items = sorted(landings.get(group,()),key=lambda item:(item[1].frame["id"],-item[3][1],item[2]))
        if status != "ok":
            items = []
        if not items:
            x,y = c["label"]["x"],c["label"]["y"]
            note = f"电缆标注 ({x:.3f}, {y:.3f}) 未确认到表内的接线。"
            cores.append([*prefix,None,None,None,None,status if status != "ok" else "no_drop",note])
            issues.append([cid,None,"落线待核",note])
        frames = set()
        terminals = set()
        for index,(sid,table,side,point) in enumerate(items,1):
            fid = table.frame["id"]
            frames.add(fid)
            terminal,loop,problem,row = terminal_and_loop(table,side,point)
            if terminal and terminal in terminals:
                problem = f"同一电缆重复接入 {terminal}"
                terminal,loop = None,None
            if terminal:
                terminals.add(terminal)
            if problem:
                x,y = point
                problem = f"({x:.3f}, {y:.3f}) {problem}。"
                issues.append([cid,index,"端子号待核" if not terminal else "回路号待核",problem])
            cores.append([*prefix,index,fid,terminal,loop,"ok" if terminal else "terminal_unresolved",problem])
            if row is not None:
                evidence.append({
                    "电缆编号":cid,"落线序号":index,"大框":fid,"端子号":terminal,"回路号":loop,
                    "接入侧":"左" if side==0 else "右","接入坐标":list(point),"线段编号":sid,
                    "左侧连接设备":list(table.cell(row,1)),"左侧线号":list(table.cell(row,2)),
                    "右侧连接设备":list(table.cell(row,6)),"右侧线号":list(table.cell(row,5)),
                })
        if cid is None:
            note = f"图上标注「至{dest}」，电缆编号和规格留空。"
            if c.get("reference_note"):
                note += f"原图备注「{c['reference_note']}」。"
            issues.append([None,None,"编号和规格未标注",note])
        elif dest is None:
            issues.append([cid,None,"去向待核","未确认与该主干对应的去向标注。"])
        core_count = re.fullmatch(r"(\d+)\s*[*×Xx]\s*\d+(?:\.\d+)?\((\d+)\)",spec or "")
        if core_count and status == "ok":
            expected = int(core_count[1])-int(core_count[2])
            if len(items) != expected:
                issues.append([cid,None,"芯数差异",f"图纸确认 {len(items)} 条落线，规格计算为 {expected} 芯。"])
        trunk_size = len(members.get(group,()))-len({item[0] for item in items}) if status == "ok" else 0
        trunks.append([*prefix,status,trunk_size,len(items),"、".join(sorted(frames)) or None])
    rows = {"大框识别":frame_rows,"端子排代号候选":strip_rows,"主干落线":trunks,
            "逐芯台账":cores,"问题记录":issues}
    return rows,evidence


def recognize(path,tolerance=CONTACT_TOLERANCE):
    model = load(path)
    tables = find_tables(model)
    if not tables:
        raise ValueError("未找到同时具备完整表头、格线和端子排代号的接线表。")
    segments = external_segments(model,tables)
    cables = label_segments(model,segments,tables)
    contacts = contacts_at_table(segments,tables)
    groups = line_groups(segments,cables,contacts,tolerance)
    return summarize(tables,cables,groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf",type=Path)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--evidence",type=Path,help="保存接入坐标、设备端子及线号。")
    parser.add_argument("--contact-tolerance",type=float,default=CONTACT_TOLERANCE)
    args = parser.parse_args()
    if not math.isfinite(args.contact_tolerance) or args.contact_tolerance <= 0:
        parser.error("主干接点容差必须为有限正数。")
    rows,evidence = recognize(args.dxf,args.contact_tolerance)
    args.out.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding="utf-8")
    if args.evidence:
        args.evidence.write_text(json.dumps(evidence,ensure_ascii=False,indent=2),encoding="utf-8")
    print({name:len(values) for name,values in rows.items()})


if __name__ == "__main__":
    main()
