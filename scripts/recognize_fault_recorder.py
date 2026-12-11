#!/usr/bin/env python3
"""识别带端子号、内部线号和接线说明栏的故障录波器端子排图。"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re

from detect_big_frames import detect
from dwg_model import Model, load
from extract_cable_graph import (
    CABLE_RE, CONTACT_TOLERANCE, drawing_information, graph_segments, identify_routes, parse_cables,
    strict_drop_records, triangle_drop_candidates,
)


TAG = re.compile(r"(?:上接\s*)?(\d+D)(?:\s*[：:]\s*\d+)?")
NEXT_TAG = re.compile(r"下接\s*(\d+D)\s*[：:]\s*\d+")
INCOMPLETE_CABLE = re.compile(r"([A-Z0-9]+-)\s+(\d+[Xx×*]\d+(?:\.\d+)?(?:\(\d+\))?)\s+[至到]\s*(.+)")
SIGNAL = re.compile(r"""[+＋\-－~]?[A-Za-z0-9][A-Za-z0-9%+'′"./\-－]*""")
CHANNEL = re.compile(r"\d+[UI]-[ABCO]'?")


@dataclass
class Strip:
    code: str
    marker: dict
    frame: dict
    x0: float
    x1: float
    band: tuple
    edges: list
    numbers: dict


@dataclass
class Landing:
    terminal: str
    loop: str | None
    labels: list
    boundary: bool
    edge_distance: float
    edge_numbers: list
    near_edge: bool


def rotated_model(source, point, turns):
    model = Model()
    model.segments = [(point(a),point(b)) for a,b in source.segments]
    model.polylines = [dict(poly,pts=[point(p) for p in poly["pts"]]) for poly in source.polylines]
    model.texts = []
    for t in source.texts:
        x,y = point((t["x"],t["y"]))
        model.texts.append(dict(t,x=x,y=y,rot=(t["rot"]+90*turns)%360))
    return model


def original_box(box, inverse):
    x0,x1,y0,y1 = box
    p,q = inverse((x0,y0)),inverse((x1,y1))
    return [min(p[0],q[0]),max(p[0],q[0]),min(p[1],q[1]),max(p[1],q[1])]


def cable_labels(model):
    cables = parse_cables(model)
    for t in model.texts:
        if t["rot"] == 0 and (match := INCOMPLETE_CABLE.fullmatch(t["text"])):
            cables.append(dict(id=match[1],spec=match[2],dest=match[3],
                               label={key:t[key] for key in ("text","x","y")}))
    return cables


def orientation(source):
    candidates = Counter()
    for t in source.texts:
        is_label = CABLE_RE.fullmatch(t["text"]) or INCOMPLETE_CABLE.fullmatch(t["text"])
        if is_label and t["rot"]%90==0:
            candidates[(-t["rot"]//90)%4] += 1
    if not candidates:
        raise ValueError("图中未找到可用于确认旋转方向的电缆标注。")
    ranked = candidates.most_common(2)
    if len(ranked)>1 and ranked[0][1]==ranked[1][1]:
        raise ValueError("电缆标注有多种方向，需核对端子表及电缆方向。")
    return ranked[0][0]


def outer_frames(model):
    approximate,_ = detect(model)
    headings = [t for t in model.texts if t["text"]=="端子号" and t["rot"]%180==90]
    frames = []
    for frame in reversed(approximate):
        x0,x1,y0,y1 = frame["box"]
        inside = [t for t in headings if x0<t["x"]<x1 and y0<t["y"]<y1]
        if len(inside)!=1:
            continue
        def rail(y):
            lines = [(float(yy),float(l),float(r)) for yy,l,r in model.hlines
                     if abs(yy-y)<.3 and min(r,x1)-max(l,x0) > (x1-x0)*.72]
            if not lines:
                raise ValueError("端子表缺少可确认的外边线。")
            return max(lines,key=lambda line:line[2]-line[1])
        bottom,left0,right0 = rail(y0)
        top,left1,right1 = rail(y1)
        frames.append(dict(id=f"B{len(frames)+1}",box=[min(left0,left1),max(right0,right1),bottom,top],
                           heading=inside[0]))
    if not frames or len(frames)!=len(headings):
        raise ValueError("端子号栏标题无法与全部端子表外框一一对应。")
    return frames


def read_numbers(model, frame):
    left,right,bottom,top = frame["box"]
    x,y = frame["heading"]["x"],frame["heading"]["y"]
    dividers = [float(yy) for yy,l,r in model.hlines if l-.1<=x<=r+.1 and bottom<=yy<=top]
    band = max(yy for yy in dividers if yy<y),min(yy for yy in dividers if yy>y)
    if bottom in band or top in band:
        raise ValueError("端子号栏缺少可确认的两条栏线。")
    edges = []
    middle = sum(band)/2
    for xx,lo,hi in sorted(model.vlines):
        if left-.07 <= xx <= right+.07 and lo <= middle <= hi and hi-lo>10:
            if not edges or abs(xx-edges[-1])>.14:
                edges.append(float(xx))
    digits = defaultdict(set)
    texts = [t for t in model.texts if left<t["x"]<right and bottom<t["y"]<top and t["rot"]%180==90]
    for t in texts:
        if band[0]+.18<t["y"]<band[1]-.18 and t["text"].isdigit():
            index = bisect_right(edges,t["x"]-.45)-1
            if 0<=index<len(edges)-1:
                digits[index].add((round(t["y"],3),t["text"]))
    numbers = {}
    for index, pieces in digits.items():
        if len({p[0] for p in pieces})==len(pieces):
            number = "".join(value for _,value in sorted(pieces))
            if len(number)<=3:
                numbers[index] = number
    return texts,band,edges,numbers


def build_strips(model,frames):
    strips = []
    for frame in frames:
        texts,band,edges,numbers = read_numbers(model,frame)
        if not numbers:
            raise ValueError(f"{frame['id']} 无法确认端子号栏的有效序号。")
        markers = {}
        for t in sorted(texts,key=lambda t:t["x"]):
            if match := TAG.fullmatch(t["text"]):
                markers.setdefault(match[1],t)
        starts = [(t["x"],code,t) for code,t in markers.items()]
        if not starts:
            raise ValueError(f"{frame['id']} 未找到端子排代号或上接标注。")
        left,right,_,_ = frame["box"]
        before_first = [int(n) for i,n in numbers.items() if edges[i+1]<=starts[0][0]]
        if before_first:
            # A shared frame can start with the previous strip's continuation before a new tag.
            previous = strips[-1] if strips else None
            next_x,new_code,_ = starts[0]
            links = [t for t in texts if t["x"]<next_x and (match:=NEXT_TAG.fullmatch(t["text"]))
                     and match[1]==new_code]
            if not previous or len(links)!=1 or min(before_first)!=max(map(int,previous.numbers.values()))+1:
                raise ValueError(f"{frame['id']} 前段端子排的续号归属待核。")
            starts.insert(0,(left,previous.code,links[0]))
        for i,(x,code,marker) in enumerate(starts):
            limit = starts[i+1][0] if i+1<len(starts) else right
            local = {k:n for k,n in numbers.items() if x < (edges[k]+edges[k+1])/2 < limit}
            if local:
                strips.append(Strip(code,marker,frame,left if i==0 else x,limit,band,edges,local))
    return strips


def trace_routes(source,model,frames,cables,point,inverse,tolerance):
    originals = [dict(f,box=original_box(f["box"],inverse)) for f in frames]
    title,borders = drawing_information(source,graph_segments(source,originals), originals)
    if title:
        title = dict(title,box=original_box(title["box"],point))
    segments = graph_segments(model,frames)
    triangles = triangle_drop_candidates(model)
    drops = strict_drop_records(model,frames,candidates=triangles)
    conflicts,unassigned,_ = identify_routes(cables,segments,frames,drops,title,borders,
                                              contact_tolerance=tolerance,triangle_candidates=triangles)
    return conflicts,unassigned


def row_signal(inside,outside):
    for labels in (outside,inside):
        choices = [v for v in labels if SIGNAL.fullmatch(v) and not CHANNEL.fullmatch(v)]
        if choices:
            return choices[0] if len(choices)==1 else None
    return None


def locate(model,strips,drop):
    x,y = drop.get("terminal_point",drop["a"])
    candidates = [s for s in strips if s.frame["id"] in drop["frame_ids"] and s.x0<=x<=s.x1]
    if len(candidates)!=1:
        return None
    strip = candidates[0]
    cell = bisect_right(strip.edges,x)-1
    if not 0<=cell<len(strip.edges)-1:
        return None
    nearest = min((cell,cell+1),key=lambda i:abs(strip.edges[i]-x))
    distance = abs(strip.edges[nearest]-x)
    width = strip.edges[cell+1]-strip.edges[cell]
    adjacent = [int(strip.numbers[i]) for i in (nearest-1,nearest) if i in strip.numbers]
    boundary = distance<=.14
    if boundary:
        if len(adjacent)!=2:
            return None
        cell = min((nearest-1,nearest),key=lambda i:int(strip.numbers[i]))
    if cell not in strip.numbers:
        return None
    _,_,y0,y1 = strip.frame["box"]
    bottom,top = strip.band
    from_above = abs(y-y1)<abs(y-y0)
    cell_left,cell_right = strip.edges[cell:cell+2]
    outside,inside = {},{}
    end = drop["b"][1]
    for t in model.texts:
        if t["rot"]%180!=90:
            continue
        tx,ty = t["x"],t["y"]
        if cell_left < tx-.45 < cell_right and (top+.1<ty<y1+.03 if from_above else y0-.03<ty<bottom-.1):
            inside[t["text"]] = None
        if (min(y,end)-.24<ty<max(y,end)+.24 and (ty>y+.1 if from_above else ty<y-.1)
                and -1.5<tx-x<1.45):
            outside[t["text"]] = None
    terminal = f"{strip.code}:{strip.numbers[cell]}"
    return Landing(terminal,row_signal(inside,outside),list(outside)+list(inside),
                   boundary,distance,sorted(adjacent),distance<=.10*width)


def ambiguous_landings(landings):
    by_terminal = defaultdict(list)
    for index,landing in enumerate(landings):
        if landing:
            by_terminal[landing.terminal].append((index,landing))
    ambiguous = set()
    for candidates in by_terminal.values():
        if len(candidates)==1:
            continue
        interior = [index for index,hit in candidates if not hit.near_edge]
        if len(interior)==1 and not any(hit.boundary for _,hit in candidates):
            ambiguous.update(index for index,_ in candidates if index!=interior[0])
        else:
            ambiguous.update(index for index,_ in candidates)
    return ambiguous


def core_rows(model,strips,cable,inverse,issues):
    cid,spec,dest = (cable[k] for k in ("id","spec","dest"))
    prefix = [cid,spec,dest]
    drops = sorted(cable["drops"],key=lambda d:d["a"][0])
    if not drops:
        note = "未确认该电缆的落线。"
        issues.append([cid,None,"落线待核",note])
        status = "no_drop" if cable["status"]=="ok" else cable["status"]
        return [[*prefix,None,None,None,None,status,note]]
    hits = [locate(model,strips,d) for d in drops]
    duplicates = ambiguous_landings(hits)
    rows = []
    for i,(drop,hit) in enumerate(zip(drops,hits,strict=True)):
        index = i+1
        x,y = inverse(drop.get("terminal_point",drop["a"]))
        point = f"({x:.3f}, {y:.3f})"
        frame = "、".join(drop["frame_ids"]) or None
        terminal,loop,status,note = None,None,"ok",None
        issue_type = "回路号待核"
        if hit is None:
            status,issue_type = "terminal_unresolved","落点待核"
            other = drop.get("cross_cable_connection")
            note = f"落点 {point} 接到 {other} 主干。" if other else f"落点 {point} 无法确认唯一端子格。"
        elif i in duplicates:
            status,issue_type = "duplicate_terminal","落点待核"
            edge_note = ""
            if len(hit.edge_numbers)==2:
                edge = "/".join(str(n) for n in hit.edge_numbers)
                edge_note = f"距 {edge} 公用边线约 {hit.edge_distance:.3f} 图纸单位，"
            note = f"落点 {point} 与同缆另一条线同落 {hit.terminal}，{edge_note}端子号及回路号留空待核。"
        else:
            terminal,loop = hit.terminal,hit.loop
            if not loop:
                detail = f"，图上接线标注「{'、'.join(hit.labels)}」" if hit.labels else ""
                note = f"{terminal} 未确认回路号{detail}。"
            elif re.search(r"%%\d{3}",loop):
                issue_type = "CAD 字符待核"
                note = f"{terminal} 的 CAD 自定义字符按图元保留。"
        if note:
            issues.append([cid,index,issue_type,note])
        if terminal and hit.boundary:
            issues.append([cid,index,"边界落点",f"{point} 按较小端子序号取 {terminal}。"])
        rows.append([*prefix,index,frame,terminal,loop,status,note])
    return rows


def make_rows(model,frames,strips,cables,conflicts,unassigned,inverse):
    frame_rows,strip_rows,trunks,cores,issues = [],[],[],[],[]
    counts = Counter()
    numbers_by_code = defaultdict(list)
    for strip in strips:
        values = list(map(int,strip.numbers.values()))
        fid = strip.frame["id"]
        counts[fid] += len(values)
        numbers_by_code[strip.code].extend(values)
        x,y = inverse((strip.marker["x"],strip.marker["y"]))
        strip_rows.append([fid,strip.code,f"{min(values)}-{max(values)}",round(x,1),round(y,1)])
    for code,values in numbers_by_code.items():
        missing = sorted(set(range(min(values),max(values)+1))-set(values))
        if missing:
            holes = "、".join(str(v) for v in missing)
            issues.append([None,None,"续号待核",f"{code} 图面编号跳过 {holes}。"])
        repeats = sorted(n for n,count in Counter(values).items() if count>1)
        if repeats:
            repeated = "、".join(str(v) for v in repeats)
            issues.append([None,None,"图面重号",f"{code} 重复标注端子序号 {repeated}。"])
    for frame in frames:
        box = "["+", ".join(f"{v:.1f}" for v in original_box(frame["box"],inverse))+"]"
        frame_rows.append([frame["id"],box,counts[frame["id"]],None,None,None])
    for conflict in conflicts:
        ids = "、".join(conflict["cables"])
        issues.append([ids,None,"主干归属冲突",f"同一连通主干关联 {ids}。"])
    for drop in unassigned:
        note = f"线段 {drop['segment']} 未确认唯一主干。"
        if "a" in drop:
            x,y = inverse(drop["a"])
            note += f" 落点 ({x:.3f}, {y:.3f})。"
        issues.append([None,None,"主干归属待核",note])

    for cable in sorted(cables,key=lambda c:c["label"]["y"]):
        cid,spec,dest = (cable[k] for k in ("id","spec","dest"))
        cores.extend(core_rows(model,strips,cable,inverse,issues))
        drops = cable["drops"]
        count = len(drops)
        involved = sorted({fid for d in drops for fid in d["frame_ids"]})
        trunks.append([cid,spec,dest,cable["status"],len(cable["trunk"]),count,"、".join(involved) or None])
        if cid.endswith("-"):
            issues.append([cid,None,"编号待核","图中只标了电缆编号前缀。"])
        match = re.fullmatch(r"(\d+)[Xx*×]\d+(?:\.\d+)?(?:\((\d+)\))?",spec)
        if not match:
            continue
        total,spare = int(match[1]),match[2]
        if spare is not None and count != total-int(spare):
            issues.append([cid,None,"芯数差异",f"图纸有 {count} 条落线，规格计算为 {total-int(spare)} 芯。"])
        elif spare is None and count != total:
            issues.append([cid,None,"芯数说明",f"规格标注总计 {total} 芯，图纸有 {count} 条落线，备用芯数未标注。"])
    return {"大框识别":frame_rows,"端子排代号候选":strip_rows,"主干落线":trunks,
            "逐芯台账":cores,"问题记录":issues}


def recognize(path,tolerance=CONTACT_TOLERANCE):
    source = load(path)
    turns = orientation(source)
    def point(p):
        x,y = p
        return ((x,y),(-y,x),(-x,-y),(y,-x))[turns]
    def inverse(p):
        x,y = p
        return ((x,y),(y,-x),(-x,-y),(-y,x))[turns]
    model = rotated_model(source,point,turns)
    frames = outer_frames(model)
    strips = build_strips(model,frames)
    cables = cable_labels(model)
    conflicts,unassigned = trace_routes(source,model,frames,cables,point,inverse,tolerance)
    return make_rows(model,frames,strips,cables,conflicts,unassigned,inverse)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dxf",type=Path)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--contact-tolerance",type=float,default=CONTACT_TOLERANCE)
    args = parser.parse_args()
    if not math.isfinite(args.contact_tolerance) or args.contact_tolerance<=0:
        parser.error("主干接点容差必须为有限正数。")
    try:
        result = recognize(args.dxf,args.contact_tolerance)
    except ValueError as error:
        parser.error(str(error))
    args.out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print({name:len(rows) for name,rows in result.items()})


if __name__=="__main__":
    main()
