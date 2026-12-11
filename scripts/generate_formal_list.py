#!/usr/bin/env python3
"""由本侧图及可用对侧图生成用户模板中的正式拆搭接清单。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import argparse
import json
import math
from pathlib import Path
import re
import tempfile
import unicodedata

from detect_big_frames import detect
from dwg_model import load
from build_intermediate_ledger import code_for
from extract_cable_graph import (
    CONTACT_TOLERANCE, FRAME_TOLERANCE, drawing_information, graph_segments,
    identify_routes, inside, parse_cables, strict_drop_records, triangle_drop_candidates,
)
from formal_template import export_template
from cad_conversion import dwg_to_dxf
from recognize_fault_recorder import recognize as fault_recorder
from recognize_gis import recognize as gis
from recognize_meter import recognize as meter
from recognize_switchgear_table import recognize as switchgear
from test_drawings import classify


SPEC = re.compile(r"(\d+)X(\d+(?:\.\d+)?)(?:\((\d+)\))?")
RECOGNIZERS = {"gis": gis, "switchgear": switchgear, "fault_recorder": fault_recorder, "meter": meter}
VERIFIED_STATUS = {"ok", "已定位", "同图坐标复核"}


def normalized(value):
    return "".join(unicodedata.normalize("NFKC", str(value or "")).split()).upper()


def name_key(value):
    return normalized(value).removeprefix("至").removeprefix("到")


def spec_key(value):
    return normalized(value).translate(str.maketrans({"×": "X", "*": "X"}))


def specs_conflict(left, right):
    a, b = SPEC.fullmatch(spec_key(left)), SPEC.fullmatch(spec_key(right))
    if a and b:
        return (int(a[1]), float(a[2])) != (int(b[1]), float(b[2])) or (
            a[3] is not None and b[3] is not None and int(a[3]) != int(b[3])
        )
    return spec_key(left) != spec_key(right)


@dataclass
class Core:
    index: int | None
    terminal: str | None
    loop: str | None
    problem: str | None


@dataclass
class Cable:
    label: str | None
    spec: str | None
    destination: str | None
    cores: list = field(default_factory=list)
    ambiguous: bool = False


@dataclass
class Drawing:
    name: str
    aliases: set
    source: Path
    cables: list = field(default_factory=list)
    error: str | None = None


def issue(kind, drawing, cable, detail, core=None):
    entry = {"类型": kind, "图纸": drawing.name, "电缆": cable, "说明": detail}
    if core is not None:
        entry["落线序号"] = core.index
        entry["本侧端子"] = core.terminal
        entry["回路编号"] = core.loop
    return entry


def json_file(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def checked_tolerance(value, name):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} 必须是有限正数。")
    return value


def horizontal_rows(path, config, base_dir):
    """常规横排从同图的端子数据取值，正式入口要求格线能唯一定位。"""
    model = load(path)
    data = json_file(base_dir / config["frames"]) if config.get("frames") else {}
    frames = data.get("frames") if data else detect(model)[0]
    if not frames:
        raise ValueError("未检出可用大框，请按本图确认外框。")
    terms = json_file(base_dir / config["terminals"])["structure"]["terminals"]
    terms = [t for t in terms if type(t.get("num")) is int]
    settings = data.get("geometry", {})
    close = checked_tolerance(config.get("contact_tolerance", settings.get("contact_tolerance", CONTACT_TOLERANCE)),
                              "contact_tolerance")
    boundary = checked_tolerance(settings.get("frame_tolerance", FRAME_TOLERANCE), "frame_tolerance")
    segments = graph_segments(model, frames)
    title, page = drawing_information(model, segments, frames)
    cables = [
        c for c in parse_cables(model) if not title or not inside((c["label"]["x"], c["label"]["y"]), [title])
    ]
    marks = triangle_drop_candidates(model)
    drops = strict_drop_records(model, frames, frame_tolerance=boundary, candidates=marks)
    conflicts, unassigned, _ = identify_routes(
        cables, segments, frames, drops, title, page, contact_tolerance=close, triangle_candidates=marks,
    )
    by_frame = {f["id"]: f for f in frames}
    result = []
    for cable in cables:
        for i, drop in enumerate(cable["drops"], 1):
            x, y = drop.get("terminal_point", drop["a"])
            hits = drop["frame_ids"]
            frame = by_frame[hits[0]] if len(hits) == 1 else None
            terminal, _, _ = code_for(
                terms, frame, x, model, require_cell=True, extend_edges=True,
            ) if frame else (None, [], None)
            term_id = f"{terminal['code']}:{terminal['num']}" if terminal else None
            loop = terminal.get("loop") if terminal else None
            problem = None if terminal else f"落点 ({x:.3f}, {y:.3f}) 未唯一进入端子格。"
            result.append([cable["id"], cable["spec"], cable["dest"], i, hits[0] if frame else None,
                           term_id, loop, "ok" if terminal else "terminal_unresolved", problem])
    return {
        "主干落线": [[c["id"], c["spec"], c["dest"], c["status"]] for c in cables],
        "逐芯台账": result,
        "问题记录": (
            [[None, None, "主干归属冲突", str(item)] for item in conflicts]
            + [[None, None, "落线归属待核", str(item)] for item in unassigned]
        ),
    }


def recognize(path, config, base_dir):
    if config.get("terminals"):
        return horizontal_rows(path, config, base_dir)
    layout = config.get("layout", "auto")
    if layout == "auto":
        _, label, method = classify(load(path), config["name"])
        if method is None:
            raise ValueError("常规端子排需要本图端子格数据，或传入按图复核的识别结果。")
        if "contact_tolerance" in config:
            raise ValueError(f"设置 {label} 的接点容差时，请同时指定 layout。")
        return method(path)
    if layout not in RECOGNIZERS:
        raise ValueError(f"未知识别布局 {layout}。")
    args = []
    if "contact_tolerance" in config:
        if layout == "meter":
            raise ValueError("横排 B 电度表规则使用已验证的默认接点容差。")
        args.append(checked_tolerance(config["contact_tolerance"], "contact_tolerance"))
    result = RECOGNIZERS[layout](path, *args)
    return result[0] if layout == "switchgear" else result


def drawing_rows(config, base_dir):
    if config.get("recognized"):
        return json_file(base_dir / config["recognized"])
    path = base_dir / config["drawing"]
    if not path.is_file():
        raise ValueError(f"找不到图纸 {path.name}。")
    if path.suffix.lower() == ".dxf":
        return recognize(path, config, base_dir)
    if path.suffix.lower() != ".dwg":
        raise ValueError("图纸格式使用 DWG 或 DXF。")
    with tempfile.TemporaryDirectory(prefix="formal-cable-") as temp:
        try:
            converted = dwg_to_dxf(path, Path(temp) / "drawing.dxf")
        except (RuntimeError, OSError) as error:
            raise ValueError(f"{path.name} 无法转换。可先用 ODA 转为 DXF 后重试。{error}") from error
        return recognize(Path(converted), config, base_dir)


def decode_cables(data):
    groups = {}
    blocked_states = {"shared_trunk_conflict", "no_trunk_seed"}
    if "rows" in data:
        # 原常规识别入口的台账 JSON。
        trunks = []
        rows = [
            [r["cable_id"], r["spec"], r["dest"], r["drop_index"], r["frame"],
             r["terminal"], r["loop"], r["status"] if r.get("drop") else "drop_unresolved",
             "、".join(r.get("warnings", ())) or None]
            for r in data["rows"]
        ]
    else:
        trunks, rows = data["主干落线"], data["逐芯台账"]
    for label, spec, dest, state, *_ in trunks:
        key = label, spec, dest
        if key in groups:
            groups[key].ambiguous = True
        else:
            groups[key] = Cable(label, spec, dest, ambiguous=state in blocked_states)
    for label, spec, dest, index, frame, terminal, loop, state, problem in rows:
        key = label, spec, dest
        cable = groups.setdefault(key, Cable(label, spec, dest, ambiguous=state in blocked_states))
        if index is not None:
            good = state in VERIFIED_STATUS and frame and terminal
            cable.cores.append(Core(index, terminal if good else None, loop if good else None,
                                   problem if not good else None))
    return list(groups.values())


def read_drawing(config, base_dir, notices, *, required):
    source = base_dir / (config.get("recognized") or config["drawing"])
    aliases = {name_key(s) for s in [config["name"], *config.get("aliases", [])] if name_key(s)}
    drawing = Drawing(config["name"], aliases, source)
    try:
        result = drawing_rows(config, base_dir)
        drawing.cables = decode_cables(result)
        if not drawing.cables:
            raise ValueError("未读取到可用电缆标注。")
    except (ValueError, KeyError, OSError) as error:
        if required:
            raise ValueError(f"本侧图 {drawing.name} 读取失败。{error}") from error
        drawing.error = str(error)
    if drawing.error is None:
        for label, _, kind, detail in result.get("问题记录", ()):
            if "归属" in kind and ("主干" in kind or not label):
                notices.append(issue(kind, drawing, label, detail))
    return drawing


def usable_cores(cable):
    copies = Counter(normalized(core.terminal) for core in cable.cores if core.terminal)
    return [
        Core(core.index, None, None, f"同缆多条落线接入 {core.terminal}，端子号留空待核。")
        if core.terminal and copies[normalized(core.terminal)] > 1 else core
        for core in cable.cores
    ]


def find_opposite(local, cable, opposite):
    if not cable.label or normalized(cable.label).endswith("-"):
        return None, "电缆编号待核", "缺少完整电缆编号，需确认对侧图。"
    key = normalized(cable.label)
    by_destination = [drawing for drawing in opposite if name_key(cable.destination) in drawing.aliases]
    matches = [
        (drawing, end) for drawing in (by_destination or opposite)
        for end in drawing.cables if normalized(end.label) == key
    ]
    reciprocal = [(drawing, end) for drawing, end in matches if name_key(end.destination) in local.aliases]
    choices = reciprocal or [(drawing, end) for drawing, end in matches if not end.destination and by_destination]
    if len(choices) == 1:
        return choices[0], None, None
    if len(choices) > 1:
        detail = "同号电缆对应多份对侧记录，涉及 " + "、".join(dict.fromkeys(d.name for d, _ in choices)) + "。"
        return None, "对侧归属待核", detail
    if by_destination:
        if errors := [d for d in by_destination if d.error]:
            detail = "、".join(f"{d.source.name}（{d.error}）" for d in errors)
            return None, "对侧图读取待核", detail
        if matches:
            destinations = "、".join(dict.fromkeys(end.destination for _, end in matches if end.destination))
            return None, "对侧去向待核", f"对侧同号电缆图注为「{destinations}」，需核对本侧图名或别名。"
        return None, "对侧电缆未识别", "已提供对侧图，按该编号未读取到对侧电缆。"
    if matches:
        return None, "对侧去向待核", "有同号记录，但两端图纸名称或去向无法相互核对。"
    destination = cable.destination or "图上未标去向"
    return None, "缺少对侧图", f"需要 {destination} 的端子排图。"


def match_cores(local, cable, cores, opposite, notices):
    match, kind, detail = find_opposite(local, cable, opposite)
    if match is None:
        located = [core for core in cores if core.terminal]
        notices.extend(issue(kind, local, cable.label, detail, core) for core in located or [None])
        return {}
    drawing, end = match
    if end.ambiguous:
        located = [core for core in cores if core.terminal]
        notices.extend(issue("对侧主干归属待核", local, cable.label,
                             f"{drawing.name} 同号主干归属未确定。", core) for core in located or [None])
        return {}
    if cable.spec and end.spec and specs_conflict(cable.spec, end.spec):
        notices.append(issue("两端规格差异", local, cable.label,
                             f"本侧 {cable.spec}，{drawing.name} 标注 {end.spec}。"))
    opposite_cores = usable_cores(end)
    remote_by_loop = defaultdict(list)
    for core in opposite_cores:
        if core.terminal and core.loop:
            remote_by_loop[normalized(core.loop)].append(core)
    loop_counts = Counter(normalized(core.loop) for core in cores if core.terminal and core.loop)
    mapping = {}
    for index, core in enumerate(cores):
        if not core.terminal:
            continue
        key = normalized(core.loop)
        remote = remote_by_loop[key]
        if key and loop_counts[key] == 1 and len(remote) == 1:
            mapping[index] = (drawing, remote[0].terminal)
        else:
            if not key:
                note = f"本侧回路号未确认，无法与 {drawing.name} 逐芯配对。"
            elif remote:
                candidates = "、".join(end.terminal for end in remote)
                note = (f"回路号 {core.loop} 在本侧出现 {loop_counts[key]} 次，"
                        f"在 {drawing.name} 匹配到 {candidates}，逐芯对应待核。")
            else:
                without_loop = "、".join(end.terminal for end in opposite_cores if end.terminal and not end.loop)
                note = f"{drawing.name} 未找到回路号 {core.loop}。"
                if without_loop:
                    note += f"对侧端子 {without_loop} 的回路号待核。"
            notices.append(issue("对侧逐芯待核", local, cable.label, note, core))
    return mapping


def assemble(local_drawings, opposite, requested, functions, notices):
    filtered = {normalized(c) for c in requested}
    entries = [(d, c) for d in local_drawings for c in d.cables if not filtered or normalized(c.label) in filtered]
    if filtered:
        missing = filtered - {normalized(c.label) for _, c in entries}
        notices.extend(issue("本侧电缆未识别", local_drawings[0], key, "本侧图中未读取到该电缆标注。")
                       for key in sorted(missing))
        order = {normalized(c): i for i, c in enumerate(requested)}
        entries.sort(key=lambda item: order[normalized(item[1].label)])
    if not entries:
        raise ValueError("所选本侧范围没有可用于正式清单的电缆。")

    groups, matched_endpoints = [], defaultdict(list)
    for serial, (drawing, cable) in enumerate(entries, 1):
        cores = usable_cores(cable)
        if cable.ambiguous:
            notices.append(issue("本侧主干归属待核", drawing, cable.label, "保留电缆标注，逐芯位置待确认。"))
            cores = []
        elif spec := SPEC.fullmatch(spec_key(cable.spec)):
            if spec[3] is not None and len(cores) != int(spec[1]) - int(spec[3]):
                notices.append(issue("芯数差异", drawing, cable.label,
                                     f"图纸 {len(cores)} 条落线，规格 {cable.spec}。"))
        if not cores and not cable.ambiguous:
            notices.append(issue("本侧无已识别落线", drawing, cable.label, "保留电缆标注及去向。"))
        mapping = match_cores(drawing, cable, cores, opposite, notices) if not cable.ambiguous else {}
        destination = cable.destination
        if not destination and mapping:
            destination = next(iter(mapping.values()))[0].name
        group = []
        for index, core in enumerate(cores or [Core(None, None, None, None)]):
            if core.index is not None and not core.terminal:
                notices.append(issue("本侧端子待核", drawing, cable.label, core.problem or "未确认端子格。", core))
            other = mapping.get(index)
            first = index == 0
            values = [serial if first else None, cable.label if first else None, cable.spec if first else None,
                      core.terminal, core.loop, destination if first else None,
                      other[1] if other else None, functions.get(normalized(cable.label)) if first else None, None]
            group.append(values)
            if other:
                endpoint = other[0].source.resolve(), normalized(cable.label), normalized(other[1])
                matched_endpoints[endpoint].append((values, drawing, cable.label, core))
        groups.append(group)
    for endpoint, uses in matched_endpoints.items():
        if len(uses) > 1:
            for values, drawing, cable_label, core in uses:
                values[6] = None
                notices.append(issue("对侧端子重复待核", drawing, cable_label,
                                     f"多个本侧记录指向同一对侧端子 {endpoint[2]}。", core))
    return groups


def generate(job_path, output):
    job = json_file(job_path)
    base_dir = job_path.resolve().parent
    notices = []
    local_configs = job["local"]
    if not isinstance(local_configs, list) or not local_configs:
        raise ValueError("local 应包含至少一张本侧图。")
    peer_configs = job.get("opposite", [])
    paths = [base_dir / config[key] for config in local_configs + peer_configs
             for key in ("drawing", "recognized", "terminals", "frames") if config.get(key)]
    if output.resolve() in {p.resolve() for p in paths}:
        raise ValueError("输出路径不能覆盖任何输入。")
    local = [read_drawing(config, base_dir, notices, required=True) for config in local_configs]
    opposite = [read_drawing(config, base_dir, notices, required=False) for config in peer_configs]
    if {d.source.resolve() for d in local} & {d.source.resolve() for d in opposite}:
        raise ValueError("同一个来源不能同时作为本侧和对侧。请提供各侧独立的已复核记录。")
    functions = {normalized(key): value for key, value in job.get("functions", {}).items()}
    groups = assemble(local, opposite, job.get("cables", []), functions, notices)
    export_template(base_dir / job["template"], output, groups, sheet_name=job.get("sheet"),
                    data_end=job.get("data_end"), title_cells=job.get("title_cells"),
                    issues=notices if job.get("include_issues") else None)
    return {
        "清单": str(output),
        "电缆组数": len(groups),
        "本侧端子数": sum(bool(row[3]) for group in groups for row in group),
        "对侧配对数": sum(bool(row[6]) for group in groups for row in group),
        "待核": notices,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True, help="本侧、对侧、范围和模板的 JSON")
    parser.add_argument("--out", type=Path, required=True, help="正式清单 .xlsx")
    args = parser.parse_args()
    try:
        result = generate(args.job, args.out)
    except (ValueError, KeyError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
