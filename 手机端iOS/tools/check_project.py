"""对生成的 iOS 工程做静态校验（Windows 上没有 Xcode 时的兜底）：

1. project.pbxproj 能被 pbxproj 解析（OpenStep 语法 + 对象引用完整性）
2. 工程里引用的每个文件都真实存在，磁盘上的每个 .swift 都被工程引用
3. Info.plist 是合法 plist，且带齐了相机 / 本地网络权限说明
4. Assets.xcassets 的 Contents.json 合法
5. 每个 .swift 用 tree-sitter 解析，ERROR / MISSING 节点为 0
"""

from __future__ import annotations

import json
import os
import plistlib
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools", "libs"))

FAILED = []


def fail(message: str) -> None:
    FAILED.append(message)
    print(f"  [FAIL] {message}")


def ok(message: str) -> None:
    print(f"  [ OK ] {message}")


def check_pbxproj() -> None:
    print("== project.pbxproj ==")
    from pbxproj import XcodeProject

    path = os.path.join(ROOT, "LedSlave.xcodeproj", "project.pbxproj")
    try:
        project = XcodeProject.load(path)
    except Exception as exc:  # noqa: BLE001
        fail(f"解析失败: {exc}")
        return
    ok("OpenStep 语法解析通过")

    objects = project.objects
    file_refs = objects.get_objects_in_section("PBXFileReference")
    build_files = objects.get_objects_in_section("PBXBuildFile")
    sources = objects.get_objects_in_section("PBXSourcesBuildPhase")
    resources = objects.get_objects_in_section("PBXResourcesBuildPhase")
    targets = objects.get_objects_in_section("PBXNativeTarget")
    groups = objects.get_objects_in_section("PBXGroup")

    ok(f"对象统计: fileRef={len(file_refs)} buildFile={len(build_files)} "
       f"group={len(groups)} target={len(targets)} "
       f"sourcesPhase={len(sources)} resourcesPhase={len(resources)}")

    # pbxproj 库对 section 内引用的返回类型不稳定，引用完整性直接在原文上做：
    # 每个 24 位十六进制 ID 只要被引用过，就必须在文件里有定义。
    with open(path, "r", encoding="utf-8") as handle:
        text = handle.read()
    defined = set(re.findall(r"^\t\t([0-9A-F]{24})\b", text, flags=re.MULTILINE))
    used = set(re.findall(r"\b([0-9A-F]{24})\b", text))
    unknown = sorted(used - defined)
    if unknown:
        fail(f"引用了未定义的对象: {unknown[:5]}")
    else:
        ok(f"{len(defined)} 个对象定义，{len(used)} 个 ID 引用全部可解析")

    # 工程里每个非产品文件都必须出现在某个 BuildFile 里（Info.plist 走 INFOPLIST_FILE，不进 BuildFile）
    refs_by_id = {str(ref.get_id()): ref for ref in file_refs}
    built = set(re.findall(r"fileRef = ([0-9A-F]{24})", text))
    for oid, ref in refs_by_id.items():
        name = str(getattr(ref, "path", ""))
        if name == "Info.plist":
            continue
        if getattr(ref, "explicitFileType", None) == "wrapper.application":
            continue
        if oid not in built:
            fail(f"FileReference {name} 没有被任何 BuildFile 引用")

    for oid, ref in refs_by_id.items():
        name = str(getattr(ref, "path", ""))
        if name and name != "LedSlave.app" and name != "Info.plist":
            if name.endswith(".swift"):
                located = any(
                    os.path.exists(os.path.join(base_dir, name))
                    for base_dir in [os.path.join(ROOT, "LedSlave"),
                                     os.path.join(ROOT, "LedSlave", "Core"),
                                     os.path.join(ROOT, "LedSlave", "Net"),
                                     os.path.join(ROOT, "LedSlave", "Sched"),
                                     os.path.join(ROOT, "LedSlave", "Hardware"),
                                     os.path.join(ROOT, "LedSlave", "Engine"),
                                     os.path.join(ROOT, "LedSlave", "UI")]
                )
                if not located:
                    fail(f"{name} 在磁盘上找不到")
            elif name == "Assets.xcassets":
                if not os.path.exists(os.path.join(ROOT, "LedSlave", "Assets.xcassets")):
                    fail("Assets.xcassets 在磁盘上找不到")
    ok("引用关系检查完成")

    on_disk = []
    for base, _, files in os.walk(os.path.join(ROOT, "LedSlave")):
        for name in files:
            if name.endswith(".swift"):
                on_disk.append(os.path.relpath(os.path.join(base, name), os.path.join(ROOT, "LedSlave")))
    in_project = {os.path.basename(ref.path) for ref in file_refs if str(ref.path).endswith(".swift")}
    missing = sorted({os.path.basename(p) for p in on_disk} - in_project)
    if missing:
        fail(f"磁盘上有但工程没引用: {missing}")
    else:
        ok(f"{len(in_project)} 个 Swift 文件全部已加入编译")


def check_plist() -> None:
    print("== Info.plist ==")
    path = os.path.join(ROOT, "LedSlave", "Info.plist")
    try:
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
    except Exception as exc:  # noqa: BLE001
        fail(f"解析失败: {exc}")
        return
    ok("plist 解析通过")
    for key in ("NSCameraUsageDescription", "NSLocalNetworkUsageDescription"):
        if not data.get(key):
            fail(f"缺少 {key}")
    if data.get("CFBundleDisplayName") != "闪灯从机":
        fail("CFBundleDisplayName 不是 闪灯从机")
    if "UIInterfaceOrientationPortrait" not in data.get("UISupportedInterfaceOrientations", []):
        fail("未声明竖屏方向")
    ok("权限与界面声明齐全")


def check_assets() -> None:
    print("== Assets.xcassets ==")
    root = os.path.join(ROOT, "LedSlave", "Assets.xcassets")
    for name in ("Contents.json", os.path.join("AppIcon.appiconset", "Contents.json")):
        path = os.path.join(root, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                json.load(handle)
        except Exception as exc:  # noqa: BLE001
            fail(f"{name} 不是合法 JSON: {exc}")
            return
    icon = os.path.join(root, "AppIcon.appiconset", "Icon-1024.png")
    if not os.path.exists(icon):
        fail("缺少 Icon-1024.png")
    else:
        ok("Contents.json 与 1024 图标就位")


def check_yaml() -> None:
    print("== YAML ==")
    try:
        import yaml
    except Exception as exc:  # noqa: BLE001
        fail(f"PyYAML 不可用: {exc}")
        return

    workflow = os.path.join(ROOT, ".github", "workflows", "build-ipa.yml")
    try:
        with open(workflow, "r", encoding="utf-8") as handle:
            data = yaml.safe_load(handle)
    except Exception as exc:  # noqa: BLE001
        fail(f"build-ipa.yml 解析失败: {exc}")
        return
    jobs = (data or {}).get("jobs") or {}
    build = jobs.get("build") or {}
    steps = build.get("steps") or []
    if not steps:
        fail("workflow 里没有 build.steps")
    else:
        runs = " ".join(str(step.get("run", "")) for step in steps)
        if "xcodebuild" not in runs:
            fail("workflow 没有调用 xcodebuild")
        if "LedSlave.xcodeproj" not in runs:
            fail("workflow 没有引用 LedSlave.xcodeproj")
        ok(f"build-ipa.yml 合法，{len(steps)} 个 step，含 xcodebuild")

    project = os.path.join(ROOT, "project.yml")
    try:
        with open(project, "r", encoding="utf-8") as handle:
            spec = yaml.safe_load(handle)
    except Exception as exc:  # noqa: BLE001
        fail(f"project.yml 解析失败: {exc}")
        return
    target = ((spec or {}).get("targets") or {}).get("LedSlave") or {}
    if target.get("type") != "application":
        fail("project.yml 的 target 类型不是 application")
    else:
        ok("project.yml 合法（XcodeGen 备选）")


def check_swift() -> None:
    print("== Swift 语法 ==")
    try:
        from tree_sitter import Language, Parser
        import tree_sitter_swift
    except Exception as exc:  # noqa: BLE001
        fail(f"tree-sitter 不可用: {exc}")
        return

    try:
        language = Language(tree_sitter_swift.language())
        parser = Parser(language)
    except TypeError:
        parser = Parser()
        parser.language = Language(tree_sitter_swift.language())

    base_dir = os.path.join(ROOT, "LedSlave")
    total_errors = 0
    for base, _, files in os.walk(base_dir):
        for name in sorted(files):
            if not name.endswith(".swift"):
                continue
            path = os.path.join(base, name)
            with open(path, "rb") as handle:
                source = handle.read()
            tree = parser.parse(source)
            problems = []

            def walk(node) -> None:
                if node.type == "ERROR" or node.is_missing:
                    row, col = node.start_point
                    problems.append(f"{node.type}@{row + 1}:{col + 1}")
                for child in node.children:
                    walk(child)

            walk(tree.root_node)
            rel = os.path.relpath(path, base_dir)
            if problems:
                total_errors += len(problems)
                fail(f"{rel}: {len(problems)} 处语法问题 -> {problems[:5]}")
            else:
                ok(f"{rel}")

    if total_errors == 0:
        ok("全部 Swift 文件无语法错误节点")


def main() -> int:
    check_pbxproj()
    check_plist()
    check_assets()
    check_yaml()
    check_swift()
    print()
    if FAILED:
        print(f"共 {len(FAILED)} 项失败")
        return 1
    print("全部检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
