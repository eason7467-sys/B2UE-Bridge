#include "Tests/ChildActorRefreshNestedTestActor.h"

#include "Components/ChildActorComponent.h"
#include "Components/SceneComponent.h"
#include "Engine/StaticMeshActor.h"

AChildActorRefreshNestedTestActor::AChildActorRefreshNestedTestActor()
{
    TestRoot = CreateDefaultSubobject<USceneComponent>(TEXT("TestRoot"));
    SetRootComponent(TestRoot);

    NestedChildComponent = CreateDefaultSubobject<UChildActorComponent>(TEXT("NestedChildActor"));
    NestedChildComponent->SetupAttachment(TestRoot);
    NestedChildComponent->SetChildActorClass(AStaticMeshActor::StaticClass());
}
