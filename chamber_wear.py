#!/usr/bin/env python3
"""
粉碎腔内壁磨损检测工具

读取激光测距仪导出的形变配置文件 (JSON)，
计算各个内壁的磨损深度，超过安全阈值时输出大红色警告。

用法:
    python chamber_wear.py <config.json>
    python chamber_wear.py sample_chamber.json --threshold 0.15
"""

import argparse
import json
import os
import re
import sys
import statistics

RED_BOLD = "\033[1;31m"
GREEN = "\033[0;32m"
YELLOW = "\033[0;33m"
CYAN = "\033[0;36m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

USE_COLOR = True
QUIET = False
OUTPUT_FORMAT = "text"
GEN_ORDER = False

BAR_WIDTH = 50


def _init_color():
    global USE_COLOR
    if os.name == "nt":
        try:
            import colorama
            colorama.just_fix_windows_console()
        except ImportError:
            USE_COLOR = False
    if not sys.stdout.isatty():
        USE_COLOR = False


def _c(code):
    return code if USE_COLOR else ""


def disable_color():
    global USE_COLOR
    USE_COLOR = False


def set_quiet(val):
    global QUIET
    QUIET = val


def set_format(fmt):
    global OUTPUT_FORMAT
    OUTPUT_FORMAT = fmt


def set_gen_order(val):
    global GEN_ORDER
    GEN_ORDER = val


def _sanitize_json_text(raw):
    """
    对原始文本进行容错清洗：
    1. 去除 // 单行注释
    2. 去除 /* ... */ 块注释
    3. 去除 # 开头的行注释
    4. 去除空行
    5. 去除不可打印控制字符（保留常见空白）
    6. 统一换行符
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    text = re.sub(r"//.*", "", text)
    text = re.sub(r"(?m)^\s*#.*$", "", text)
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", "", text)
    text = "\n".join(line for line in text.split("\n") if line.strip())
    return text


def _try_parse_json(text, path_label):
    """尝试直接解析，失败时尝试修复常见问题后再次解析。"""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    cleaned = text
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    cleaned = re.sub(r"([}\]])\s*([{[])", r"\1,\2", cleaned)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e2:
        print(f"{_c(YELLOW)}警告: JSON 解析失败，尝试逐行修复...{_c(RESET)}")
        print(f"  原始错误: {e2}{_c(RESET)}")

    lines = text.split("\n")
    salvage = []
    for line in lines:
        try:
            json.loads("{" + line.strip().rstrip(",") + "}")
            salvage.append(line)
        except json.JSONDecodeError:
            if line.strip().startswith(("{\"", "}", "[", "]", "\"")):
                salvage.append(line)

    if salvage:
        try:
            return json.loads("\n".join(salvage))
        except json.JSONDecodeError:
            pass

    print(f"{_c(RED_BOLD)}错误: 无法解析 {path_label} 中的 JSON 数据{_c(RESET)}")
    sys.exit(1)


def _read_file_with_fallback(path):
    """尝试多种编码读取文件。"""
    for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1", "cp1252"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, UnicodeError):
            continue
    print(f"{_c(RED_BOLD)}错误: 无法以任何已知编码读取文件 {path}{_c(RESET)}")
    sys.exit(1)


def load_config(path):
    raw = _read_file_with_fallback(path)
    cleaned = _sanitize_json_text(raw)

    if not cleaned.strip():
        print(f"{_c(RED_BOLD)}错误: 文件内容为空或仅包含无效字符 — {path}{_c(RESET)}")
        sys.exit(1)

    data = _try_parse_json(cleaned, path)

    if "walls" not in data or not isinstance(data["walls"], list):
        print(f"{_c(RED_BOLD)}错误: 配置文件缺少 'walls' 字段或格式不正确{_c(RESET)}")
        sys.exit(1)

    valid_walls = []
    for i, wall in enumerate(data["walls"]):
        if not isinstance(wall, dict):
            print(f"{_c(YELLOW)}警告: 跳过第 {i+1} 条无效内壁数据（非对象）{_c(RESET)}")
            continue
        if "reference_distance_mm" not in wall or "measured_distances_mm" not in wall:
            print(f"{_c(YELLOW)}警告: 跳过第 {i+1} 条内壁数据（缺少必要字段）{_c(RESET)}")
            continue
        if not isinstance(wall["measured_distances_mm"], list):
            print(f"{_c(YELLOW)}警告: 跳过第 {i+1} 条内壁数据（measured_distances_mm 非数组）{_c(RESET)}")
            continue
        filtered_measured = [
            v for v in wall["measured_distances_mm"] if isinstance(v, (int, float))
        ]
        if not filtered_measured:
            print(f"{_c(YELLOW)}警告: 跳过第 {i+1} 条内壁数据（无有效测量值）{_c(RESET)}")
            continue
        wall["measured_distances_mm"] = filtered_measured
        valid_walls.append(wall)

    if not valid_walls:
        print(f"{_c(RED_BOLD)}错误: 没有可用的内壁数据{_c(RESET)}")
        sys.exit(1)

    data["walls"] = valid_walls
    return data


def compute_wear(wall):
    ref = wall["reference_distance_mm"]
    measured = wall["measured_distances_mm"]
    avg = statistics.mean(measured)
    wear_mm = round(avg - ref, 4)
    return wear_mm, avg, statistics.stdev(measured) if len(measured) > 1 else 0.0


def severity_label(wear_mm, threshold):
    ratio = wear_mm / threshold if threshold > 0 else 0
    if wear_mm < 0:
        return f"{_c(CYAN)}负值(测量偏小){_c(RESET)}"
    if ratio < 0.5:
        return f"{_c(GREEN)}良好{_c(RESET)}"
    if ratio < 1.0:
        return f"{_c(YELLOW)}接近限值{_c(RESET)}"
    return f"{_c(RED_BOLD)}⚠ 超限{_c(RESET)}"


def render_wear_bar(wear_mm, threshold):
    if threshold <= 0:
        return ""
    ratio = min(max(wear_mm / threshold, 0), 1.0)
    filled = int(ratio * BAR_WIDTH)
    bar = "█" * filled + "░" * (BAR_WIDTH - filled)
    if wear_mm > threshold:
        return f"{_c(RED_BOLD)}{bar}{_c(RESET)}"
    if ratio >= 0.8:
        return f"{_c(YELLOW)}{bar}{_c(RESET)}"
    return f"{_c(GREEN)}{bar}{_c(RESET)}"


def print_header(config):
    if QUIET or OUTPUT_FORMAT != "text":
        return
    chamber_id = config.get("chamber_id", "N/A")
    chamber_name = config.get("chamber_name", "N/A")
    measure_date = config.get("measurement_date", "N/A")
    inspector = config.get("inspector", "N/A")
    threshold = config.get("safety_threshold_mm", 0.2)

    print(f"\n{_c(BOLD)}{'=' * 62}{_c(RESET)}")
    print(f"{_c(BOLD)}  粉碎腔内壁磨损检测报告{_c(RESET)}")
    print(f"{_c(BOLD)}{'=' * 62}{_c(RESET)}")
    print(f"  腔体编号 : {chamber_id}")
    print(f"  腔体名称 : {chamber_name}")
    print(f"  测量日期 : {measure_date}")
    print(f"  检测人员 : {inspector}")
    print(f"  安全阈值 : {threshold} mm")
    print(f"{_c(BOLD)}{'─' * 62}{_c(RESET)}\n")


def print_results(config):
    threshold = config.get("safety_threshold_mm", 0.2)
    walls = config["walls"]
    overruns = []

    if OUTPUT_FORMAT == "text" and not QUIET:
        print(f"  {'方位':<12} {'磨损(mm)':>12} {'偏差':>8}  状态")
        print(f"  {'─'*12} {'─'*12} {'─'*8}  {'─'*BAR_WIDTH}")

    for wall in walls:
        wear_mm, _, stdev = compute_wear(wall)
        label = wall.get("label", wall["name"])
        azimuth = wall.get("azimuth", "")
        bar = render_wear_bar(wear_mm, threshold)
        sev = severity_label(wear_mm, threshold)

        if OUTPUT_FORMAT == "text" and not QUIET:
            sign = "+" if wear_mm >= 0 else ""
            print(
                f"  {azimuth:<12} {sign}{wear_mm:<11.4f} {stdev:>7.4f}  {bar}  {sev}"
            )

        if wear_mm > threshold:
            overruns.append((azimuth, label, wear_mm))

    if OUTPUT_FORMAT == "text" and not QUIET:
        print(f"\n{_c(BOLD)}{'─' * 62}{_c(RESET)}")
    return overruns


def print_warnings(overruns, threshold):
    if OUTPUT_FORMAT == "json":
        return 0 if not overruns else 1

    if not overruns:
        if not QUIET:
            print(f"\n  {_c(GREEN)}✓ 所有内壁磨损均在安全范围内 (阈值 {threshold} mm){_c(RESET)}\n")
        return 0

    print(f"\n{_c(RED_BOLD)}{_c(BOLD)}  ⚠ 警告：以下内壁磨损已超过安全阈值 {threshold} mm！{_c(RESET)}\n")
    for azimuth, label, wear_mm in overruns:
        excess = round(wear_mm - threshold, 4)
        print(f"  {_c(RED_BOLD)}  ▶ {azimuth} ({label}){_c(RESET)}")
        print(f"      磨损量 : {wear_mm:.4f} mm  超出限值 : +{excess:.4f} mm")
        print(f"      {_c(RED_BOLD)}建议 : 立即更换该方位内壁！{_c(RESET)}\n")

    return 1


def print_footer(exit_code):
    if QUIET or OUTPUT_FORMAT != "text":
        return
    print(f"{_c(BOLD)}{'=' * 62}{_c(RESET)}")
    if exit_code == 0:
        print(f"  检测结果: {_c(GREEN)}正常{_c(RESET)}")
    else:
        print(f"  检测结果: {_c(RED_BOLD)}异常 — 存在超限磨损{_c(RESET)}")
    print(f"{_c(BOLD)}{'=' * 62}{_c(RESET)}\n")


def generate_order_form(config, overruns, threshold):
    """在当前目录生成更换配件申请单草稿。"""
    from datetime import datetime

    chamber_id = config.get("chamber_id", "N/A")
    chamber_name = config.get("chamber_name", "N/A")
    inspector = config.get("inspector", "N/A")
    measure_date = config.get("measurement_date", "N/A")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"配件更换申请单_{chamber_id}_{timestamp}.txt"
    filepath = os.path.join(os.getcwd(), filename)

    lines = []
    lines.append("=" * 60)
    lines.append("          配 件 更 换 申 请 单（草稿）")
    lines.append("=" * 60)
    lines.append("")
    lines.append(f"申请日期       : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    lines.append(f"腔体编号       : {chamber_id}")
    lines.append(f"腔体名称       : {chamber_name}")
    lines.append(f"检测人员       : {inspector}")
    lines.append(f"检测日期       : {measure_date}")
    lines.append(f"安全阈值       : {threshold} mm")
    lines.append(f"超标内壁数量   : {len(overruns)}")
    lines.append("")
    lines.append("-" * 60)
    lines.append("              涉 及 更 换 配 件 明 细")
    lines.append("-" * 60)
    lines.append("")

    for idx, (azimuth, label, wear_mm) in enumerate(overruns, start=1):
        wall_data = None
        for w in config.get("walls", []):
            if w.get("azimuth") == azimuth or w.get("label") == label:
                wall_data = w
                break

        part_number = wall_data.get("part_number", "未指定") if wall_data else "未指定"
        material = wall_data.get("material", "未指定") if wall_data else "未指定"
        dims = wall_data.get("dimensions_mm", {}) if wall_data else {}
        length = dims.get("length", "?")
        width = dims.get("width", "?")
        thickness = dims.get("thickness", "?")

        excess = round(wear_mm - threshold, 4)

        lines.append(f"  【{idx}】 方位        : {azimuth}（{label}）")
        lines.append(f"       磨损量      : {wear_mm:.4f} mm")
        lines.append(f"       超出限值    : +{excess:.4f} mm")
        lines.append(f"       配件型号    : {part_number}")
        lines.append(f"       材质        : {material}")
        lines.append(f"       尺寸 (长×宽×厚) : {length} × {width} × {thickness} mm")
        lines.append(f"       建议动作    : 立即停机更换")
        lines.append("")

    lines.append("-" * 60)
    lines.append("")
    lines.append("  审批意见 : _________________________________")
    lines.append("")
    lines.append("  签  名   : _________________________________")
    lines.append("")
    lines.append("  日  期   : _________________________________")
    lines.append("")
    lines.append("=" * 60)
    lines.append(f"  本申请单由 chamber_wear.py 自动生成")
    lines.append("=" * 60)

    content = "\n".join(lines) + "\n"

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content)

    return filename, filepath


def main():
    parser = argparse.ArgumentParser(
        description="粉碎腔内壁磨损检测工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("config", help="形变配置文件 (JSON) 的路径")
    parser.add_argument(
        "--threshold",
        type=float,
        default=None,
        help="安全阈值 (mm)，覆盖配置文件中的值",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="禁用终端彩色输出",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式: text (默认) 或 json (机器可读)",
    )
    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="静默模式，仅在有超限时输出警告",
    )
    parser.add_argument(
        "--gen-order",
        action="store_true",
        help="检测到磨损超限时，自动在当前目录生成更换配件申请单草稿",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="存在任何超限时以非零退出码结束（已默认开启）",
    )
    args = parser.parse_args()

    if args.no_color:
        disable_color()
    else:
        _init_color()

    set_quiet(args.quiet)
    set_format(args.format)
    set_gen_order(args.gen_order)

    if not os.path.isfile(args.config):
        print(f"{_c(RED_BOLD)}错误: 文件不存在 — {args.config}{_c(RESET)}", file=sys.stderr)
        sys.exit(2)

    config = load_config(args.config)

    if args.threshold is not None:
        config["safety_threshold_mm"] = args.threshold

    threshold = config.get("safety_threshold_mm", 0.2)

    if OUTPUT_FORMAT == "json":
        return _output_json(config, threshold)

    print_header(config)
    overruns = print_results(config)
    exit_code = print_warnings(overruns, threshold)
    print_footer(exit_code)

    if GEN_ORDER and overruns:
        fname, fpath = generate_order_form(config, overruns, threshold)
        if OUTPUT_FORMAT == "text":
            print(f"  {_c(GREEN)}✓ 配件更换申请单已生成:{_c(RESET)} {fpath}\n")

    sys.exit(exit_code)


def _output_json(config, threshold):
    results = {
        "chamber_id": config.get("chamber_id"),
        "chamber_name": config.get("chamber_name"),
        "measurement_date": config.get("measurement_date"),
        "inspector": config.get("inspector"),
        "threshold_mm": threshold,
        "walls": [],
        "overrun_count": 0,
    }
    overruns_for_order = []
    for wall in config["walls"]:
        wear_mm, avg, stdev = compute_wear(wall)
        entry = {
            "name": wall.get("name", ""),
            "label": wall.get("label", wall.get("name", "")),
            "azimuth": wall.get("azimuth", ""),
            "reference_mm": wall["reference_distance_mm"],
            "mean_measured_mm": round(avg, 4),
            "wear_mm": wear_mm,
            "stdev_mm": round(stdev, 4),
            "over_threshold": wear_mm > threshold,
            "part_number": wall.get("part_number", ""),
            "material": wall.get("material", ""),
            "dimensions_mm": wall.get("dimensions_mm", {}),
        }
        if wear_mm > threshold:
            results["overrun_count"] += 1
            overruns_for_order.append((wall.get("azimuth", ""), wall.get("label", wall.get("name", "")), wear_mm))
        results["walls"].append(entry)

    results["status"] = "overrun" if results["overrun_count"] > 0 else "ok"

    if GEN_ORDER and overruns_for_order:
        fname, fpath = generate_order_form(config, overruns_for_order, threshold)
        results["order_form_generated"] = fpath

    print(json.dumps(results, ensure_ascii=False, indent=2))
    sys.exit(1 if results["overrun_count"] > 0 else 0)


if __name__ == "__main__":
    main()
