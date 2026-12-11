"""调用本机已安装的 DWG 转 DXF 工具。"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def oda_executable():
    configured = os.environ.get("ODA_FILE_CONVERTER")
    if configured:
        return shutil.which(configured)
    for name in ("ODAFileConverter", "odafileconverter"):
        if binary := shutil.which(name):
            return binary
    app = Path("/Applications/ODAFileConverter.app/Contents/MacOS/ODAFileConverter")
    if app.is_file():
        return str(app)
    return None


def dwg_to_dxf(source, output):
    source, output = Path(source).resolve(), Path(output).resolve()
    if source.suffix.lower() != ".dwg" or output.suffix.lower() != ".dxf":
        raise ValueError("转换需要 .dwg 输入和 .dxf 输出。")
    if not source.is_file():
        raise FileNotFoundError(source)

    with tempfile.TemporaryDirectory(prefix="cad-conversion-") as temporary:
        work = Path(temporary)
        incoming, outgoing = work / "in", work / "out"
        incoming.mkdir()
        outgoing.mkdir()
        # 固定临时名，避免部分转换器无法匹配非 ASCII 文件名。
        staged = incoming / "drawing.dwg"
        converted = outgoing / "drawing.dxf"
        shutil.copyfile(source, staged)
        commands = []
        if oda := oda_executable():
            commands.append(("ODA File Converter",
                             [oda, str(incoming), str(outgoing), "ACAD2018", "DXF", "0", "0", staged.name]))
        if libre := shutil.which("dwg2dxf"):
            commands.append(("dwg2dxf", [libre, str(staged), "-o", str(converted)]))
        if not commands:
            raise RuntimeError("请安装 ODA File Converter 或 dwg2dxf，也可以直接使用已经转换的 DXF。")
        failures = []
        for name, command in commands:
            converted.unlink(missing_ok=True)
            try:
                run = subprocess.run(command, capture_output=True, timeout=300)
            except (OSError, subprocess.TimeoutExpired) as error:
                failures.append(f"{name} 启动或运行失败（{error}）。")
                continue
            if converted.is_file() and converted.stat().st_size:
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(converted, output)
                return output
            failures.append(f"{name} 未生成 DXF（退出码 {run.returncode}）。")
    raise RuntimeError(" ".join(failures))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dwg", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(dwg_to_dxf(args.dwg, args.out))
    except (ValueError, OSError, RuntimeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
