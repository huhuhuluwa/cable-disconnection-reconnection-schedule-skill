#!/usr/bin/env python3
"""从 GIS 汇控柜 DXF 的格线、标注和落线生成单图清册数据。"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import re
from statistics import median
from types import SimpleNamespace

from dwg_model import load
from extract_cable_graph import (
    drawing_information, graph_segments, identify_routes, parse_cables,
    strict_drop_records, triangle_drop_candidates,
)


HORIZONTAL_TAG = re.compile(r"X(?:[0-9]{1,2}|[A-Z]{1,2})")
VERTICAL_TAG = re.compile(r"\d+Z")
CABLE_ID = r"(?:[A-Za-z0-9]+-[A-Za-z0-9]*'?|[0-9]+[A-Z]{2,5})"
DRAWING_LABEL = re.compile(
    rf"({CABLE_ID})(?:\s+(\d+\s*[Xx×*]\s*\d+(?:\.\d+)?(?:\(\d+\))?(?:\+\d+[Xx×*]\d+(?:\.\d+)?)?))?"
    r"(?:\s+[至到]\s*(.+))?"
)
LOOP = re.compile(r"""[+~-]?[A-Z0-9][A-Z0-9+%./"'’′-]*""", re.I)
CONTACT = 0.25


def edge_groups(edges):
    groups = []
    for xy, lo, hi in sorted(edges, key=lambda row: (row[1], row[2], row[0])):
        match = next((g for g in groups if abs(lo-g[0]) < 0.14 and abs(hi-g[1]) < 0.14), None)
        if match is None:
            groups.append((lo, hi, {xy}))
        else:
            match[2].add(xy)
    return groups


def split_edges(edges):
    xs = sorted(edges)
    unique = [x for i,x in enumerate(xs) if not i or x-xs[i-1] > 0.15]
    if len(unique) < 6:
        return []
    gaps = [b-a for a,b in zip(unique, unique[1:])]
    limit = median(gaps) * 1.85
    return partition(unique,limit)


def partition(values, limit):
    runs = []
    for value in values:
        if not runs or value-runs[-1][-1] > limit:
            runs.append([])
        runs[-1].append(value)
    return runs


def horizontal_strips(model, tags):
    if not tags:
        return []
    groups = edge_groups(model.vlines)
    strips = []
    for t in tags:
        x,y = t["x"], t["y"]
        candidates = []
        for bottom,top,edges in groups:
            if not (14 < y-bottom < 46 and 14 < top-y < 46):
                continue
            for run in split_edges(edges):
                if len(run) >= 6 and 0 < x-run[0] < 9 and x < run[1]+1.2:
                    candidates.append((len(run), bottom, top, run))
        if not candidates:
            continue
        _, bottom, top, edges = max(candidates)
        boxes = defaultdict(list)
        for n in model.texts:
            if not (edges[0] < n["x"] < edges[-1] and abs(n["y"]-y) < 2.9 and
                    n["rot"]%180 == 90 and n["text"].isdigit()):
                continue
            # A rotated CAD number extends left from its insertion point.
            cell = bisect_right(edges, n["x"]-0.55)-1
            if 0 <= cell < len(edges)-1:
                boxes[cell].append(n["text"])
        if boxes:
            strips.append(dict(tag=t, box=[edges[0],edges[-1],bottom,top], edges=edges, numbers=dict(boxes)))
    return strips


def vertical_strips(model, tags):
    if not tags:
        return []
    groups = edge_groups(model.vlines)
    strips = []
    for t in tags:
        x,y = t["x"], t["y"]
        candidates = [(bottom,top,run) for bottom,top,edges in groups if 0 < y-top < 8
                      for run in partition(sorted(edges),21) if len(run) >= 5 and run[0] < x < run[-1]]
        if not candidates:
            continue
        bottom,top,rails = max(candidates, key=lambda item: (len(item[2]), item[1]-item[0]))
        xmin,xmax = min(rails),max(rails)
        actual_rails = [(lo,hi) for xx,lo,hi in model.vlines if xx in rails and
                        abs(lo-bottom)<0.14 and abs(hi-top)<0.14]
        bottom = median(lo for lo,_ in actual_rails)
        top = median(hi for _,hi in actual_rails)
        number_columns = defaultdict(list)
        for n in model.texts:
            if xmin < n["x"] < xmax and bottom < n["y"] < top and n["rot"]%180==0 and n["text"].isdigit():
                column = bisect_right(rails,n["x"])-1
                number_columns[column].append(n)
        if not number_columns:
            continue
        number_column = max(number_columns.values(),key=lambda ns:len({n["text"] for n in ns if int(n["text"])<=200}))
        nx = median(n["x"] for n in number_column)
        lines = sorted(yh for yh,l,r in model.hlines if l < nx < r and bottom-0.1 <= yh <= top+0.1)
        edges = sorted({bottom,top,*(yh for i,yh in enumerate(lines) if not i or yh-lines[i-1]>0.14)})
        if len(edges) >= 3:
            if edges[1]-edges[0]<0.14:
                edges.pop(1)
            if edges[-1]-edges[-2]<0.14:
                edges.pop(-2)
        boxes = defaultdict(list)
        for n in number_column:
            k = bisect_right(edges,n["y"]+0.55)-1
            if 0 <= k < len(edges)-1:
                boxes[k].append(n["text"])
        if boxes:
            strips.append(dict(tag=t, box=[xmin,xmax,bottom,top], edges=edges, numbers=dict(boxes)))
    return strips


def cable_labels(model, vertical):
    cables = parse_cables(model)
    parsed = {c["id"] for c in cables}
    dest_text = [t for t in model.texts if t["text"].startswith(("至","到"))]
    assigned_dest = set()
    for t in model.texts:
        raw = t["text"]
        match = DRAWING_LABEL.fullmatch(raw)
        if not match or t["rot"]%180 != 0 or match[1] in parsed:
            continue
        cid,spec,dest = match.groups()
        if not dest:
            if vertical:
                nearby = [d for d in dest_text if abs(d["x"]-t["x"])<0.7 and 0 < t["y"]-d["y"] < 44]
            else:
                nearby = [d for d in dest_text if abs(d["y"]-t["y"])<0.65 and 0 < d["x"]-t["x"] < 60]
            if len(nearby)==1:
                associated = nearby[0]
                dest = associated["text"][1:]
                assigned_dest.add((associated["x"],associated["y"]))
        if not (spec or dest):
            continue
        cables.append(dict(id=cid,spec=spec,dest=dest,label={k:t[k] for k in ("x","y","text")}))
    if vertical:
        for t in dest_text:
            if (t["x"],t["y"]) not in assigned_dest:
                cables.append(dict(id=t["text"],display_id=None,spec=None,dest=t["text"][1:],
                                   label={k:t[k] for k in ("x","y","text")}))
    return cables


def swap_model(model):
    def swap(p):
        return (p[1],p[0])
    return SimpleNamespace(
        segments=[(swap(a),swap(b)) for a,b in model.segments],
        texts=[dict(t,x=t["y"],y=t["x"]) for t in model.texts],
        polylines=[dict(p,pts=[swap(pt) for pt in p["pts"]]) for p in model.polylines],
    )


def rect_dict(box, fid, count):
    return dict(id=fid,box=box,numeric_count=count)


def routes(model,strips,cables,vertical,contact=CONTACT):
    original = [rect_dict(s["box"],s["id"],sum(map(len,s["numbers"].values()))) for s in strips]
    if vertical:
        frame_graph = [dict(f,box=[f["box"][2],f["box"][3],f["box"][0],f["box"][1]]) for f in original]
        graph_model = swap_model(model)
        graph_cables = [dict(c,label=dict(c["label"],x=c["label"]["y"],y=c["label"]["x"])) for c in cables]
    else:
        frame_graph,graph_model,graph_cables = original,model,cables
    segments = graph_segments(graph_model,frame_graph)
    # The title block and sheet outline are matched in original drawing orientation.
    initial_geometry = graph_segments(model,original)
    title,borders = drawing_information(model,initial_geometry,original)
    if vertical and title:
        box = title["box"]
        title = dict(title,box=[box[2],box[3],box[0],box[1]])
    candidates = triangle_drop_candidates(graph_model)
    strict = strict_drop_records(graph_model,frame_graph,frame_tolerance=1.0,candidates=candidates)
    conflicts,unassigned,_ = identify_routes(
        graph_cables,segments,frame_graph,strict,title,borders,
        contact_tolerance=contact,triangle_candidates=candidates,
    )
    for d in unassigned:
        row = strict.get(d["segment"])
        if row is not None:
            d.update({k:row[k] for k in ("frame_ids","terminal_point") if k in row})
    if vertical:
        for c,adjusted in zip(cables,graph_cables,strict=True):
            c.update({k:adjusted[k] for k in ("trunk","status","drops")})
        for d in [*(d for c in cables for d in c["drops"]),*unassigned]:
            for key in ("a","b","terminal_point"):
                if key in d:
                    a,b = d[key]
                    d[key] = [b,a]
    return conflicts,unassigned


def terminal_at(strip,drop,vertical):
    point = drop.get("terminal_point",drop["a"])
    line_axis = point[1] if vertical else point[0]
    edges = strip["edges"]
    cell = bisect_right(edges,line_axis)-1
    near = [k for k in (cell,cell+1) if 0 < k < len(edges)-1 and abs(edges[k]-line_axis) <= 0.16]
    if near:
        k = near[0]
        left,right = (strip["numbers"].get(j,[]) for j in (k-1,k))
        if len(left)==len(right)==1:
            return f"{strip['tag']['text']}:{min(int(left[0]),int(right[0]))}",True
        return None,False
    choices = strip["numbers"].get(cell,[])
    return (f"{strip['tag']['text']}:{choices[0]}" if len(choices)==1 else None),False


def loop_candidates(model,drop,vertical):
    x,y = drop.get("terminal_point",drop["a"])
    sx,sy = drop["b"]
    if vertical:
        direction = 1 if sx>x else -1
        distance = abs(sx-x)
        eligible = [(abs(y-t["y"]),direction*(t["x"]-x),t) for t in model.texts
                    if t["rot"]%180==0 and LOOP.fullmatch(t["text"]) and -0.43 < t["y"]-y < 2.12 and
                    0.1 < direction*(t["x"]-x) <= distance+0.2]
    else:
        direction = 1 if sy>y else -1
        distance = abs(sy-y)
        eligible = [(abs(x-t["x"]),direction*(t["y"]-y),t) for t in model.texts
                    if t["rot"]%180==90 and LOOP.fullmatch(t["text"]) and -1.85 < t["x"]-x < 0.55 and
                    -0.07 < direction*(t["y"]-y) <= distance+0.3]
    return eligible


def loop_labels(model, drops, vertical):
    by_text = defaultdict(dict)
    for d in drops:
        if not d.get("frame_ids"):
            continue
        for distance,_,t in loop_candidates(model,d,vertical):
            key = (round(t["x"],3),round(t["y"],3),t["text"])
            by_text[key][d["segment"]] = distance
    by_drop = defaultdict(list)
    ambiguous = set()
    for (_,_,value),options in by_text.items():
        ranked = sorted(options,key=options.get)
        best = ranked[0]
        tied = [sid for sid in ranked if options[sid]-options[best]<0.12]
        if len(tied)>1:
            ambiguous.update(tied)
            continue
        if value not in by_drop[best]:
            by_drop[best].append(value)
    return by_drop,ambiguous


def edge_coverage(model, box, y):
    x0,x1,_,_ = box
    spans = sorted((max(x0,l),min(x1,r)) for yy,l,r in model.hlines if abs(yy-y)<0.24 and l<x1 and r>x0)
    total,end = 0,x0
    for left,right in spans:
        if right > end:
            total += right-max(left,end)
            end = right
    return round(total/(x1-x0),3)


def rows_for(model,strips,cables,conflicts,unassigned,vertical):
    frames, code_rows, trunks, cores, issues = [],[],[],[],[]
    by_id = {s["id"]:s for s in strips}
    signals_by_drop,ambiguous_text = loop_labels(model,[*(d for c in cables for d in c["drops"]),*unassigned],vertical)
    for s in strips:
        nums = [int(n) for cell in s["numbers"].values() for n in cell]
        box = s["box"]
        frames.append([s["id"],"["+", ".join(f"{v:.1f}" for v in box)+"]",len(nums),
                       edge_coverage(model,box,box[3]),edge_coverage(model,box,box[2]),None])
        t = s["tag"]
        code_rows.append([s["id"],t["text"],f"{min(nums)}-{max(nums)}" if nums else None,
                          round(t["x"],1),round(t["y"],1)])
        duplicate = sorted(num for num,count in Counter(nums).items() if count>1)
        if duplicate:
            values = "、".join(str(n) for n in duplicate)
            issues.append([None,None,"图面重号",f"{s['id']} 的 {t['text']} 中，端子序号 {values} 在多个格位出现。"])
    for conflict in conflicts:
        issues.append(["、".join(conflict["cables"]),None,"主干归属冲突",
                       f"图元 {conflict['segment']} 的连通主干关联多个电缆编号。"])
    for d in unassigned:
        if "a" in d:
            x,y = d.get("terminal_point",d["a"])
            tx,ty = d["b"]
            hits = d.get("frame_ids",[])
            terminal = terminal_at(by_id[hits[0]],d,vertical)[0] if len(hits)==1 else None
            signals = signals_by_drop[d["segment"]]
            clue = f" {terminal or '端子格待核'}，线旁标注 {signals[0]}。" if len(signals)==1 else f" {terminal or '端子格待核'}。"
            note = f"落点 ({x:.3f}, {y:.3f})，三角端 ({tx:.3f}, {ty:.3f})，未找到唯一有编号的主干。{clue}"
        else:
            note = f"CAD 线段 {d['segment']}，{d['reason']}。"
        issues.append([None,None,"主干归属待核",note])
    for c in sorted(cables,key=lambda c:(-c["label"]["y"],c["label"]["x"])):
        cid = c.get("display_id",c["id"])
        drops = c["drops"]
        seen = set()
        frame_ids = set()
        if not drops:
            status = c["status"] if c["status"] != "ok" else "no_drop"
            note = "图上有电缆标注，未确认到达端子排的落线。"
            cores.append([cid,c["spec"],c["dest"],None,None,None,None,status,note])
            issues.append([cid,None,"落线待核",note])
        if not c["spec"]:
            issues.append([cid,None,"规格未标注","图中该处未标电缆规格。"])
        if cid and cid.endswith("-"):
            issues.append([cid,None,"编号待核","图中只标了电缆编号前缀。"])
        for index,d in enumerate(drops,1):
            hits = d["frame_ids"]
            frame_ids.update(hits)
            x,y = d.get("terminal_point",d["a"])
            point = f"({x:.3f}, {y:.3f})"
            terminal,boundary = terminal_at(by_id[hits[0]],d,vertical) if len(hits)==1 else (None,False)
            loop = None
            issue = None
            status = "ok"
            if not terminal:
                status = "terminal_unresolved"
                other = d.get("cross_cable_connection")
                issue = (f"线端 {point} 接到 {other} 主干。" if other else f"落点 {point} 的端子格待核。")
            elif terminal in seen:
                issue = f"落点 {point} 与本电缆另一条线同为 {terminal}，端子号待核。"
                status,terminal = "duplicate_terminal",None
            else:
                seen.add(terminal)
                signals = signals_by_drop[d["segment"]]
                if len(signals)==1 and d["segment"] not in ambiguous_text:
                    loop = signals[0]
                else:
                    details = "、".join(signals) if signals else "无唯一标注"
                    issue = f"落点 {point} 的线旁回路号待核（{details}）。"
                if boundary:
                    issues.append([cid,index,"边界落点",f"{point} 按较小端子序号取 {terminal}。"])
            if issue:
                issues.append([cid,index,"端子号待核" if not terminal else "回路号待核",issue])
            cores.append([cid,c["spec"],c["dest"],index,"、".join(hits) or None,terminal,loop,status,issue])
        spec = re.fullmatch(r"(\d+)[xX×*]\d+(?:\.\d+)?\((\d+)\)",c["spec"] or "")
        if spec and len(drops) != int(spec[1])-int(spec[2]):
            issues.append([cid,None,"芯数差异",f"图纸确认 {len(drops)} 条落线，规格计算为 {int(spec[1])-int(spec[2])} 芯。"])
        trunks.append([cid,c["spec"],c["dest"],c["status"],len(c["trunk"]),len(drops),"、".join(sorted(frame_ids)) or None])
    return dict(zip(("大框识别","端子排代号候选","主干落线","逐芯台账","问题记录"),
                    (frames,code_rows,trunks,cores,issues),strict=True))


def recognize(path, contact=CONTACT):
    model = load(path)
    vertical_tags = [t for t in model.texts if t["rot"]%180==0 and VERTICAL_TAG.fullmatch(t["text"])]
    horizontal_tags = [t for t in model.texts if t["rot"]%180==90 and HORIZONTAL_TAG.fullmatch(t["text"])]
    vertical_regions = vertical_strips(model,vertical_tags)
    horizontal_regions = horizontal_strips(model,horizontal_tags)
    if vertical_regions and horizontal_regions:
        raise ValueError("图上同时检出横排和竖排端子区域，请核对各区边界和落线方向。")
    vertical = bool(vertical_regions)
    if vertical:
        strips = vertical_regions
        strips.sort(key=lambda s:s["box"][0])
    else:
        strips = horizontal_regions
        strips.sort(key=lambda s:(-round(s["box"][3]/4),s["box"][0]))
    if not strips:
        raise ValueError("没有找到可由端子排代号和格线共同确认的端子区域。")
    for i,strip in enumerate(strips,1):
        strip["id"] = f"B{i}"
    cables = cable_labels(model,vertical)
    conflicts,unassigned = routes(model,strips,cables,vertical)
    if contact != CONTACT:
        original_assignments = {d["segment"]:c["id"] for c in cables for d in c["drops"]}
        conflicts,unassigned = routes(model,strips,cables,vertical,contact)
        adjusted_assignments = {d["segment"]:c["id"] for c in cables for d in c["drops"]}
        if conflicts or any(adjusted_assignments.get(seg)!=cid for seg,cid in original_assignments.items()):
            raise ValueError("调整主干接点容差后出现归属冲突或改变了原有落线归属。请核对接点。")
    return rows_for(model,strips,cables,conflicts,unassigned,vertical)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf",type=Path)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--contact-tolerance",type=float,default=CONTACT,
                        help="经图元复核的主干接点容差，单位同 DXF")
    args = parser.parse_args()
    if not math.isfinite(args.contact_tolerance) or args.contact_tolerance<=0:
        parser.error("主干接点容差必须为有限正数。")
    try:
        results = recognize(args.dxf,args.contact_tolerance)
    except ValueError as error:
        parser.error(str(error))
    args.out.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding="utf-8")
    print({name:len(table) for name,table in results.items()})
    print(Counter(row[2] for row in results["问题记录"]))


if __name__ == "__main__":
    main()
