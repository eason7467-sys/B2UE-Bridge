import unreal


def _startup():
    try:
        from b2ue_bridge import menu

        menu.register()
        unreal.log("B2UE Bridge: 菜单已注册。")
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 菜单注册失败: {exc}")


_startup()

