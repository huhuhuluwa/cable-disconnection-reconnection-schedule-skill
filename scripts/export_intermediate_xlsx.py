#!/usr/bin/env python3
"""按照核准的五表格式导出单图电缆清册。"""

import argparse
from collections import defaultdict
import json
from pathlib import Path
import re

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


SHEETS = (
    ('大框识别', ['大框编号', '边界(x0,x1,y0,y1)', '数字数量', '上边覆盖率', '下边覆盖率', '候选评分'],
     [12, 34, 12, 12, 12, 12]),
    ('端子排代号候选', ['大框', '端子排代号候选', '连续序号段', '代号坐标X', '代号坐标Y'],
     [12, 12, 12, 12, 12]),
    ('主干落线', ['电缆编号', '规格', '去向', '主干状态', '主干线段数', '识别落线数', '涉及大框'],
     [12, 12, 17, 12, 12, 12, 12]),
    ('逐芯台账', ['电缆编号', '规格', '去向', '落线序号', '大框', '端子号', '回路号', '状态', '问题'],
     [12, 12, 17, 12, 12, 12, 12, 17, 30]),
    ('问题记录', ['电缆编号', '落线序号', '问题类型', '说明'], [12, 12, 17, 30]),
)


def write_sheet(sheet, headers, widths, rows, *, filter_rows=True):
    sheet.append(headers)
    for row in rows:
        sheet.append(row)

    alignment = Alignment(vertical='top', wrap_text=True)
    body_font = Font(name='宋体', size=11)
    header_font = Font(name='宋体', size=11, bold=True)
    header_fill = PatternFill('solid', fgColor='D9EAF7')
    for cell in sheet[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = alignment
    for row in sheet.iter_rows(min_row=2, max_row=sheet.max_row):
        for cell in row:
            if cell.data_type == 'f':
                # Values read from CAD are literal text, including terminal tags starting with "=".
                cell.data_type = 's'
            cell.font = body_font
            cell.alignment = alignment
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width

    sheet.freeze_panes = 'A2'
    if filter_rows:
        sheet.auto_filter.ref = sheet.dimensions


def export_rows(tables, out):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for name, headers, widths in SHEETS:
        write_sheet(workbook.create_sheet(name), headers, widths, tables[name],
                    filter_rows=name != '逐芯台账')
    out.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(out)
    print(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--frames', type=Path)
    parser.add_argument('--graph', type=Path)
    parser.add_argument('--ledger', type=Path)
    parser.add_argument('--rows', type=Path, help='已识别的五表行数据，例如 GIS 汇控柜输出。')
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--panel', help='大框显示前缀，例如 A。省略则保留识别编号。')
    args = parser.parse_args()

    legacy_inputs = (args.frames, args.graph, args.ledger)
    if args.rows:
        if any(legacy_inputs) or args.panel:
            parser.error('--rows 已含完整工作表和大框编号，请单独使用。')
        export_rows(json.loads(args.rows.read_text(encoding='utf-8')), args.out)
        return
    if not all(legacy_inputs):
        parser.error('请提供 --rows，或同时提供 --frames、--graph、--ledger。')

    frames = json.loads(args.frames.read_text(encoding='utf-8'))
    graph = json.loads(args.graph.read_text(encoding='utf-8'))
    ledger = json.loads(args.ledger.read_text(encoding='utf-8'))
    frame_names = {}
    if args.panel:
        for frame in frames['frames']:
            suffix = re.search(r'[0-9]+$', frame['id'])
            if suffix:
                frame_names[frame['id']] = args.panel + suffix.group()

    frame_rows = [
        [
            frame_names.get(frame['id'], frame['id']),
            '[' + ', '.join(f'{coordinate:.1f}' for coordinate in frame['box']) + ']',
            frame['numeric_count'], frame['top_coverage'], frame['bottom_coverage'], frame['score'],
        ]
        for frame in frames['frames']
    ]
    strip_rows = [
        [
            frame_names.get(group['frame'], group['frame']), strip['code'],
            '-'.join(strip['number_run']), strip['x'], strip['y'],
        ]
        for group in frames.get('terminal_strip_candidates', [])
        for strip in group['strips']
    ]

    cable_frames = defaultdict(set)
    core_rows = []
    problems = []
    for row in ledger['rows']:
        cable_id = row['cable_id']
        drop_index = row['drop_index']
        frame = frame_names.get(row['frame'], row['frame'])
        if frame:
            cable_frames[cable_id].add(frame)
        warning = '；'.join(row['warnings'])
        core_rows.append([
            cable_id, row['spec'], row['dest'], drop_index, frame, row['terminal'],
            row['loop'], row['status'], warning or None,
        ])
        if warning:
            problem_type = '落线误接其他电缆主干' if row['status'] == 'cross_cable_connection' else row['status']
            problems.append([cable_id, drop_index, problem_type, warning])
        if row['terminal'] and row['loop'] in (None, ''):
            problems.append([cable_id, drop_index, '回路号待核', f"{row['terminal']} 的回路号未读取"])

    trunk_rows = []
    for cable in graph['cables']:
        cable_id = cable['id']
        count = len(cable['drops'])
        trunk_rows.append([
            cable_id, cable['spec'], cable['dest'], cable['status'], len(cable['trunk']), count,
            '、'.join(sorted(cable_frames[cable_id])) or None,
        ])
        if cable['status'] != 'ok':
            problems.append([cable_id, None, '主干识别失败', cable['status']])
        expected = cable.get('expected_used_cores')
        if expected is not None and count != expected:
            problems.append([cable_id, None, '芯数差异', f'图纸落线 {count} 条，规格计算 {expected} 芯'])

    for field, problem in (
        ('trunk_conflicts', '主干归属冲突'),
        ('trunk_crosses_frame', '主干穿过大框'),
        ('unassigned_drops', '落线待核'),
    ):
        for detail in graph.get(field, []):
            problems.append([None, None, problem, json.dumps(detail, ensure_ascii=False)])

    rows = (frame_rows, strip_rows, trunk_rows, core_rows, problems)
    export_rows({sheet[0]: data for sheet, data in zip(SHEETS, rows, strict=True)}, args.out)


if __name__ == '__main__':
    main()
