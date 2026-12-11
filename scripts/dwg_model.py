# -*- coding: utf-8 -*-
"""统一读图：把 DXF 压成「文字 / 线段 / 块 / 圆点」四类，供各类取芯策略共用。

用法：
    from dwg_model import load
    m = load('x.dxf')
    m.texts      # [{x, y, rot, text}]
    m.segments   # [(a, b)]  a/b=(x,y)
    m.hlines    # [(y, x0, x1)]
    m.vlines    # [(x, y0, y1)]
    m.marks     # [{kind, cx, cy, face, w, h}]  三角/圆圈等小记号
    m.block(i)  # 第 i 个 INSERT 的 {'name','x','y','scale','attribs'}
"""
import re

import ezdxf

MPLUS = re.compile(r'\\M\+5([0-9A-Fa-f]{4})')


def _decode(s):
    """将 GBK 大字体转义解码，保留无法识别的原始标注。"""
    if not s:
        return ''

    def replace(match):
        try:
            return bytes.fromhex(match[1]).decode('gbk')
        except UnicodeDecodeError:
            return match[0]

    return MPLUS.sub(replace, str(s))


class Model:
    def __init__(self):
        self.texts = []
        self.segments = []
        self.inserts = []
        self.circles = []
        self.polylines = []      # [{pts, closed}] 原始多段线（用于识别缆主干）
        self.cable_direction_attributes = []

    # --- 派生视图 ---
    @property
    def hlines(self):
        return [(y, min(a[0], b[0]), max(a[0], b[0]))
                for (a, b) in self.segments if abs(a[1] - b[1]) < 0.6 and abs(a[0] - b[0]) > 0.5
                for y in (a[1],)]

    @property
    def vlines(self):
        return [(x, min(a[1], b[1]), max(a[1], b[1]))
                for (a, b) in self.segments if abs(a[0] - b[0]) < 0.6 and abs(a[1] - b[1]) > 0.5
                for x in (a[0],)]

    def block(self, i):
        return self.inserts[i]


def load(path):
    doc = ezdxf.readfile(path)
    m = Model()
    m.path = path
    for e in doc.modelspace():
        t = e.dxftype()
        if t in ('TEXT', 'MTEXT'):
            s = _decode(e.dxf.text if t == 'TEXT' else e.text).strip()
            if s:
                m.texts.append({'x': e.dxf.insert.x, 'y': e.dxf.insert.y,
                                'rot': round(e.dxf.rotation or 0), 'text': s,
                                'centered': t == 'TEXT' and e.dxf.halign == 1})
        elif t == 'ATTDEF' and not e.is_invisible:
            if e.dxf.prompt.strip().upper() == 'DIRECTION OF CABLE':
                value = _decode(e.dxf.text or e.dxf.tag).strip()
                if value:
                    m.cable_direction_attributes.append({
                        'x': e.dxf.insert.x, 'y': e.dxf.insert.y,
                        'rot': e.dxf.rotation, 'height': e.dxf.height,
                        'text': value, 'handle': e.dxf.handle,
                    })
        elif t == 'INSERT':
            attrs = {a.dxf.tag: _decode(a.dxf.text or '').strip() for a in e.attribs}
            attribute_texts = []
            m.inserts.append({'name': e.dxf.name, 'x': e.dxf.insert.x, 'y': e.dxf.insert.y,
                              'scale': e.dxf.xscale or 1.0, 'attribs': attrs,
                              'attribute_texts': attribute_texts})
            for a in e.attribs:
                s = _decode(a.dxf.text or '').strip()
                if s:
                    m.texts.append({'x': a.dxf.insert.x, 'y': a.dxf.insert.y, 'rot': 0, 'text': s})
                    if not a.is_invisible:
                        attribute_texts.append(dict(m.texts[-1], rot=a.dxf.rotation))
        elif t == 'CIRCLE':
            m.circles.append({'x': e.dxf.center.x, 'y': e.dxf.center.y, 'r': e.dxf.radius})
        elif t in ('LINE', 'LWPOLYLINE'):
            pts = ([(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)]
                   if t == 'LINE' else [(p[0], p[1]) for p in e.get_points()])
            if t == 'LWPOLYLINE':
                m.polylines.append({'pts': pts, 'closed': bool(e.closed)})
            for a, b in zip(pts, pts[1:]):
                if abs(a[0] - b[0]) > 0.05 or abs(a[1] - b[1]) > 0.05:
                    m.segments.append((a, b))
    return m


def cluster_rows(texts, tol=1.5):
    """按 y 聚成行：返回 [{y, items:[(x, text)]}]，自上而下。"""
    rows = []
    for t in sorted(texts, key=lambda z: -z['y']):
        if rows and abs(rows[-1]['y'] - t['y']) <= tol:
            rows[-1]['items'].append((t['x'], t['text']))
        else:
            rows.append({'y': t['y'], 'items': [(t['x'], t['text'])]})
    for r in rows:
        r['items'].sort()
    return rows
