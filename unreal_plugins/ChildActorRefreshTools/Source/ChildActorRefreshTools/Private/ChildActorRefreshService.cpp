#include "ChildActorRefreshService.h"

#include "ChildActorRefreshUndoRecord.h"

#include "Components/ChildActorComponent.h"
#include "Editor.h"
#include "Engine/Selection.h"
#include "Engine/World.h"
#include "GameFramework/Actor.h"
#include "ScopedTransaction.h"
#include "UObject/StrongObjectPtr.h"

#define LOCTEXT_NAMESPACE "ChildActorRefreshService"

DEFINE_LOG_CATEGORY_STATIC(LogChildActorRefreshTools, Log, All);

namespace ChildActorRefresh
{
static TArray<TStrongObjectPtr<UChildActorRefreshUndoRecord>> UndoRecords;

static bool IsUsableEditorActor(const AActor* Actor, const UWorld* EditorWorld)
{
    return IsValid(Actor)
        && Actor->GetWorld() == EditorWorld
        && Actor->GetWorld()->WorldType == EWorldType::Editor
        && !Actor->HasAnyFlags(RF_ClassDefaultObject | RF_ArchetypeObject | RF_Transient);
}

static TArray<AActor*> NormalizeRoots(const TArray<AActor*>& Actors, FChildActorRefreshResult& Result)
{
    Result.InputActorCount = Actors.Num();

    UWorld* EditorWorld = GEditor ? GEditor->GetEditorWorldContext().World() : nullptr;
    TSet<AActor*> ValidActors;
    for (AActor* Actor : Actors)
    {
        if (IsUsableEditorActor(Actor, EditorWorld))
        {
            ValidActors.Add(Actor);
        }
        else if (Actor)
        {
            Result.Warnings.Add(FString::Printf(TEXT("已跳过非编辑器关卡 Actor：%s"), *Actor->GetName()));
        }
    }

    TArray<AActor*> Roots;
    for (AActor* Actor : ValidActors)
    {
        bool bHasSelectedAncestor = false;
        for (AActor* Parent = Actor->GetParentActor(); Parent; Parent = Parent->GetParentActor())
        {
            if (ValidActors.Contains(Parent))
            {
                bHasSelectedAncestor = true;
                break;
            }
        }
        if (!bHasSelectedAncestor)
        {
            Roots.Add(Actor);
        }
    }

    Roots.Sort([](const AActor& Left, const AActor& Right)
    {
        return Left.GetPathName() < Right.GetPathName();
    });
    Result.RootActorCount = Roots.Num();
    return Roots;
}

static void GetDirectChildActorComponents(AActor* Actor, TArray<UChildActorComponent*>& OutComponents)
{
    if (!IsValid(Actor))
    {
        return;
    }

    TInlineComponentArray<UChildActorComponent*> Components(Actor);
    for (UChildActorComponent* Component : Components)
    {
        if (IsValid(Component))
        {
            OutComponents.Add(Component);
        }
    }
}

static void CollectActorTreePostOrder(
    AActor* Actor,
    TArray<TWeakObjectPtr<AActor>>& OutActors,
    TSet<AActor*>& Visited,
    int32& ChildComponentCount)
{
    if (!IsValid(Actor) || Visited.Contains(Actor))
    {
        return;
    }
    Visited.Add(Actor);

    TArray<UChildActorComponent*> Components;
    GetDirectChildActorComponents(Actor, Components);
    ChildComponentCount += Components.Num();
    for (UChildActorComponent* Component : Components)
    {
        if (AActor* ChildActor = Component->GetChildActor())
        {
            CollectActorTreePostOrder(ChildActor, OutActors, Visited, ChildComponentCount);
        }
    }
    OutActors.Add(Actor);
}

static void AddForceTargetsForRoot(AActor* Root, TSet<UChildActorComponent*>& OutTargets)
{
    if (!IsValid(Root))
    {
        return;
    }

    // Selecting a spawned child means "refresh this child boundary".
    if (UChildActorComponent* ParentComponent = Cast<UChildActorComponent>(Root->GetParentComponent()))
    {
        OutTargets.Add(ParentComponent);
        return;
    }

    TArray<UChildActorComponent*> Components;
    GetDirectChildActorComponents(Root, Components);
    for (UChildActorComponent* Component : Components)
    {
        OutTargets.Add(Component);
    }
}

static void FindExternalAttachmentsRecursive(
    AActor* ChildActor,
    TSet<AActor*>& Visited,
    TArray<FString>& OutActorLabels)
{
    if (!IsValid(ChildActor) || Visited.Contains(ChildActor))
    {
        return;
    }
    Visited.Add(ChildActor);

    TArray<UChildActorComponent*> ChildComponents;
    GetDirectChildActorComponents(ChildActor, ChildComponents);
    TSet<AActor*> InternalChildren;
    for (UChildActorComponent* Component : ChildComponents)
    {
        if (AActor* NestedChild = Component->GetChildActor())
        {
            InternalChildren.Add(NestedChild);
            FindExternalAttachmentsRecursive(NestedChild, Visited, OutActorLabels);
        }
    }

    TArray<AActor*> AttachedActors;
    ChildActor->GetAttachedActors(AttachedActors, true, false);
    for (AActor* AttachedActor : AttachedActors)
    {
        if (IsValid(AttachedActor) && !InternalChildren.Contains(AttachedActor))
        {
#if WITH_EDITOR
            OutActorLabels.AddUnique(AttachedActor->GetActorLabel());
#else
            OutActorLabels.AddUnique(AttachedActor->GetName());
#endif
        }
    }
}

static FString JoinFirstItems(const TArray<FString>& Items, int32 MaxItems)
{
    TArray<FString> DisplayItems;
    for (int32 Index = 0; Index < Items.Num() && Index < MaxItems; ++Index)
    {
        DisplayItems.Add(Items[Index]);
    }
    FString Result = FString::Join(DisplayItems, TEXT("、"));
    if (Items.Num() > MaxItems)
    {
        Result += FString::Printf(TEXT(" 等 %d 项"), Items.Num());
    }
    return Result;
}
}

TArray<AActor*> FChildActorRefreshService::GetSelectedEditorActors()
{
    TArray<AActor*> Actors;
    if (!GEditor || !GEditor->GetSelectedActors())
    {
        return Actors;
    }

    for (FSelectionIterator Iterator(*GEditor->GetSelectedActors()); Iterator; ++Iterator)
    {
        if (AActor* Actor = Cast<AActor>(*Iterator))
        {
            Actors.Add(Actor);
        }
    }
    return Actors;
}

bool FChildActorRefreshService::CanOperateInCurrentEditor(FText& OutReason)
{
    if (!GEditor)
    {
        OutReason = LOCTEXT("NoEditor", "编辑器当前不可用。");
        return false;
    }
    if (GEditor->PlayWorld != nullptr)
    {
        OutReason = LOCTEXT("PlayWorldActive", "请先停止运行或模拟，再刷新嵌套蓝图。");
        return false;
    }
    UWorld* World = GEditor->GetEditorWorldContext().World();
    if (!World || World->WorldType != EWorldType::Editor)
    {
        OutReason = LOCTEXT("NoEditorWorld", "当前不是可修改的编辑器关卡。");
        return false;
    }
    OutReason = FText::GetEmpty();
    return true;
}

FChildActorRefreshResult FChildActorRefreshService::SafeRefresh(const TArray<AActor*>& Actors)
{
    FChildActorRefreshResult Result;
    FText Reason;
    if (!CanOperateInCurrentEditor(Reason))
    {
        Result.Errors.Add(Reason.ToString());
        return Result;
    }

    const TArray<AActor*> Roots = ChildActorRefresh::NormalizeRoots(Actors, Result);
    TArray<TWeakObjectPtr<AActor>> PostOrderActors;
    TSet<AActor*> Visited;
    for (AActor* Root : Roots)
    {
        ChildActorRefresh::CollectActorTreePostOrder(
            Root,
            PostOrderActors,
            Visited,
            Result.ChildComponentCount);
    }

    if (Roots.IsEmpty() || Result.ChildComponentCount == 0)
    {
        Result.Warnings.Add(TEXT("选中项中没有可刷新的 Child Actor。"));
        return Result;
    }

    const FScopedTransaction Transaction(LOCTEXT("SafeRefreshTransaction", "安全刷新嵌套 Child Actor"));
    for (const TWeakObjectPtr<AActor>& WeakActor : PostOrderActors)
    {
        if (AActor* Actor = WeakActor.Get())
        {
            Actor->Modify();
        }
    }

    for (const TWeakObjectPtr<AActor>& WeakActor : PostOrderActors)
    {
        if (AActor* Actor = WeakActor.Get())
        {
            Actor->RerunConstructionScripts();
            Actor->MarkPackageDirty();
            ++Result.RefreshedActorCount;
        }
    }

    Result.bModified = Result.RefreshedActorCount > 0;
    UE_LOG(
        LogChildActorRefreshTools,
        Display,
        TEXT("安全刷新完成：根 Actor=%d，Child Actor 组件=%d，刷新 Actor=%d"),
        Result.RootActorCount,
        Result.ChildComponentCount,
        Result.RefreshedActorCount);

    GEditor->RedrawLevelEditingViewports(true);
    GEditor->NoteSelectionChange();
    return Result;
}

FChildActorRefreshResult FChildActorRefreshService::ForceRebuild(
    const TArray<AActor*>& Actors,
    bool bBlockExternalAttachments)
{
    FChildActorRefreshResult Result;
    FText Reason;
    if (!CanOperateInCurrentEditor(Reason))
    {
        Result.Errors.Add(Reason.ToString());
        return Result;
    }

    const TArray<AActor*> Roots = ChildActorRefresh::NormalizeRoots(Actors, Result);
    TSet<UChildActorComponent*> TargetSet;
    for (AActor* Root : Roots)
    {
        ChildActorRefresh::AddForceTargetsForRoot(Root, TargetSet);
    }

    TArray<UChildActorComponent*> Targets = TargetSet.Array();
    Targets.Sort([](const UChildActorComponent& Left, const UChildActorComponent& Right)
    {
        return Left.GetPathName() < Right.GetPathName();
    });
    Result.ChildComponentCount = Targets.Num();

    if (Roots.IsEmpty() || Targets.IsEmpty())
    {
        Result.Warnings.Add(TEXT("选中项中没有可强制重建的 Child Actor。"));
        return Result;
    }

    TArray<FString> ExternalAttachments;
    for (UChildActorComponent* Component : Targets)
    {
        if (!IsValid(Component) || !Component->GetChildActorClass())
        {
            Result.Errors.Add(FString::Printf(
                TEXT("Child Actor 组件无效或缺少类：%s"),
                *GetPathNameSafe(Component)));
            continue;
        }

        if (!Component->IsRegistered())
        {
            Result.Errors.Add(FString::Printf(
                TEXT("Child Actor 组件尚未注册：%s"),
                *Component->GetPathName()));
            continue;
        }

        if (bBlockExternalAttachments)
        {
            TSet<AActor*> Visited;
            ChildActorRefresh::FindExternalAttachmentsRecursive(
                Component->GetChildActor(),
                Visited,
                ExternalAttachments);
        }
    }

    if (!ExternalAttachments.IsEmpty())
    {
        Result.Errors.Add(FString::Printf(
            TEXT("检测到挂接在子 Actor 上的外部 Actor，已取消全部重建：%s"),
            *ChildActorRefresh::JoinFirstItems(ExternalAttachments, 8)));
    }

    if (!Result.Errors.IsEmpty())
    {
        UE_LOG(
            LogChildActorRefreshTools,
            Warning,
            TEXT("强制重建预检未通过：%s"),
            *FString::Join(Result.Errors, TEXT(" | ")));
        return Result;
    }

    UChildActorRefreshUndoRecord* UndoRecord = NewObject<UChildActorRefreshUndoRecord>(
        GetTransientPackage(),
        NAME_None,
        RF_Transactional);
    UndoRecord->Initialize(Targets);

    const FScopedTransaction Transaction(LOCTEXT("ForceRebuildTransaction", "强制重建嵌套 Child Actor"));
    UndoRecord->Modify();
    UndoRecord->SetRebuildApplied(true);
    ChildActorRefresh::UndoRecords.Add(TStrongObjectPtr<UChildActorRefreshUndoRecord>(UndoRecord));

    for (UChildActorComponent* Component : Targets)
    {
        AActor* Owner = Component->GetOwner();
        const TSubclassOf<AActor> SavedClass = Component->GetChildActorClass();
        const FTransform SavedRelativeTransform = Component->GetRelativeTransform();

        if (Owner)
        {
            Owner->Modify();
        }
        Component->Modify();
        if (AActor* ExistingChild = Component->GetChildActor())
        {
            ExistingChild->Modify();
        }

        // Changing class to null first is intentional. Destroy/Create alone
        // restores CachedInstanceData and can reproduce the stale transform.
        Component->SetChildActorClass(nullptr);
        Component->SetRelativeTransform(SavedRelativeTransform);
        Component->SetChildActorClass(SavedClass);
        Component->SetRelativeTransform(SavedRelativeTransform);

        if (AActor* NewChild = Component->GetChildActor())
        {
            NewChild->Modify();
            ++Result.RefreshedActorCount;
        }
        else
        {
            Result.Errors.Add(FString::Printf(
                TEXT("未能重新创建 Child Actor：%s"),
                *Component->GetPathName()));
        }

        if (Owner)
        {
            Owner->MarkPackageDirty();
        }
    }

    Result.bModified = Result.RefreshedActorCount > 0;
    if (Result.Errors.IsEmpty())
    {
        UE_LOG(
            LogChildActorRefreshTools,
            Display,
            TEXT("强制重建完成：根 Actor=%d，重建组件=%d，成功=%d，错误=0"),
            Result.RootActorCount,
            Result.ChildComponentCount,
            Result.RefreshedActorCount);
    }
    else
    {
        UE_LOG(
            LogChildActorRefreshTools,
            Warning,
            TEXT("强制重建部分完成：根 Actor=%d，重建组件=%d，成功=%d，错误=%d"),
            Result.RootActorCount,
            Result.ChildComponentCount,
            Result.RefreshedActorCount,
            Result.Errors.Num());
    }

    GEditor->RedrawLevelEditingViewports(true);
    GEditor->NoteSelectionChange();
    return Result;
}

#undef LOCTEXT_NAMESPACE
