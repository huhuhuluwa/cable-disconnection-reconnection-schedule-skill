#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""识别端子排大框。大框只用于框内/框外，不负责端子排编号。"""
from __future__ import annotations
import argparse, json, math, re
from pathlib import Path
from dwg_model import load

NUM_RE = re.compile(r"\d{1,3}$")
CODE_RE = re.compile(r"^(?=.*[A-Za-z])[A-Za-z0-9]{1,4}$")

def _segments(model):
    hs=[]
    for a,b in model.segments:
        if abs(a[1]-b[1]) <= .8 and abs(a[0]-b[0]) >= 20:
            hs.append((float(a[1]), min(float(a[0]),float(b[0])), max(float(a[0]),float(b[0]))))
    return hs

def _cluster_hlines(lines, tol=1.2):
    lines=sorted(lines)
    out=[]
    for y,x0,x1 in lines:
        if out and abs(out[-1]['y']-y)<=tol:
            out[-1]['ys'].append(y)
            out[-1]['intervals'].append((x0,x1))
            out[-1]['y']=sum(out[-1]['ys'])/len(out[-1]['ys'])
        else:
            out.append({'y':y,'ys':[y],'intervals':[(x0,x1)]})
    return out

def _union(intervals, gap=12.0):
    spans=sorted(intervals)
    out=[]
    for a,b in spans:
        if not out or a>out[-1][1]+gap:
            out.append([a,b])
        else:
            out[-1][1]=max(out[-1][1],b)
    return out

def _coverage(intervals,x0,x1):
    if x1<=x0:return 0.0
    total=0.0
    for a,b in _union(intervals,gap=2.0):
        total += max(0.0,min(b,x1)-max(a,x0))
    return min(1.0,total/(x1-x0))

def _vertical_support(model,x,y0,y1,tol=2.0):
    length=0.0
    for a,b in model.segments:
        if abs(a[0]-b[0])<=.8 and abs(a[0]-x)<=tol:
            lo=max(y0,min(a[1],b[1])); hi=min(y1,max(a[1],b[1]))
            if hi>lo:length=max(length,hi-lo)
    return length/max(1.0,y1-y0)

def _numeric_texts(model,x0,x1,y0,y1):
    return [t for t in model.texts if x0-2<=t['x']<=x1+2 and y0-2<=t['y']<=y1+2
            and t['rot']%180==90 and NUM_RE.fullmatch(t['text'].strip())]

def _candidate(model,top,bottom):
    # bridge short gaps between adjacent terminal-strip rectangles to get one row-level big frame
    top_spans=_union(top['intervals']); bot_spans=_union(bottom['intervals'])
    if not top_spans or not bot_spans:return None
    x0=min(top_spans[0][0],bot_spans[0][0]); x1=max(top_spans[-1][1],bot_spans[-1][1])
    if x1-x0<120:return None
    y0=bottom['y']; y1=top['y']
    if not 25<=y1-y0<=80:return None
    ct=_coverage(top['intervals'],x0,x1); cb=_coverage(bottom['intervals'],x0,x1)
    nums=_numeric_texts(model,x0,x1,y0,y1)
    if len(nums)<8 or min(ct,cb)<.55:return None
    edge=_vertical_support(model,x0,y0,y1)+_vertical_support(model,x1,y0,y1)
    score=40*(ct+cb)/2 + 10*math.log1p(len(nums)) + 10*min(edge/2,1)
    return {'box':[round(x0,1),round(x1,1),round(y0,1),round(y1,1)],
            'score':round(score,2),'top_y':round(top['y'],1),'bottom_y':round(bottom['y'],1),
            'numeric_count':len(nums),'top_coverage':round(ct,3),'bottom_coverage':round(cb,3)}

def detect(model, expected=None):
    levels=_cluster_hlines(_segments(model))
    cands=[]
    for i,top in enumerate(levels):
        for bottom in levels[:i]:
            c=_candidate(model,top,bottom)
            if c:cands.append(c)
    cands.sort(key=lambda c:(-c['score'],-c['numeric_count']))
    picked=[]
    for c in cands:
        x0,x1,y0,y1=c['box']
        # one row-level frame per vertical band
        if any(max(0,min(y1,p['box'][3])-max(y0,p['box'][2])) > .35*min(y1-y0,p['box'][3]-p['box'][2]) for p in picked):
            continue
        picked.append(c)
        if expected and len(picked)>=expected:break
    picked.sort(key=lambda c:-c['box'][2])
    # 行级大框必须使用该行的实际外边界，不能被内部横线或内部竖线截短。
    for c in picked:
        x0,x1,y0,y1=c['box']
        vs=[]
        for a,b in model.segments:
            if abs(a[0]-b[0])<=.8 and abs(a[1]-b[1])>=20:
                xx=float(a[0]); lo,hi=sorted((float(a[1]),float(b[1])))
                overlap=max(0,min(hi,y1)-max(lo,y0))
                if overlap>=.75*(y1-y0): vs.append((xx,lo,hi,overlap))
        # 上下边沿用通过表格覆盖率筛选的横线，避免扩张到电缆主干。
        edge_vs=[v[0] for v in vs if v[0]>=x0-12 and v[0]<=x1+12]
        if edge_vs:
            x0=min(edge_vs); x1=max(edge_vs)
        c['box']=[round(x0,1),round(x1,1),round(y0,1),round(y1,1)]
    for i,c in enumerate(picked,1):c['id']=f'B{i}'
    return picked,cands

def strip_candidates(model, frame):
    x0,x1,y0,y1=frame['box']
    nums=[t for t in model.texts if x0-3<=t['x']<=x1+3 and y0-3<=t['y']<=y1+3
          and t['rot']%180==90 and NUM_RE.fullmatch(t['text'].strip())]
    rows=[]
    for t in sorted(nums,key=lambda z:-z['y']):
        if rows and abs(rows[-1]['y']-t['y'])<=2.0: rows[-1]['items'].append(t)
        else: rows.append({'y':t['y'],'items':[t]})
    runs=[]
    for row in rows:
        items=sorted(row['items'],key=lambda z:z['x'])
        cur=[]
        for t in items:
            if cur and (t['x']-cur[-1]['x'] > 8.0
                        or int(t['text']) != int(cur[-1]['text']) + 1):
                runs.append(cur); cur=[]
            cur.append(t)
        if cur:runs.append(cur)
    out=[]
    for run in runs:
        if len(run) < 3:
            continue
        start=run[0]['x']
        ry=sum(t['y'] for t in run)/len(run)
        for t in model.texts:
            s=t['text'].strip()
            if not (x0-8<=t['x']<=x1+8 and y0-8<=t['y']<=y1+8):continue
            if t['rot']%180!=90 or not CODE_RE.fullmatch(s) or s.isdigit():continue
            if abs(t['y']-ry)>25 or not 0 < start - t['x'] <= 18:continue
            out.append({'code':s,'x':round(t['x'],1),'y':round(t['y'],1),
                        'number_run':[run[0]['text'],run[-1]['text']],
                        '_rank':(not t.get('centered', False), abs(t['y']-ry), start-t['x']),
                        '_run_start':start})
    # 优先采用同类图纸中的居中代号文字，再比较相对序号行的位置。
    best={}
    for x in out:
        k=(x['_run_start'], tuple(x['number_run']))
        old=best.get(k)
        if old is None or x['_rank'] < old['_rank']: best[k]=x
    uniq=[]
    for x in sorted(best.values(),key=lambda z:(z['x'],z['y'])):
        x.pop('_rank')
        x.pop('_run_start')
        if x not in uniq:
            uniq.append(x)
    return uniq

def main():
    ap=argparse.ArgumentParser();ap.add_argument('dxf');ap.add_argument('--expected',type=int,default=None);ap.add_argument('--out',required=True)
    a=ap.parse_args();m=load(a.dxf);frames,cands=detect(m,a.expected)
    data={'drawing':str(Path(a.dxf).name),'expected_frames':a.expected,'frames':frames,
          'terminal_strip_candidates':[{'frame':f['id'],'strips':strip_candidates(m,f)} for f in frames],
          'candidate_count':len(cands)}
    Path(a.out).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(data,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
