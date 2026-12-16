#include "ChildActorRefreshToolsModule.h"

#include "ChildActorRefreshService.h"
#include "Editor.h"
#include "Framework/Notifications/NotificationManager.h"
#include "Misc/MessageDialog.h"
#include "Styling/AppStyle.h"
#include "ToolMenus.h"
#include "Widgets/Notifications/SNotificationList.h"

#define LOCTEXT_NAMESPACE "ChildActorRefreshToolsModule"

DEFINE_LOG_CATEGORY_STATIC(LogChildActorRefreshToolsModule, Log, All);

namespace ChildActorRefreshToolsUI
{
static void ShowResultNotification(const FChildActorRefreshResult& Result, bool bForce)
{
    FString Message;
    SNotificationItem::ECompletionState State = SNotificationItem::CS_None;

    if (!Result.Errors.IsEmpty())
    {
        Message = FString::Printf(
            TEXT("%s未完成：%s"),
            bForce ? TEXT("强制重建") : TEXT("安全刷新"),
            *FString::Join(Result.Errors, TEXT("；")));
        State = SNotificationItem::CS_Fail;
    }
    else if (Result.bModified)
    {
        Message = FString::Printf(
            TEXT("%s完成：处理 %d 个根 Actor、%d 个 Child Actor 组件。可用 Ctrl+Z 撤销。"),
            bForce ? TEXT("强制重建") : TEXT("安全刷新"),
            Result.RootActorCount,
            Result.ChildComponentCount);
        State = SNotificationItem::CS_Success;
    }
    else
    {
        Message = Result.Warnings.IsEmpty()
            ? TEXT("没有可刷新的嵌套 Child Actor。")
            : FString::Join(Result.Warnings, TEXT("；"));
    }

    FNotificationInfo Info(FText::FromString(Message));
    Info.bFireAndForget = true;
    Info.ExpireDuration = Result.Errors.IsEmpty() ? 5.0f : 9.0f;
    if (TSharedPtr<SNotificationItem> Item = FSlateNotificationManager::Get().AddNotification(Info))
    {
        Item->SetCompletionState(State);
    }
}
}

void FChildActorRefreshToolsModule::StartupModule()
{
    UToolMenus::RegisterStartupCallback(
        FSimpleMulticastDelegate::FDelegate::CreateRaw(this, &FChildActorRefreshToolsModule::RegisterMenus));
}

void FChildActorRefreshToolsModule::ShutdownModule()
{
    UToolMenus::UnRegisterStartupCallback(this);
    UToolMenus::UnregisterOwner(this);
}

bool FChildActorRefreshToolsModule::CanExecuteRefresh() const
{
    FText Reason;
    return FChildActorRefreshService::CanOperateInCurrentEditor(Reason)
        && !FChildActorRefreshService::GetSelectedEditorActors().IsEmpty();
}

void FChildActorRefreshToolsModule::ExecuteSafeRefresh()
{
    const FChildActorRefreshResult Result = FChildActorRefreshService::SafeRefresh(
        FChildActorRefreshService::GetSelectedEditorActors());
    ChildActorRefreshToolsUI::ShowResultNotification(Result, false);
}

void FChildActorRefreshToolsModule::ExecuteForceRebuild()
{
    const EAppReturnType::Type Choice = FMessageDialog::Open(
        EAppMsgType::YesNo,
        LOCTEXT(
            "ForceRebuildWarning",
            "强制重建会清除选中边界内 Child Actor 的关卡实例覆盖，并恢复为当前蓝图默认值。\n\n"
            "顶层 Actor、组件相对变换和外部引用不会被替换；检测到外部挂接 Actor 时操作会自动取消。\n\n"
            "是否继续？"),
        LOCTEXT("ForceRebuildTitle", "强制重建嵌套蓝图"));
    if (Choice != EAppReturnType::Yes)
    {
        return;
    }

    const FChildActorRefreshResult Result = FChildActorRefreshService::ForceRebuild(
        FChildActorRefreshService::GetSelectedEditorActors(),
        true);
    ChildActorRefreshToolsUI::ShowResultNotification(Result, true);
}

void FChildActorRefreshToolsModule::RegisterMenus()
{
    FToolMenuOwnerScoped OwnerScoped(this);

    const FUIAction SafeAction(
        FExecuteAction::CreateRaw(this, &FChildActorRefreshToolsModule::ExecuteSafeRefresh),
        FCanExecuteAction::CreateRaw(this, &FChildActorRefreshToolsModule::CanExecuteRefresh));
    const FUIAction ForceAction(
        FExecuteAction::CreateRaw(this, &FChildActorRefreshToolsModule::ExecuteForceRebuild),
        FCanExecuteAction::CreateRaw(this, &FChildActorRefreshToolsModule::CanExecuteRefresh));
    const FSlateIcon RefreshIcon(FAppStyle::GetAppStyleSetName(), "Icons.Refresh");
    const FSlateIcon ForceIcon(FAppStyle::GetAppStyleSetName(), "Icons.Warning");

    auto AddMenuEntries = [&](UToolMenu* Menu)
    {
        if (!Menu)
        {
            return;
        }
        FToolMenuSection& Section = Menu->FindOrAddSection(
            "ChildActorRefreshTools",
            LOCTEXT("MenuSection", "嵌套蓝图刷新"));
        Section.AddMenuEntry(
            "ChildActorRefreshSafe",
            LOCTEXT("SafeMenuLabel", "安全刷新选中嵌套蓝图"),
            LOCTEXT("SafeMenuTooltip", "递归重跑构造脚本，并尽量保留 Child Actor 的实例属性。"),
            RefreshIcon,
            SafeAction);
        Section.AddMenuEntry(
            "ChildActorRefreshForce",
            LOCTEXT("ForceMenuLabel", "强制重建选中嵌套蓝图"),
            LOCTEXT("ForceMenuTooltip", "清除旧 Child Actor 实例缓存，并按当前蓝图默认值重新创建。"),
            ForceIcon,
            ForceAction);
    };

    AddMenuEntries(UToolMenus::Get()->ExtendMenu("LevelEditor.MainMenu.Tools"));
    AddMenuEntries(UToolMenus::Get()->ExtendMenu("LevelEditor.ActorContextMenu"));

    if (UToolMenu* ToolbarMenu = UToolMenus::Get()->ExtendMenu("LevelEditor.LevelEditorToolBar.User"))
    {
        FToolMenuSection& Section = ToolbarMenu->FindOrAddSection("ChildActorRefreshTools");
        Section.AddEntry(FToolMenuEntry::InitToolBarButton(
            "ChildActorRefreshSafeToolbar",
            SafeAction,
            LOCTEXT("SafeToolbarLabel", "安全刷新"),
            LOCTEXT("SafeToolbarTooltip", "安全刷新选中 Actor 的嵌套 Child Actor。"),
            RefreshIcon));
        Section.AddEntry(FToolMenuEntry::InitToolBarButton(
            "ChildActorRefreshForceToolbar",
            ForceAction,
            LOCTEXT("ForceToolbarLabel", "强制重建"),
            LOCTEXT("ForceToolbarTooltip", "清除缓存并重建选中 Actor 的嵌套 Child Actor。"),
            ForceIcon));
    }

    UE_LOG(LogChildActorRefreshToolsModule, Display, TEXT("已注册工具栏、工具菜单和 Actor 右键菜单。"));
}

#undef LOCTEXT_NAMESPACE

IMPLEMENT_MODULE(FChildActorRefreshToolsModule, ChildActorRefreshTools)
