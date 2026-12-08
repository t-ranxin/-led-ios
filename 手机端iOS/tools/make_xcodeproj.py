"""生成 LedSlave.xcodeproj/project.pbxproj。

手写 pbxproj 太容易漏引用，这里用脚本按固定规则生成 UUID，保证：
  · 每个 Swift 文件都有 FileReference + BuildFile + Sources 引用；
  · Assets.xcassets 进 Resources；
  · 只有 App target，IPHONEOS_DEPLOYMENT_TARGET=16.0，iPhone only。
生成后用 tools/check_project.py 做结构校验。
"""

from __future__ import annotations

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

GROUPS = {
    "": ["LedSlaveApp.swift"],
    "Core": ["Snapshot.swift", "Config.swift", "Clock.swift"],
    "Net": ["WebSocketClient.swift", "Discovery.swift"],
    "Sched": ["FlashScheduler.swift"],
    "Hardware": ["TorchController.swift"],
    "Engine": ["SlaveEngine.swift"],
    "UI": ["Theme.swift", "RootView.swift", "QRScannerView.swift"],
}

RESOURCES = ["Assets.xcassets"]
PLIST = "Info.plist"


def uid(prefix: str, index: int) -> str:
    value = f"{prefix}{index:022d}"
    assert len(value) == 24, value
    return value


def main() -> None:
    counter = 0

    def next_id(prefix: str) -> str:
        nonlocal counter
        counter += 1
        return uid(prefix, counter)

    file_refs: dict[str, str] = {}
    build_files: dict[str, str] = {}
    group_ids: dict[str, str] = {}
    swift_files: list[tuple[str, str]] = []  # (group, filename)

    lines: list[str] = []
    add = lines.append

    for group, names in GROUPS.items():
        for name in names:
            swift_files.append((group, name))
            file_refs[name] = next_id("FA")
            build_files[name] = next_id("FB")

    for name in RESOURCES + [PLIST]:
        file_refs[name] = next_id("FA")
    build_files["Assets.xcassets"] = next_id("FB")

    for group in GROUPS:
        group_ids[group] = next_id("FC")
    main_group = next_id("FC")
    products_group = next_id("FC")

    product_ref = next_id("FA")
    sources_phase = next_id("FD")
    frameworks_phase = next_id("FD")
    resources_phase = next_id("FD")
    target_id = next_id("FE")
    project_id = next_id("FF")
    target_config_list = next_id("F1")
    project_config_list = next_id("F1")
    project_debug = next_id("F2")
    project_release = next_id("F2")
    target_debug = next_id("F2")
    target_release = next_id("F2")

    add("// !$*UTF8*$!")
    add("{")
    add("\tarchiveVersion = 1;")
    add("\tclasses = {")
    add("\t};")
    add("\tobjectVersion = 56;")
    add("\tobjects = {")
    add("")

    # PBXBuildFile
    add("/* Begin PBXBuildFile section */")
    for group, name in swift_files:
        add(f"\t\t{build_files[name]} /* {name} in Sources */ = {{isa = PBXBuildFile; fileRef = {file_refs[name]} /* {name} */; }};")
    add(f"\t\t{build_files['Assets.xcassets']} /* Assets.xcassets in Resources */ = {{isa = PBXBuildFile; fileRef = {file_refs['Assets.xcassets']} /* Assets.xcassets */; }};")
    add("/* End PBXBuildFile section */")
    add("")

    # PBXFileReference
    add("/* Begin PBXFileReference section */")
    for group, name in swift_files:
        add(f"\t\t{file_refs[name]} /* {name} */ = {{isa = PBXFileReference; lastKnownFileType = sourcecode.swift; path = {name}; sourceTree = \"<group>\"; }};")
    add(f"\t\t{file_refs['Assets.xcassets']} /* Assets.xcassets */ = {{isa = PBXFileReference; lastKnownFileType = folder.assetcatalog; path = Assets.xcassets; sourceTree = \"<group>\"; }};")
    add(f"\t\t{file_refs[PLIST]} /* Info.plist */ = {{isa = PBXFileReference; lastKnownFileType = text.plist.xml; path = Info.plist; sourceTree = \"<group>\"; }};")
    add(f"\t\t{product_ref} /* LedSlave.app */ = {{isa = PBXFileReference; explicitFileType = wrapper.application; includeInIndex = 0; path = LedSlave.app; sourceTree = BUILT_PRODUCTS_DIR; }};")
    add("/* End PBXFileReference section */")
    add("")

    # PBXFrameworksBuildPhase
    add("/* Begin PBXFrameworksBuildPhase section */")
    add(f"\t\t{frameworks_phase} /* Frameworks */ = {{")
    add("\t\t\tisa = PBXFrameworksBuildPhase;")
    add("\t\t\tbuildActionMask = 2147483647;")
    add("\t\t\tfiles = (")
    add("\t\t\t);")
    add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
    add("\t\t};")
    add("/* End PBXFrameworksBuildPhase section */")
    add("")

    # PBXGroup
    add("/* Begin PBXGroup section */")
    add(f"\t\t{main_group} = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    add(f"\t\t\t\t{group_ids['']} /* LedSlave */,")
    add(f"\t\t\t\t{products_group} /* Products */,")
    add("\t\t\t);")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")

    # 根组（LedSlave 目录）
    children = [f"{file_refs['LedSlaveApp.swift']} /* LedSlaveApp.swift */"]
    for group in GROUPS:
        if group == "":
            continue
        children.append(f"{group_ids[group]} /* {group} */")
    children.append(f"{file_refs['Assets.xcassets']} /* Assets.xcassets */")
    children.append(f"{file_refs[PLIST]} /* Info.plist */")
    add(f"\t\t{group_ids['']} /* LedSlave */ = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    for child in children:
        add(f"\t\t\t\t{child},")
    add("\t\t\t);")
    add("\t\t\tpath = LedSlave;")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")

    for group, names in GROUPS.items():
        if group == "":
            continue
        add(f"\t\t{group_ids[group]} /* {group} */ = {{")
        add("\t\t\tisa = PBXGroup;")
        add("\t\t\tchildren = (")
        for name in names:
            add(f"\t\t\t\t{file_refs[name]} /* {name} */,")
        add("\t\t\t);")
        add(f"\t\t\tpath = {group};")
        add("\t\t\tsourceTree = \"<group>\";")
        add("\t\t};")

    add(f"\t\t{products_group} /* Products */ = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    add(f"\t\t\t\t{product_ref} /* LedSlave.app */,")
    add("\t\t\t);")
    add("\t\t\tname = Products;")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")
    add("/* End PBXGroup section */")
    add("")

    # PBXNativeTarget
    add("/* Begin PBXNativeTarget section */")
    add(f"\t\t{target_id} /* LedSlave */ = {{")
    add("\t\t\tisa = PBXNativeTarget;")
    add(f"\t\t\tbuildConfigurationList = {target_config_list} /* Build configuration list for PBXNativeTarget \"LedSlave\" */;")
    add("\t\t\tbuildPhases = (")
    add(f"\t\t\t\t{sources_phase} /* Sources */,")
    add(f"\t\t\t\t{frameworks_phase} /* Frameworks */,")
    add(f"\t\t\t\t{resources_phase} /* Resources */,")
    add("\t\t\t);")
    add("\t\t\tbuildRules = (")
    add("\t\t\t);")
    add("\t\t\tdependencies = (")
    add("\t\t\t);")
    add("\t\t\tname = LedSlave;")
    add("\t\t\tproductName = LedSlave;")
    add(f"\t\t\tproductReference = {product_ref} /* LedSlave.app */;")
    add("\t\t\tproductType = \"com.apple.product-type.application\";")
    add("\t\t};")
    add("/* End PBXNativeTarget section */")
    add("")

    # PBXProject
    add("/* Begin PBXProject section */")
    add(f"\t\t{project_id} /* Project object */ = {{")
    add("\t\t\tisa = PBXProject;")
    add("\t\t\tattributes = {")
    add("\t\t\t\tBuildIndependentTargetsInParallel = 1;")
    add("\t\t\t\tLastSwiftUpdateCheck = 1500;")
    add("\t\t\t\tLastUpgradeCheck = 1500;")
    add("\t\t\t\tTargetAttributes = {")
    add(f"\t\t\t\t\t{target_id} = {{")
    add("\t\t\t\t\t\tCreatedOnToolsVersion = 15.0;")
    add("\t\t\t\t\t};")
    add("\t\t\t\t};")
    add("\t\t\t};")
    add(f"\t\t\tbuildConfigurationList = {project_config_list} /* Build configuration list for PBXProject \"LedSlave\" */;")
    add("\t\t\tcompatibilityVersion = \"Xcode 14.0\";")
    add("\t\t\tdevelopmentRegion = \"zh-Hans\";")
    add("\t\t\thasScannedForEncodings = 0;")
    add("\t\t\tknownRegions = (")
    add("\t\t\t\t\"zh-Hans\",")
    add("\t\t\t\ten,")
    add("\t\t\t\tBase,")
    add("\t\t\t);")
    add(f"\t\t\tmainGroup = {main_group};")
    add(f"\t\t\tproductRefGroup = {products_group} /* Products */;")
    add("\t\t\tprojectDirPath = \"\";")
    add("\t\t\tprojectRoot = \"\";")
    add("\t\t\ttargets = (")
    add(f"\t\t\t\t{target_id} /* LedSlave */,")
    add("\t\t\t);")
    add("\t\t};")
    add("/* End PBXProject section */")
    add("")

    # Resources
    add("/* Begin PBXResourcesBuildPhase section */")
    add(f"\t\t{resources_phase} /* Resources */ = {{")
    add("\t\t\tisa = PBXResourcesBuildPhase;")
    add("\t\t\tbuildActionMask = 2147483647;")
    add("\t\t\tfiles = (")
    add(f"\t\t\t\t{build_files['Assets.xcassets']} /* Assets.xcassets in Resources */,")
    add("\t\t\t);")
    add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
    add("\t\t};")
    add("/* End PBXResourcesBuildPhase section */")
    add("")

    # Sources
    add("/* Begin PBXSourcesBuildPhase section */")
    add(f"\t\t{sources_phase} /* Sources */ = {{")
    add("\t\t\tisa = PBXSourcesBuildPhase;")
    add("\t\t\tbuildActionMask = 2147483647;")
    add("\t\t\tfiles = (")
    for group, name in swift_files:
        add(f"\t\t\t\t{build_files[name]} /* {name} in Sources */,")
    add("\t\t\t);")
    add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
    add("\t\t};")
    add("/* End PBXSourcesBuildPhase section */")
    add("")

    project_common = """\t\t\t\tALWAYS_SEARCH_USER_PATHS = NO;
\t\t\t\tCLANG_ANALYZER_NONNULL = YES;
\t\t\t\tCLANG_ENABLE_MODULES = YES;
\t\t\t\tCLANG_ENABLE_OBJC_ARC = YES;
\t\t\t\tCLANG_ENABLE_OBJC_WEAK = YES;
\t\t\t\tCLANG_WARN_BOOL_CONVERSION = YES;
\t\t\t\tCLANG_WARN_CONSTANT_CONVERSION = YES;
\t\t\t\tCLANG_WARN_DIRECT_OBJC_ISA_USAGE = YES_ERROR;
\t\t\t\tCLANG_WARN_DOCUMENTATION_COMMENTS = YES;
\t\t\t\tCLANG_WARN_EMPTY_BODY = YES;
\t\t\t\tCLANG_WARN_ENUM_CONVERSION = YES;
\t\t\t\tCLANG_WARN_INFINITE_RECURSION = YES;
\t\t\t\tCLANG_WARN_INT_CONVERSION = YES;
\t\t\t\tCLANG_WARN_OBJC_LITERAL_CONVERSION = YES;
\t\t\t\tCLANG_WARN_OBJC_ROOT_CLASS = YES_ERROR;
\t\t\t\tCLANG_WARN_QUOTED_INCLUDE_IN_FRAMEWORK_HEADER = YES;
\t\t\t\tCLANG_WARN_RANGE_LOOP_ANALYSIS = YES;
\t\t\t\tCLANG_WARN_STRICT_PROTOTYPES = YES;
\t\t\t\tCLANG_WARN_SUSPICIOUS_MOVE = YES;
\t\t\t\tCLANG_WARN_UNREACHABLE_CODE = YES;
\t\t\t\tCLANG_WARN__DUPLICATE_METHOD_MATCH = YES;
\t\t\t\tENABLE_STRICT_OBJC_MSGSEND = YES;
\t\t\t\tGCC_C_LANGUAGE_STANDARD = gnu17;
\t\t\t\tGCC_NO_COMMON_BLOCKS = YES;
\t\t\t\tGCC_WARN_64_TO_32_BIT_CONVERSION = YES;
\t\t\t\tGCC_WARN_ABOUT_RETURN_TYPE = YES_ERROR;
\t\t\t\tGCC_WARN_UNDECLARED_SELECTOR = YES;
\t\t\t\tGCC_WARN_UNINITIALIZED_AUTOS = YES_AGGRESSIVE;
\t\t\t\tGCC_WARN_UNUSED_FUNCTION = YES;
\t\t\t\tGCC_WARN_UNUSED_VARIABLE = YES;
\t\t\t\tIPHONEOS_DEPLOYMENT_TARGET = 16.0;
\t\t\t\tMTL_FAST_MATH = YES;
\t\t\t\tSDKROOT = iphoneos;
\t\t\t\tSWIFT_VERSION = 5.0;
"""

    # XCBuildConfiguration
    add("/* Begin XCBuildConfiguration section */")
    add(f"\t\t{project_debug} /* Debug */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    add(project_common.rstrip("\n"))
    add("\t\t\t\tCOPY_PHASE_STRIP = NO;")
    add("\t\t\t\tDEBUG_INFORMATION_FORMAT = dwarf;")
    add("\t\t\t\tENABLE_TESTABILITY = YES;")
    add("\t\t\t\tGCC_DYNAMIC_NO_PIC = NO;")
    add("\t\t\t\tGCC_OPTIMIZATION_LEVEL = 0;")
    add("\t\t\t\tGCC_PREPROCESSOR_DEFINITIONS = (")
    add("\t\t\t\t\t\"DEBUG=1\",")
    add("\t\t\t\t\t\"$(inherited)\",")
    add("\t\t\t\t);")
    add("\t\t\t\tMTL_ENABLE_DEBUG_INFO = INCLUDE_SOURCE;")
    add("\t\t\t\tONLY_ACTIVE_ARCH = YES;")
    add("\t\t\t\tSWIFT_ACTIVE_COMPILATION_CONDITIONS = DEBUG;")
    add("\t\t\t\tSWIFT_OPTIMIZATION_LEVEL = \"-Onone\";")
    add("\t\t\t};")
    add("\t\t\tname = Debug;")
    add("\t\t};")

    add(f"\t\t{project_release} /* Release */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    add(project_common.rstrip("\n"))
    add("\t\t\t\tCOPY_PHASE_STRIP = NO;")
    add("\t\t\t\tDEBUG_INFORMATION_FORMAT = \"dwarf-with-dsym\";")
    add("\t\t\t\tENABLE_NS_ASSERTIONS = NO;")
    add("\t\t\t\tMTL_ENABLE_DEBUG_INFO = NO;")
    add("\t\t\t\tSWIFT_COMPILATION_MODE = wholemodule;")
    add("\t\t\t\tVALIDATE_PRODUCT = YES;")
    add("\t\t\t};")
    add("\t\t\tname = Release;")
    add("\t\t};")

    target_settings = """\t\t\t\tASSETCATALOG_COMPILER_APPICON_NAME = AppIcon;
\t\t\t\tCODE_SIGN_STYLE = Automatic;
\t\t\t\tCURRENT_PROJECT_VERSION = 1;
\t\t\t\tDEVELOPMENT_TEAM = "";
\t\t\t\tENABLE_PREVIEWS = YES;
\t\t\t\tGENERATE_INFOPLIST_FILE = NO;
\t\t\t\tINFOPLIST_FILE = LedSlave/Info.plist;
\t\t\t\tLD_RUNPATH_SEARCH_PATHS = (
\t\t\t\t\t"$(inherited)",
\t\t\t\t\t"@executable_path/Frameworks",
\t\t\t\t);
\t\t\t\tMARKETING_VERSION = 1.0.0;
\t\t\t\tPRODUCT_BUNDLE_IDENTIFIER = com.ledsync.slave.ios;
\t\t\t\tPRODUCT_NAME = "$(TARGET_NAME)";
\t\t\t\tSUPPORTED_PLATFORMS = "iphoneos iphonesimulator";
\t\t\t\tSUPPORTS_MACCATALYST = NO;
\t\t\t\tSUPPORTS_MAC_DESIGNED_FOR_IPHONE_IPAD = NO;
\t\t\t\tSWIFT_EMIT_LOC_STRINGS = NO;
\t\t\t\tTARGETED_DEVICE_FAMILY = 1;"""

    add(f"\t\t{target_debug} /* Debug */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    add(target_settings)
    add("\t\t\t};")
    add("\t\t\tname = Debug;")
    add("\t\t};")

    add(f"\t\t{target_release} /* Release */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    add(target_settings)
    add("\t\t\t\tVALIDATE_PRODUCT = YES;")
    add("\t\t\t};")
    add("\t\t\tname = Release;")
    add("\t\t};")
    add("/* End XCBuildConfiguration section */")
    add("")

    # XCConfigurationList
    add("/* Begin XCConfigurationList section */")
    add(f"\t\t{project_config_list} /* Build configuration list for PBXProject \"LedSlave\" */ = {{")
    add("\t\t\tisa = XCConfigurationList;")
    add("\t\t\tbuildConfigurations = (")
    add(f"\t\t\t\t{project_debug} /* Debug */,")
    add(f"\t\t\t\t{project_release} /* Release */,")
    add("\t\t\t);")
    add("\t\t\tdefaultConfigurationIsVisible = 0;")
    add("\t\t\tdefaultConfigurationName = Release;")
    add("\t\t};")
    add(f"\t\t{target_config_list} /* Build configuration list for PBXNativeTarget \"LedSlave\" */ = {{")
    add("\t\t\tisa = XCConfigurationList;")
    add("\t\t\tbuildConfigurations = (")
    add(f"\t\t\t\t{target_debug} /* Debug */,")
    add(f"\t\t\t\t{target_release} /* Release */,")
    add("\t\t\t);")
    add("\t\t\tdefaultConfigurationIsVisible = 0;")
    add("\t\t\tdefaultConfigurationName = Release;")
    add("\t\t};")
    add("/* End XCConfigurationList section */")
    add("")

    add("\t};")
    add(f"\trootObject = {project_id} /* Project object */;")
    add("}")

    out_dir = os.path.join(ROOT, "LedSlave.xcodeproj")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "project.pbxproj")
    with open(out_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    print(f"wrote {out_path} ({len(lines)} lines, {len(swift_files)} swift files)")


if __name__ == "__main__":
    main()
