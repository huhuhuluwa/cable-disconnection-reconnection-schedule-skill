#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""首轮严格电缆图形提取：只沿线段追踪主干和落线，不用回路号反推端子。"""
from __future__ import annotations
import argparse,json,re,math
from collections import defaultdict, deque
from pathlib import Path
from dwg_model import load

CONTACT_TOLERANCE = 0.25
FRAME_TOLERANCE = 3.0
CABLE_RE = re.compile(
    r'^(?P<id>[A-Za-z0-9]+[-－][A-Za-z0-9]+)\s+'
    r'(?P<spec>\d+\s*[Xx×*＊]\s*[0-9.]+(?:\s*\([^)]*\))?)'
    r'(?:\s*[至到]\s*(?P<dest>.*))?$'
)

def expected_used(spec):
 m=re.match(r'^(\d+)X[^()]+(?:\((\d+)\))?$',spec.replace('×','X').replace('*','X'))
 if not m:return None
 total=int(m.group(1)); spare=int(m.group(2) or 0); return total-spare

def inside(pt,frames,pad=1.0):
 x,y=pt
 return [f for f in frames if f['box'][0]-pad<=x<=f['box'][1]+pad and f['box'][2]-pad<=y<=f['box'][3]+pad]

def point_inside(pt, frames, pad=0.0):
 return bool(inside(pt,frames,pad))

def norm(p): return (float(p[0]),float(p[1]))
def dist(a,b): return math.hypot(a[0]-b[0],a[1]-b[1])
def near(a,b,tol=1.5): return dist(a,b)<=tol

def parse_cables(model):
    cables, destinations = [], []
    for text in model.texts:
        if text['rot'] % 180 != 0:
            continue
        value = text['text'].strip()
        match = CABLE_RE.fullmatch(value)
        if match:
            cables.append({
                'id': match['id'].replace('－', '-'),
                'spec': match['spec'].replace(' ', ''),
                'dest': (match['dest'] or '').strip(),
                'label': {field: text[field] for field in ('x', 'y', 'text')},
            })
        elif value.startswith(('至', '到')) and value[1:].strip():
            destinations.append(text)

    # 编号和去向可能是同一行的两个 CAD 对象。去向只绑定它左侧紧邻的电缆标注。
    candidates = defaultdict(list)
    for text in destinations:
        left = [
            (index, cable['label']['x']) for index, cable in enumerate(cables)
            if abs(cable['label']['y'] - text['y']) <= CONTACT_TOLERANCE
            and cable['label']['x'] < text['x']
        ]
        if left:
            nearest_x = max(x for _, x in left)
            matches = [index for index, x in left if x == nearest_x]
            if len(matches) == 1 and not cables[matches[0]]['dest']:
                candidates[matches[0]].append(text)
    for index, matches in candidates.items():
        if len(matches) == 1:
            text = matches[0]
            cables[index]['dest'] = text['text'].strip()[1:].strip()
            cables[index]['destination_label'] = {field: text[field] for field in ('x', 'y', 'text')}
    return cables

def graph_segments(model,frames):
 items=[]
 for i,(a,b) in enumerate(model.segments):
  a,b=norm(a),norm(b)
  if dist(a,b)<1: continue
  # keep axis-aligned or nearly axis-aligned CAD segments
  if abs(a[0]-b[0])>1.5 and abs(a[1]-b[1])>1.5: continue
  mid=((a[0]+b[0])/2,(a[1]+b[1])/2)
  endpoint_inside=point_inside(a,frames,2.0) or point_inside(b,frames,2.0)
  mid_inside=point_inside(mid,frames,0.0)
  items.append({'i':i,'a':a,'b':b,'mid':mid,'inside':mid_inside,
                'crosses_frame':bool(mid_inside and not endpoint_inside)})
 return items

def segment_key(a, b):
    # 独立线段和多段线中的重叠线段可能只有浮点误差。
    return tuple(sorted(tuple(round(float(value), 9) for value in point) for point in (a, b)))


def triangle_drop_candidates(model):
    """识别带三角的长线段，并保留原 CAD 线段编号。"""
    segment_ids = defaultdict(list)
    for sid, (a, b) in enumerate(model.segments):
        segment_ids[segment_key(a, b)].append(sid)

    candidates = {}
    for polyline in model.polylines:
        if polyline['closed'] or len(polyline['pts']) < 4:
            continue
        near_end, far_end, tip, return_point = map(norm, polyline['pts'][-4:])
        if dist(near_end, far_end) < 5 or dist(far_end, tip) > 3 or dist(tip, return_point) > 3:
            continue
        if abs(near_end[0] - far_end[0]) > 1.5 and abs(near_end[1] - far_end[1]) > 1.5:
            continue
        stem = {'a': near_end, 'b': far_end}
        if not touches_segment(return_point, stem) or touches_segment(tip, stem):
            continue
        stems = segment_ids[segment_key(near_end, far_end)]
        first_edge = segment_ids[segment_key(far_end, tip)]
        second_edge = segment_ids[segment_key(tip, return_point)]
        if not (stems and first_edge and second_edge):
            continue
        sid = stems[0]
        candidates[sid] = {
            'segment': sid, 'a': list(near_end), 'b': list(far_end), 'triangle': True,
            'triangle_segments': first_edge + second_edge, 'stem_segments': stems,
            'trunk_contact_points': [far_end, tip],
        }
    return candidates


def terminal_frame_ids(point, previous, frames, tolerance):
    """判断线段是否从外侧到达框边，且落点在这条边的范围内。"""
    x, y = point
    px, py = previous
    hits = []
    for frame in frames:
        x0, x1, y0, y1 = frame['box']
        horizontal_edge = x0 <= x <= x1 and (
            (abs(y - y0) <= tolerance and py < y) or (abs(y - y1) <= tolerance and py > y)
        )
        vertical_edge = y0 <= y <= y1 and (
            (abs(x - x0) <= tolerance and px < x) or (abs(x - x1) <= tolerance and px > x)
        )
        if horizontal_edge or vertical_edge:
            hits.append(frame['id'])
    return hits


def trace_bent_drop(start, segments, frames, tolerance):
    """沿唯一的端点接续追到框边。分叉、接到线段中部或路径中断时停止。"""
    point = start
    path = []
    while True:
        next_steps = []
        for sid, segment in segments.items():
            if sid in path:
                continue
            a, b = segment['a'], segment['b']
            if near(point, a, CONTACT_TOLERANCE):
                next_steps.append((sid, b))
            elif near(point, b, CONTACT_TOLERANCE):
                next_steps.append((sid, a))
            elif touches_segment(point, segment):
                return None
        if len(next_steps) != 1:
            return None
        sid, end = next_steps[0]
        path.append(sid)
        hits = terminal_frame_ids(end, point, frames, tolerance)
        if len(hits) == 1:
            return end, hits, path
        if hits or any(enters_frame(segments[sid], frame) for frame in frames):
            return None
        point = end


def strict_drop_records(model, frames, *, frame_tolerance=FRAME_TOLERANCE, candidates=None):
    candidates = triangle_drop_candidates(model) if candidates is None else candidates
    marked = {
        sid for drop in candidates.values()
        for sid in drop['stem_segments'] + drop['triangle_segments']
    }
    ordinary_segments = {}
    seen = set()
    for sid, (a, b) in enumerate(model.segments):
        a, b = norm(a), norm(b)
        key = segment_key(a, b)
        if sid in marked or key in seen:
            continue
        seen.add(key)
        ordinary_segments[sid] = {'a': a, 'b': b}

    drops = {}
    for sid, candidate in candidates.items():
        drop = dict(candidate)
        near_end, far_end = drop['a'], drop['b']
        contact = min(frame_tolerance, CONTACT_TOLERANCE)
        hits = terminal_frame_ids(near_end, far_end, frames, contact)
        if not hits and not any(enters_frame(drop, frame) for frame in frames):
            extension = trace_bent_drop(
                near_end, ordinary_segments, frames, contact,
            )
            if extension is not None:
                end, hits, path = extension
                drop.update(terminal_point=end, terminal_path_segments=path)
            elif any(touches_segment(near_end, segment) for segment in ordinary_segments.values()):
                # 另一端已经接到框外线时，邻近框边的距离不能替代表内接点。
                continue
        if not hits:
            hits = terminal_frame_ids(near_end, far_end, frames, frame_tolerance)
        if not hits:
            continue
        drop['frame_ids'] = hits
        drops[sid] = drop
    return drops

def enters_frame(segment, frame, tolerance=CONTACT_TOLERANCE):
    """检查整段线是否进入大框内部。边缘容差吸收大框拟合误差。"""
    x0, x1, y0, y1 = frame['box']
    lower, upper = 0.0, 1.0
    for start, end, low, high in zip(
        segment['a'], segment['b'], (x0 + tolerance, y0 + tolerance),
        (x1 - tolerance, y1 - tolerance),
    ):
        if low >= high:
            return False
        change = end - start
        if abs(change) < 1e-9:
            if not low < start < high:
                return False
            continue
        entry, exit = sorted(((low - start) / change, (high - start) / change))
        lower, upper = max(lower, entry), min(upper, exit)
        if lower >= upper:
            return False
    return True


def touches_segment(point, segment, tolerance=CONTACT_TOLERANCE):
    """CAD 点接触线段的有限范围，包括端点和线段中部。"""
    ax, ay = segment['a']
    bx, by = segment['b']
    dx, dy = bx - ax, by - ay
    fraction = ((point[0] - ax) * dx + (point[1] - ay) * dy) / (dx * dx + dy * dy)
    fraction = max(0.0, min(1.0, fraction))
    return near(point, (ax + fraction * dx, ay + fraction * dy), tolerance)


def rectangle_outlines(segments):
    """找上下横线和两边竖线均有图元支撑的矩形。"""
    horizontal = [s for s in segments if abs(s['a'][1] - s['b'][1]) <= CONTACT_TOLERANCE]
    vertical = [s for s in segments if abs(s['a'][0] - s['b'][0]) <= CONTACT_TOLERANCE]
    outlines = []
    for index, bottom in enumerate(horizontal):
        x0, x1 = sorted((bottom['a'][0], bottom['b'][0]))
        y_bottom = bottom['a'][1]
        for top in horizontal[index + 1:]:
            left, right = sorted((top['a'][0], top['b'][0]))
            y_top = top['a'][1]
            if max(abs(x0 - left), abs(x1 - right)) > CONTACT_TOLERANCE:
                continue
            y0, y1 = sorted((y_bottom, y_top))
            if y1 - y0 <= CONTACT_TOLERANCE:
                continue
            sides = [
                next((s for s in vertical if touches_segment((x, y0), s)
                      and touches_segment((x, y1), s)), None)
                for x in (x0, x1)
            ]
            if all(sides):
                outlines.append({
                    'box': (x0, x1, y0, y1),
                    'edges': [bottom['i'], top['i'], *(side['i'] for side in sides)],
                })
    return outlines


def drawing_information(model, segments, frames):
    """以常见标题栏字段和闭合边框定位图纸信息区。"""
    keywords = {'图号', '日期', '比例', '设计', '审核', '校核', '批准', '竣工图'}
    labels = [(t['x'], t['y'], ''.join(t['text'].split())) for t in model.texts]
    labels = [(x, y, word) for x, y, word in labels if word in keywords]
    outlines = rectangle_outlines(segments)
    page_outlines = [
        rect for rect in outlines if frames and all(
            rect['box'][0] < f['box'][0] < f['box'][1] < rect['box'][1]
            and rect['box'][2] < f['box'][2] < f['box'][3] < rect['box'][3]
            for f in frames
        )
    ]
    margin_edges = {sid for rect in page_outlines for sid in rect['edges']}
    min_y = min((f['box'][2] for f in frames), default=math.inf)
    title_candidates = []
    for rect in outlines:
        x0, x1, y0, y1 = rect['box']
        frame_bottoms = [
            frame['box'][2] for frame in frames
            if x0 < frame['box'][1] and frame['box'][0] < x1
        ]
        if y1 >= min(frame_bottoms, default=min_y):
            continue
        words = {word for x, y, word in labels if x0 <= x <= x1 and y0 <= y <= y1}
        if '图号' in words and len(words) >= 3:
            title_candidates.append((len(words), -(x1 - x0) * (y1 - y0), rect))
    title = max(title_candidates, key=lambda item: item[:2])[2] if title_candidates else None
    return title, margin_edges


def linked_components(segments, tolerance=CONTACT_TOLERANCE):
    """仅在一条线的端点接触另一条线时相连。"""
    adjacency = {sid: [] for sid in segments}
    items = list(segments.items())
    for index, (left_id, left) in enumerate(items):
        for right_id, right in items[index + 1:]:
            if (any(touches_segment(left[end], right, tolerance) for end in ('a', 'b'))
                    or any(touches_segment(right[end], left, tolerance) for end in ('a', 'b'))):
                adjacency[left_id].append(right_id)
                adjacency[right_id].append(left_id)
    component_by_segment = {}
    for sid in adjacency:
        if sid in component_by_segment:
            continue
        pending = [sid]
        component_by_segment[sid] = sid
        while pending:
            for neighbor in adjacency[pending.pop()]:
                if neighbor not in component_by_segment:
                    component_by_segment[neighbor] = sid
                    pending.append(neighbor)
    return adjacency, component_by_segment


def trunk_seed(cable, segments):
    lx, ly = cable['label']['x'], cable['label']['y']
    candidates = []
    for sid, segment in segments.items():
        ax, ay = segment['a']
        bx, by = segment['b']
        if abs(ay - by) <= 1.5 and min(ax, bx) - 8 <= lx <= max(ax, bx) + 8:
            gap = abs((ay + by) / 2 - ly)
            if gap <= 3.0:
                candidates.append((gap, -abs(bx - ax), sid))
    return min(candidates)[2] if candidates else None


def cross_cable_drops(cables, trunks, external_candidates, tolerance):
    """识别三角端和落线端明确接到不同电缆主干的线段。"""
    if not external_candidates:
        return {}
    marked = {
        sid for drop in external_candidates.values()
        for sid in drop['stem_segments'] + drop['triangle_segments']
    }
    ordinary = {sid: segment for sid, segment in trunks.items() if sid not in marked}
    _, components = linked_components(ordinary, tolerance)
    labels = defaultdict(list)
    for cable in cables:
        seed = trunk_seed(cable, ordinary)
        if seed is not None:
            labels[components[seed]].append(cable['id'])

    def unique_owner(points):
        touched = {
            components[sid] for sid, segment in ordinary.items()
            if any(touches_segment(point, segment, tolerance) for point in points)
        }
        if len(touched) != 1:
            return None
        owners = labels[next(iter(touched))]
        return owners[0] if len(owners) == 1 else None

    result = {}
    for sid, drop in external_candidates.items():
        owner = unique_owner(drop['trunk_contact_points'])
        other = unique_owner([drop['a']])
        if owner and other and owner != other:
            result[sid] = dict(drop, frame_ids=[], cross_cable_connection=other)
    return result


def identify_routes(cables, segments, frames, drops, title, page_edges, *,
                    contact_tolerance=CONTACT_TOLERANCE, triangle_candidates=None):
    # 大框的几何边缘允许有小量坐标误差。端点都位于框内或边缘的线归入端子排。
    drop_geometry = set(drops)
    for drop in drops.values():
        drop_geometry.update(drop['triangle_segments'])
        drop_geometry.update(drop.get('stem_segments', []))
        drop_geometry.update(drop.get('terminal_path_segments', []))
    excluded = page_edges | set(title['edges'] if title else ())
    trunks = {}
    for segment in segments:
        sid = segment['i']
        if sid in drop_geometry or sid in excluded:
            continue
        if title and any(inside(segment[end], [title], CONTACT_TOLERANCE) for end in ('a', 'b')):
            continue
        if title and enters_frame(segment, title, tolerance=0):
            continue
        if any(enters_frame(segment, frame) or all(
                inside(segment[end], [frame], CONTACT_TOLERANCE) for end in ('a', 'b')
        ) for frame in frames):
            continue
        trunks[sid] = segment

    external = {sid: drop for sid, drop in (triangle_candidates or {}).items() if sid in trunks}
    wrong_connections = cross_cable_drops(cables, trunks, external, contact_tolerance)
    if wrong_connections:
        drops = {**drops, **wrong_connections}
        for drop in wrong_connections.values():
            for sid in drop['stem_segments'] + drop['triangle_segments']:
                trunks.pop(sid, None)

    adjacency, components = linked_components(trunks, contact_tolerance)
    component_members = defaultdict(list)
    for sid, component in components.items():
        component_members[component].append(sid)

    component_labels = defaultdict(list)
    for cable in cables:
        cable.update(status='no_trunk_seed', trunk=[], drops=[])
        seed = trunk_seed(cable, trunks)
        if seed is not None:
            component_labels[components[seed]].append((cable, seed))

    conflicts, unresolved, extra_paths = [], [], []
    for component, labels in component_labels.items():
        if len(labels) != 1:
            ids = sorted({cable['id'] for cable, _ in labels})
            conflicts.append({'segment': component, 'cables': ids})
            for cable, _ in labels:
                cable['status'] = 'shared_trunk_conflict'
            continue
        cable, _ = labels[0]
        cable.update(status='ok', trunk=component_members[component])

    for sid, drop in drops.items():
        contacts = {
            key: point for key, segment in trunks.items()
            for point in drop['trunk_contact_points'] if touches_segment(point, segment, contact_tolerance)
        }
        matched = {components[key] for key in contacts if components[key] in component_labels}
        if len(matched) != 1:
            unresolved.append({
                'segment': sid, 'a': drop['a'], 'b': drop['b'],
                'reason': 'multiple_connected_trunks' if matched else 'no_connected_trunk',
            })
            continue
        component = next(iter(matched))
        labels = component_labels[component]
        if len(labels) != 1:
            unresolved.append({'segment': sid, 'reason': 'shared_trunk_conflict'})
            continue
        cable, seed = labels[0]
        targets = {key for key in contacts if components[key] == component}
        queue = deque([seed])
        previous = {seed: None}
        while queue:
            current = queue.popleft()
            if current in targets:
                break
            for neighbor in adjacency[current]:
                if neighbor not in previous:
                    previous[neighbor] = current
                    queue.append(neighbor)
        path = []
        while current is not None:
            path.append(current)
            current = previous[current]
        path.reverse()
        cable['drops'].append({
            **drop, 'frame_hits': drop['frame_ids'], 'touch': contacts[path[-1]], 'trunk_path': path,
        })
        if len(path) > 1:
            extra_paths.append({'segment': sid, 'cable': cable['id'], 'trunk_path': path})
    return conflicts, unresolved, extra_paths


def main():
 ap=argparse.ArgumentParser();ap.add_argument('dxf');ap.add_argument('--frames',required=True);ap.add_argument('--out',required=True);a=ap.parse_args()
 model=load(a.dxf)
 frame_data=json.loads(Path(a.frames).read_text(encoding='utf-8'))
 frames=frame_data['frames']
 geometry=frame_data.get('geometry', {})
 if not isinstance(geometry,dict):
  ap.error('frames.json 中的 geometry 必须为对象')
 frame_tolerance=geometry.get('frame_tolerance',FRAME_TOLERANCE)
 contact_tolerance=geometry.get('contact_tolerance',CONTACT_TOLERANCE)
 for name,value in (('frame_tolerance',frame_tolerance),('contact_tolerance',contact_tolerance)):
  if type(value) not in (int,float) or not math.isfinite(value) or value<=0:
   ap.error(f'geometry.{name} 必须为正数')
 segs=graph_segments(model,frames)
 triangle_candidates=triangle_drop_candidates(model)
 strict_records=strict_drop_records(model,frames,frame_tolerance=frame_tolerance,candidates=triangle_candidates)
 title, page_edges = drawing_information(model, segs, frames)
 cables = parse_cables(model)
 if title:
  cables = [c for c in cables if not inside((c['label']['x'], c['label']['y']), [title])]
 conflicts, unresolved, branch_paths = identify_routes(
  cables,segs,frames,strict_records,title,page_edges,
  contact_tolerance=contact_tolerance,triangle_candidates=triangle_candidates,
 )
 core_overflow=[]
 for c in cables:
  exp=expected_used(c['spec']); actual=len(c.get('drops',[]))
  c['expected_used_cores']=exp
  c['core_check']='count_report_only'
  if exp is not None and actual>exp: core_overflow.append({'cable':c['id'],'actual':actual,'expected':exp})
 crossings=[]
 for s in segs:
  if not s.get('crosses_frame'): continue
  sa,sb=s['a'],s['b']; lo_x,hi_x=sorted((sa[0],sb[0])); lo_y,hi_y=sorted((sa[1],sb[1])); ignore=False
  for f in frames:
   x0,x1,y0,y1=f['box'];
   if abs(sa[0]-sb[0])<=1.5 and (abs(sa[0]-x0)<=2 or abs(sa[0]-x1)<=2) and max(0,min(hi_y,y1)-max(lo_y,y0))>=.75*(y1-y0): ignore=True
   if abs(sa[1]-sb[1])<=1.5 and (abs(sa[1]-y0)<=2 or abs(sa[1]-y1)<=2) and max(0,min(hi_x,x1)-max(lo_x,x0))>=.75*(x1-x0): ignore=True
  if not ignore: crossings.append({'segment':s['i'],'a':s['a'],'b':s['b']})
 data={'drawing':Path(a.dxf).name,'frames':frames,'cables':cables,'trunk_conflicts':conflicts,
       'trunk_crosses_frame':crossings,'branch_paths':branch_paths,
       'drawing_information_box':title['box'] if title else None, 'page_outline_segments':sorted(page_edges),
       'core_overflow':core_overflow,'unassigned_drops':unresolved,
       'summary':{'cables':len(cables),'with_trunk':sum(c['status']=='ok' for c in cables),
                  'drops':sum(len(c['drops']) for c in cables),'conflicts':len(conflicts),
                  'trunk_crosses_frame':len(crossings),'branch_paths':len(branch_paths),
                  'unassigned_strict_drops':len(unresolved),'core_overflow':len(core_overflow)}}
 Path(a.out).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8'); print(json.dumps(data,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
