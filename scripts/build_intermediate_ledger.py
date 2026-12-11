#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把主干/落线结果与端子格信息合并为首轮中间台账。
端子号只能由落线的几何位置确定，回路号只从已匹配的端子格读取。
"""
from __future__ import annotations
import argparse,json,math,re
from pathlib import Path
from statistics import median
from dwg_model import load

def terminal_frame(drop, frames):
    if drop.get('cross_cable_connection'):
        return None
    if 'terminal_point' in drop:
        hits = [frame for frame in frames if frame['id'] in drop['frame_ids']]
        return hits[0] if len(hits) == 1 else None
    return point_frame(drop, frames)[0]

def point_frame(drop,frames):
    pts=[drop['a'],drop['b']]
    hits=[]
    for f in frames:
        x0,x1,y0,y1=f['box']
        # 落线端点贴近该框边界
        score=999
        for x,y in pts:
            score=min(score,abs(x-x0),abs(x-x1),abs(y-y0),abs(y-y1))
        if score<=3.0:hits.append((score,f))
    if not hits:return None,[]
    hits.sort(key=lambda z:z[0]); return hits[0][1], [f['id'] for _,f in hits]

def terminal_grid_edges(items, model, *, padding=4):
    y = sum(t['num_y'] for t in items) / len(items)
    xmin, xmax = items[0]['x'] - padding, items[-1]['x'] + padding
    edges = set()
    for a, b in model.segments:
        if abs(a[0] - b[0]) > .8:
            continue
        x = (a[0] + b[0]) / 2
        lo, hi = sorted((a[1], b[1]))
        if xmin <= x <= xmax and lo - 1 <= y <= hi + 1:
            edges.add(round(x, 2))
    return sorted(edges)


def terminal_intervals(items, edges):
    cells = []
    for left, right in zip(edges, edges[1:]):
        entries = [t for t in items if left < t['x'] < right]
        if len(entries) == 1:
            cells.append((left, right, entries[0]))
    return cells


def terminal_in_unique_cell(by_code, x, model, *, extend_edges=False):
    if model is None:
        return None, [], None
    matches = []
    for items in by_code.values():
        items = sorted(items, key=lambda terminal: terminal['x'])
        steps = [right['x'] - left['x'] for left, right in zip(items, items[1:])
                 if right['num'] == left['num'] + 1 and right['x'] > left['x']]
        # 端子号文字可能靠近远侧格线。用同排实测间距覆盖首尾两格。
        padding = max(4, median(steps) * 1.1) if extend_edges and steps else 4
        edges = terminal_grid_edges(items, model, padding=padding)
        cells = terminal_intervals(items, edges)
        nearby_edges = [edge for edge in edges if abs(x - edge) <= .4]
        if nearby_edges:
            if len(nearby_edges) != 1:
                continue
            edge = nearby_edges[0]
            adjacent = [t for left, right, t in cells if left == edge or right == edge]
            if len(adjacent) == 2:
                matches.append((min(adjacent, key=lambda t: t['num']), adjacent, abs(x - edge)))
        else:
            matches.extend((t, [t], 0.0) for left, right, t in cells if left < x < right)
    return matches[0] if len(matches) == 1 else (None, [match[0] for match in matches], None)


def code_for(terminals, frame, x, model=None, *, require_cell=False, extend_edges=False):
    x0,x1,y0,y1=frame['box']
    cand=[t for t in terminals if x0-3<=t['x']<=x1+3 and y0-5<=t['num_y']<=y1+5]
    if not cand:return None,[],None
    by_code={}
    for t in cand: by_code.setdefault(t['code'],[]).append(t)
    if require_cell:
        return terminal_in_unique_cell(by_code, x, model, extend_edges=extend_edges)
    # 优先按端子排格线定位。格线命中时归左侧、数值较小的单元格。
    if model is not None:
        for code,items in by_code.items():
            items=sorted(items,key=lambda t:t['x'])
            edges=terminal_grid_edges(items,model)
            if len(edges)<2: continue
            for e in edges:
                if abs(x-e)<=.4:
                    near_items=sorted((t for t in items if abs(t['x']-x)<=3.5), key=lambda t:t['num'])
                    if near_items: return near_items[0],items,abs(x-e)
            intervals=terminal_intervals(items,edges)
            if not intervals: continue
            tol=.35
            for j,e in enumerate(edges):
                if abs(x-e)<=tol:
                    left_intervals=[q for q in intervals if q[1] <= e+tol]
                    if left_intervals: return left_intervals[-1][2],items,abs(x-e)
                    return intervals[0][2],items,abs(x-e)
            for left,right,t in intervals:
                if left<x<right: return t,items,0.0
    # 原有直线识别在没有可用格线时只返回唯一最近候选。
    dist=sorted(((abs(t['x']-x),t) for t in cand), key=lambda z:z[0])
    best=dist[0][0]; near=[t for d,t in dist if d<=best+1.5]
    if best>3.5:return None,near,best
    uniq=[];seen=set()
    for t in near:
        k=(t['code'],t['num'])
        if k not in seen:seen.add(k);uniq.append(t)
    return (uniq[0] if len(uniq)==1 else None),uniq,best

def main():
 ap=argparse.ArgumentParser();ap.add_argument('--graph',required=True);ap.add_argument('--frames',required=True);ap.add_argument('--terminals',required=True);ap.add_argument('--dxf');ap.add_argument('--out',required=True);a=ap.parse_args()
 graph=json.load(open(a.graph,encoding='utf-8')); frames=json.load(open(a.frames,encoding='utf-8'))['frames']; terms=json.load(open(a.terminals,encoding='utf-8'))['structure']['terminals']; model=load(a.dxf) if a.dxf else None
 # 仅保留端子排代号和数字端子，不把回路号文字当作端子号
 terms=[t for t in terms if isinstance(t.get('num'),int)]
 rows=[]; warnings=[]; duplicate_terminal_rows=[]
 for cable in graph['cables']:
  seen=set()
  for i,drop in enumerate(cable['drops'],1):
   frame=terminal_frame(drop,frames)
   row={'cable_id':cable['id'],'spec':cable['spec'],'dest':cable['dest'],'drop_index':i,
        'drop':{'a':drop['a'],'b':drop['b']},'frame':frame['id'] if frame else None,
        'terminal_code':None,'terminal_num':None,'terminal':None,'loop':None,'internal_wire':None,
        'status':'drop_unresolved','warnings':[]}
   terminal_point=drop.get('terminal_point')
   if terminal_point is not None:
    row['drop']['terminal_point']=terminal_point
    row['drop']['terminal_path_segments']=drop['terminal_path_segments']
   if not frame:
    other_cable=drop.get('cross_cable_connection')
    if other_cable:
     row['status']='cross_cable_connection'
     x,y=drop['a']
     row['warnings'].append(f'落线端接到另一根电缆 {other_cable} 的主干（X={x:.2f}，Y={y:.2f}），端子号留空')
    else:
     row['warnings'].append('落线未落入已识别的大框边界')
    warnings.append(row.copy());rows.append(row);continue
   x=terminal_point[0] if terminal_point is not None else (drop['a'][0]+drop['b'][0])/2
   t,near,best=code_for(terms,frame,x,model,require_cell=terminal_point is not None)
   if t is None:
    row['warnings'].append('落线无法唯一对应端子格')
    if near: row['warnings'].append('候选端子:'+','.join(f"{z['code']}:{z['num']}" for z in near))
   else:
    row['terminal_code']=t['code'];row['terminal_num']=t['num'];row['terminal']=f"{t['code']}:{t['num']}"
    row['loop']=t.get('loop');row['internal_wire']=t.get('func');row['status']='ok'
    if row['terminal'] in seen:
     row['warnings'].append('duplicate_terminal_in_cable')
     duplicate_terminal_rows.append({'cable_id':cable['id'],'terminal':row['terminal'],'drop_index':i})
    seen.add(row['terminal'])
   rows.append(row)
  if not cable['drops']:
   rows.append({'cable_id':cable['id'],'spec':cable['spec'],'dest':cable['dest'],'drop_index':None,
                'drop':None,'frame':None,'terminal_code':None,'terminal_num':None,'terminal':None,
                'loop':None,'internal_wire':None,'status':'no_drop','warnings':['未识别到落线']})
 out={'drawing':graph['drawing'],'frames':frames,'rows':rows,
      'summary':{'cables':len(graph['cables']),'drop_rows':len(rows),'resolved_terminals':sum(r['terminal'] is not None for r in rows),'unresolved_rows':sum(r['terminal'] is None for r in rows),'trunk_conflicts':graph.get('summary',{}).get('conflicts',0),'duplicate_terminals':len(duplicate_terminal_rows)},
      'duplicate_terminals':duplicate_terminal_rows,
      'warnings':warnings}
 Path(a.out).write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps(out,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
