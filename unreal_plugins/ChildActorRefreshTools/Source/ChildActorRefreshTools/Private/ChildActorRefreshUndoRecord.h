#pragma once

#include "Components/ChildActorComponent.h"
#include "CoreMinimal.h"
#include "UObject/Object.h"

#include "ChildActorRefreshUndoRecord.generated.h"

/**
 * Transaction helper that restores Child Actor instance data on undo and
 * reapplies the clean class-default rebuild on redo.
 */
UCLASS(Transient)
class UChildActorRefreshUndoRecord final : public UObject
{
    GENERATED_BODY()

public:
    void Initialize(const TArray<UChildActorComponent*>& InComponents);
    void SetRebuildApplied(bool bInRebuildApplied);

    virtual void PostEditUndo() override;

private:
    void ApplySavedState();
    void ApplyDefaultState();
    void FinishRefresh() const;

    UPROPERTY()
    bool bRebuildApplied = false;

    UPROPERTY()
    TArray<TWeakObjectPtr<UChildActorComponent>> Components;

    UPROPERTY()
    TArray<TSubclassOf<AActor>> ChildActorClasses;

    UPROPERTY()
    TArray<FTransform> RelativeTransforms;

    UPROPERTY()
    TArray<TObjectPtr<AActor>> SavedActorTemplates;

    TArray<TSharedPtr<FChildActorComponentInstanceData>> SavedInstanceData;
};
