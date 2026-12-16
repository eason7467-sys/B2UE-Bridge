#pragma once

#include "GameFramework/Actor.h"

#include "ChildActorRefreshNestedTestActor.generated.h"

class UChildActorComponent;
class USceneComponent;

/** Native two-level Child Actor tree used only by editor automation tests. */
UCLASS(NotBlueprintable, NotPlaceable)
class AChildActorRefreshNestedTestActor final : public AActor
{
    GENERATED_BODY()

public:
    AChildActorRefreshNestedTestActor();

    UChildActorComponent* GetNestedChildComponent() const { return NestedChildComponent; }

private:
    UPROPERTY()
    TObjectPtr<USceneComponent> TestRoot;

    UPROPERTY()
    TObjectPtr<UChildActorComponent> NestedChildComponent;
};
