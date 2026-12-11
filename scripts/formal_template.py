"""把正式清单写进用户的双层表头模板，保留模板版式。"""
from copy import copy
from dataclasses import dataclass
from pathlib import Path
import tempfile
import unicodedata

from openpyxl import load_workbook
from export_intermediate_xlsx import write_sheet


TOP = ("序号", "本侧电缆编号", "芯数")
BOTTOM = ("端子排号", "回路编号", "对侧屏位", "端子排号")
GROUP_COLUMNS = (1, 2, 3, 6, 8)


@dataclass
class Body:
    sheet: object
    start: int
    end: int
    runs: list
    group_columns: tuple
    check_merges: list


def header_value(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split())


def body_layout(workbook, sheet_name=None, data_end=None):
    sheets = [workbook[sheet_name]] if sheet_name else workbook.worksheets
    matches = []
    for sheet in sheets:
        for row in range(1, min(40, sheet.max_row)):
            top = tuple(header_value(sheet.cell(row, col).value) for col in (1, 2, 3))
            bottom = tuple(header_value(sheet.cell(row + 1, col).value) for col in (4, 5, 6, 7))
            if top == TOP and bottom == BOTTOM:
                matches.append((sheet, row + 2))
    if len(matches) != 1:
        raise ValueError("模板中须能唯一定位正式清单双层表头。多张适用表时请指定 sheet。")
    sheet, start = matches[0]
    if data_end is not None and (type(data_end) is not int or data_end < start):
        raise ValueError("data_end 必须是模板数据区的最后一行。")

    sample_starts = [
        row for row in range(start, min(data_end or sheet.max_row, sheet.max_row) + 1)
        if sheet.cell(row, 2).value is not None and str(sheet.cell(row, 1).value).strip().isdigit()
    ]
    vertical = [
        span for span in sheet.merged_cells.ranges if span.min_row >= start
        and span.min_col == span.max_col and span.min_col in GROUP_COLUMNS
    ]
    group_end = {}
    for span in vertical:
        group_end[span.min_row] = max(group_end.get(span.min_row, 0), span.max_row)
    runs = []
    for i, row in enumerate(sample_starts):
        if i + 1 < len(sample_starts):
            end = sample_starts[i + 1] - 1
        else:
            end = group_end.get(row, row)
            # 有些模板只在首行填写编号，末段没有纵向合并。
            while end < min(data_end or sheet.max_row, sheet.max_row) and any(
                sheet.cell(end + 1, col).value is not None for col in (4, 5, 7)
            ) and all(sheet.cell(end + 1, col).value is None for col in (1, 2)):
                end += 1
        runs.append((row, end))
    styled_end = data_end or (runs[-1][1] if runs else sheet.max_row)
    end = max(start - 1, styled_end)
    body_merges = [
        span for span in sheet.merged_cells.ranges
        if span.max_row >= start and span.min_row <= end and span.min_col <= 9
    ]
    for span in body_merges:
        if (span.min_row < start or span.max_row > end
                or span.min_col != span.max_col or span.min_col not in (*GROUP_COLUMNS, 9)):
            raise ValueError(f"模板数据区存在无法按电缆重组的合并单元格 {span}，请核对数据区范围。")
    group_columns = tuple(sorted({span.min_col for span in body_merges if span.min_col != 9})) or GROUP_COLUMNS
    check_merges = [str(span) for span in body_merges if span.min_col == 9]
    return Body(sheet, start, end, runs, group_columns, check_merges)


def literal(cell, value):
    cell.value = value
    if isinstance(value, str):
        # CAD 端子号允许以等号开头，Excel 必须按文本保存。
        cell.data_type = "s"


def export_template(template, output, groups, *, sheet_name=None, data_end=None, title_cells=None, issues=None):
    if template.resolve() == output.resolve():
        raise ValueError("输出文件必须和原模板使用不同路径。")
    if template.suffix.lower() != ".xlsx" or output.suffix.lower() != ".xlsx":
        raise ValueError("正式清单和模板使用 .xlsx 格式。")
    workbook = load_workbook(template)
    try:
        body = body_layout(workbook, sheet_name, data_end)
        sheet, start, end = body.sheet, body.start, body.end
        written_end = start + sum(map(len, groups)) - 1
        footer = any(cell.value is not None and cell.row > end and cell.column <= 9
                     for row in sheet.iter_rows(min_row=end + 1, max_col=9) for cell in row)
        if footer and written_end > end:
            raise ValueError("模板数据区容量不足。请在模板尾注上方补足数据行并指定 data_end。")

        designs = {}
        for first, last in body.runs or [(start, max(start, end))]:
            length = last - first + 1
            if length not in designs:
                designs[length] = [
                    ([copy(sheet.cell(row, col)._style) for col in range(1, 10)],
                     sheet.row_dimensions[row].height)
                    for row in range(first, last + 1)
                ]
        fallback = max(designs.values(), key=len)
        for span in list(sheet.merged_cells.ranges):
            if start <= span.min_row <= span.max_row <= end and span.min_col <= 9:
                sheet.unmerge_cells(str(span))
        for row in range(start, end + 1):
            for col in range(1, 10):
                cell = sheet.cell(row, col)
                cell.value = None
                cell.comment = None
                cell.hyperlink = None
                if row > written_end and not footer:
                    cell._style = None

        row = start
        for group in groups:
            exact = designs.get(len(group))
            for i, values in enumerate(group):
                if exact:
                    style, height = exact[i]
                else:
                    prototype = 0 if i == 0 else -1 if i == len(group) - 1 else min(1, len(fallback) - 1)
                    style, height = fallback[prototype]
                for col, value in enumerate(values, 1):
                    cell = sheet.cell(row + i, col)
                    cell._style = copy(style[col - 1])
                    literal(cell, value)
                sheet.row_dimensions[row + i].height = height
            if len(group) > 1:
                for col in body.group_columns:
                    sheet.merge_cells(start_row=row, end_row=row + len(group) - 1,
                                      start_column=col, end_column=col)
            row += len(group)
        if [last - first + 1 for first, last in body.runs] == [len(group) for group in groups]:
            for merge in body.check_merges:
                sheet.merge_cells(merge)

        for address, value in (title_cells or {}).items():
            cell = sheet[address]
            if cell.row >= start - 2:
                raise ValueError(f"标题单元格 {address} 必须位于双层表头上方。")
            literal(cell, value)

        if issues:
            headers = ["电缆", "落线序号", "本侧端子", "回路编号", "类型", "图纸", "说明"]
            notes = workbook.create_sheet("问题记录")
            issues = sorted(issues, key=lambda entry: not entry.get("电缆"))
            write_sheet(notes, headers, [15, 12, 19, 16, 21, 25, 68],
                        [[entry.get(k) for k in headers] for entry in issues])
            for i, entry in enumerate(issues, 2):
                width = sum(2 if unicodedata.east_asian_width(char) in "WF" else 1
                            for char in entry["说明"])
                notes.row_dimensions[i].height = 17 * ((max(1, width) - 1) // 60 + 1)

        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".xlsx", delete=False) as staged:
            staged_path = Path(staged.name)
        try:
            workbook.save(staged_path)
            staged_path.replace(output)
        finally:
            staged_path.unlink(missing_ok=True)
    finally:
        workbook.close()
