import unreal


MENU_ENTRY_NAME = "B2UEBridge.ImportManifest"


def register():
    menus = unreal.ToolMenus.get()
    tools_menu = menus.find_menu("LevelEditor.MainMenu.Tools")
    if tools_menu is None:
        unreal.log_warning("B2UE Bridge: 找不到 Tools 菜单，跳过菜单注册。")
        return

    target_menu = tools_menu
    try:
        target_menu = tools_menu.add_sub_menu(
            "LevelEditor.MainMenu.Tools",
            "B2UEBridge",
            "B2UEBridge.SubMenu",
            "B2UE Bridge",
            "Blender 到 Unreal 的资产导入工具",
        )
    except Exception:
        target_menu = tools_menu

    entry = unreal.ToolMenuEntry(
        name=MENU_ENTRY_NAME,
        type=unreal.MultiBlockType.MENU_ENTRY,
        insert_position=unreal.ToolMenuInsert("", unreal.ToolMenuInsertType.DEFAULT),
    )
    entry.set_label("导入清单...")
    entry.set_tool_tip("选择 manifest 和 UE 目标文件夹后导入资产。")
    entry.set_string_command(
        unreal.ToolMenuStringCommandType.PYTHON,
        "",
        "from b2ue_bridge.importer import prompt_and_import_manifest; prompt_and_import_manifest()",
    )
    target_menu.add_menu_entry("B2UEBridge", entry)
    menus.refresh_all_widgets()
