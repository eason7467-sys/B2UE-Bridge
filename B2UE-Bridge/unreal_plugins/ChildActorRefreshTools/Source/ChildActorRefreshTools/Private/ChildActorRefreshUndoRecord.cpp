#include "ChildActorRefreshUndoRecord.h"

#include "Components/SceneComponent.h"
#include "Editor.h"
#include "ComponentInstanceDataCache.h"
#include "GameFramework/Actor.h"
#include "UObject/UObjectGlobals.h"

DEFINE_LOG_CATEGORY_STATIC(LogChildActorRefreshUndo, Log, All);

void UChildActorRefreshUndoRecord::Initialize(const TArray<UChildActorComponent*>& InComponents)
{
    Components.Reset(InComponents.Num());
    ChildActorClasses.Reset(InComponents.Num());
    RelativeTransforms.Reset(InComponents.Num());
    SavedActorTemplates.Reset(InComponents.Num());
    SavedInstanceData.Reset(InComponents.Num());

    for (UChildActorComponent* Component : InComponents)
    {
        Components.Add(Component);
        ChildActorClasses.Add(Component ? Component->GetChildActorClass() : nullptr);
        RelativeTransforms.Add(Component ? Component->GetRelativeTransform() : FTransform::Identity);
        AActor* ExistingChildActor = Component ? Component->GetChildActor() : nullptr;
        AActor* SavedTemplate = ExistingChildActor
            ? DuplicateObject<AActor>(ExistingChildActor, this)
            : nullptr;
        if (SavedTemplate && SavedTemplate->GetRootComponent())
        {
            // A duplicated child actor inherits the source root's attachment
            // pointer. Clear it so the undo snapshot never keeps a level alive.
            SavedTemplate->GetRootComponent()->DetachFromComponent(
                FDetachmentTransformRules::KeepRelativeTransform);
        }
        SavedActorTemplates.Add(SavedTemplate);
        if (Component)
        {
            SavedInstanceData.Add(MakeShared<FChildActorComponentInstanceData>(Component));
        }
        else
        {
            SavedInstanceData.Add(nullptr);
        }
    }
}

void UChildActorRefreshUndoRecord::SetRebuildApplied(bool bInRebuildApplied)
{
    bRebuildApplied = bInRebuildApplied;
}

void UChildActorRefreshUndoRecord::PostEditUndo()
{
    Super::PostEditUndo();
    UE_LOG(
        LogChildActorRefreshUndo,
        Display,
        TEXT("嵌套蓝图刷新事务：%s"),
        bRebuildApplied ? TEXT("重做强制重建") : TEXT("恢复重建前实例"));
    if (bRebuildApplied)
    {
        ApplyDefaultState();
    }
    else
    {
        ApplySavedState();
    }
    FinishRefresh();
}

void UChildActorRefreshUndoRecord::ApplySavedState()
{
    for (int32 Index = 0; Index < Components.Num(); ++Index)
    {
        UChildActorComponent* Component = Components[Index].Get();
        if (!IsValid(Component) || !ChildActorClasses.IsValidIndex(Index))
        {
            continue;
        }

        Component->SetChildActorClass(nullptr);
        Component->SetRelativeTransform(RelativeTransforms[Index]);
        AActor* SavedTemplate = SavedActorTemplates.IsValidIndex(Index)
            ? SavedActorTemplates[Index].Get()
            : nullptr;
        Component->SetChildActorClass(ChildActorClasses[Index], SavedTemplate);
        Component->SetRelativeTransform(RelativeTransforms[Index]);

        if (SavedInstanceData.IsValidIndex(Index) && SavedInstanceData[Index].IsValid())
        {
            Component->ApplyComponentInstanceData(
                SavedInstanceData[Index].Get(),
                ECacheApplyPhase::PostSimpleConstructionScript);
            Component->ApplyComponentInstanceData(
                SavedInstanceData[Index].Get(),
                ECacheApplyPhase::PostUserConstructionScript);
        }

        if (AActor* Owner = Component->GetOwner())
        {
            Owner->MarkPackageDirty();
        }
    }
}

void UChildActorRefreshUndoRecord::ApplyDefaultState()
{
    for (int32 Index = 0; Index < Components.Num(); ++Index)
    {
        UChildActorComponent* Component = Components[Index].Get();
        if (!IsValid(Component) || !ChildActorClasses.IsValidIndex(Index))
        {
            continue;
        }

        Component->SetChildActorClass(nullptr);
        Component->SetRelativeTransform(RelativeTransforms[Index]);
        Component->SetChildActorClass(ChildActorClasses[Index]);
        Component->SetRelativeTransform(RelativeTransforms[Index]);

        if (AActor* Owner = Component->GetOwner())
        {
            Owner->MarkPackageDirty();
        }
    }
}

void UChildActorRefreshUndoRecord::FinishRefresh() const
{
    if (GEditor)
    {
        GEditor->RedrawLevelEditingViewports(true);
        GEditor->NoteSelectionChange();
    }
}
