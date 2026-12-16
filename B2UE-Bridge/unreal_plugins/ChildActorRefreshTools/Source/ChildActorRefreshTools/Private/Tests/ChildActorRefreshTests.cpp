#if WITH_DEV_AUTOMATION_TESTS

#include "ChildActorRefreshService.h"
#include "Tests/ChildActorRefreshNestedTestActor.h"

#include "Components/ChildActorComponent.h"
#include "Components/SceneComponent.h"
#include "Editor.h"
#include "Engine/StaticMeshActor.h"
#include "GameFramework/Actor.h"
#include "Misc/AutomationTest.h"
#include "Tests/AutomationEditorCommon.h"

namespace ChildActorRefreshTests
{
struct FFixture
{
    UWorld* World = nullptr;
    AActor* Owner = nullptr;
    USceneComponent* Root = nullptr;
    UChildActorComponent* Component = nullptr;

    bool Create(TSubclassOf<AActor> ChildClass = AStaticMeshActor::StaticClass())
    {
        World = FAutomationEditorCommonUtils::CreateNewMap();
        if (!World)
        {
            return false;
        }

        Owner = World->SpawnActor<AActor>();
        if (!Owner)
        {
            return false;
        }

        Root = NewObject<USceneComponent>(Owner, TEXT("TestRoot"));
        Owner->SetRootComponent(Root);
        Owner->AddInstanceComponent(Root);
        Root->RegisterComponent();

        Component = NewObject<UChildActorComponent>(Owner, TEXT("TestChildActor"));
        Component->SetupAttachment(Root);
        Component->SetRelativeLocation(FVector(125.0, -75.0, 20.0));
        Component->SetChildActorClass(ChildClass);
        Owner->AddInstanceComponent(Component);
        Component->RegisterComponent();
        return Component->GetChildActor() != nullptr;
    }
};
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorSafeRefreshTest,
    "ChildActorRefreshTools.SafeRefresh.PreservesInstance",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorSafeRefreshTest::RunTest(const FString& Parameters)
{
    using namespace ChildActorRefreshTests;
    FFixture Fixture;
    if (!TestTrue(TEXT("Fixture created"), Fixture.Create()))
    {
        return false;
    }

    AActor* OriginalChild = Fixture.Component->GetChildActor();
    OriginalChild->Tags.Add(TEXT("InstanceOverride"));
    const FTransform OriginalOwnerTransform(FRotator(0.0, 15.0, 0.0), FVector(100.0, 200.0, 300.0));
    Fixture.Owner->SetActorTransform(OriginalOwnerTransform);

    const FChildActorRefreshResult Result = FChildActorRefreshService::SafeRefresh({Fixture.Owner});
    TestTrue(TEXT("Safe refresh modified actors"), Result.bModified);
    TestEqual(TEXT("No errors"), Result.Errors.Num(), 0);
    TestEqual(TEXT("Child actor instance remains"), Fixture.Component->GetChildActor(), OriginalChild);
    TestTrue(TEXT("Instance tag remains"), OriginalChild->Tags.Contains(TEXT("InstanceOverride")));
    TestTrue(TEXT("Top actor transform remains"), Fixture.Owner->GetActorTransform().Equals(OriginalOwnerTransform));
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorForceRebuildTest,
    "ChildActorRefreshTools.ForceRebuild.DiscardsInstanceCache",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorForceRebuildTest::RunTest(const FString& Parameters)
{
    using namespace ChildActorRefreshTests;
    FFixture Fixture;
    if (!TestTrue(TEXT("Fixture created"), Fixture.Create()))
    {
        return false;
    }

    AActor* OriginalChild = Fixture.Component->GetChildActor();
    OriginalChild->Tags.Add(TEXT("InstanceOverride"));
    Fixture.Owner->Tags.Add(TEXT("TopActorTag"));
    Fixture.Owner->SetFolderPath(TEXT("ChildActorRefreshTests"));
    AActor* const OriginalOwner = Fixture.Owner;
    const FTransform OriginalComponentTransform = Fixture.Component->GetRelativeTransform();
    const FTransform OriginalOwnerTransform(FRotator(0.0, 25.0, 0.0), FVector(-400.0, 500.0, 60.0));
    Fixture.Owner->SetActorTransform(OriginalOwnerTransform);

    const FChildActorRefreshResult Result = FChildActorRefreshService::ForceRebuild({Fixture.Owner}, true);
    AActor* NewChild = Fixture.Component->GetChildActor();
    TestTrue(TEXT("Force rebuild modified actors"), Result.bModified);
    TestEqual(TEXT("No errors"), Result.Errors.Num(), 0);
    TestNotNull(TEXT("New child exists"), NewChild);
    TestTrue(TEXT("Child actor was replaced"), NewChild != OriginalChild);
    TestFalse(TEXT("Instance tag was discarded"), NewChild->Tags.Contains(TEXT("InstanceOverride")));
    TestEqual(TEXT("Top actor pointer remains"), Fixture.Owner, OriginalOwner);
    TestTrue(TEXT("Top actor tag remains"), Fixture.Owner->Tags.Contains(TEXT("TopActorTag")));
    TestEqual(TEXT("Top actor folder remains"), Fixture.Owner->GetFolderPath(), FName(TEXT("ChildActorRefreshTests")));
    TestTrue(TEXT("Component transform remains"), Fixture.Component->GetRelativeTransform().Equals(OriginalComponentTransform));
    TestTrue(TEXT("Top actor transform remains"), Fixture.Owner->GetActorTransform().Equals(OriginalOwnerTransform));

    TestTrue(TEXT("Single undo succeeds"), GEditor && GEditor->UndoTransaction());
    TestNotNull(TEXT("Child actor exists after undo"), Fixture.Component->GetChildActor());
    TestTrue(TEXT("Instance override returns after undo"), Fixture.Component->GetChildActor()->Tags.Contains(TEXT("InstanceOverride")));
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorForceRebuildBlocksExternalAttachmentTest,
    "ChildActorRefreshTools.ForceRebuild.BlocksExternalAttachment",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorForceRebuildBlocksExternalAttachmentTest::RunTest(const FString& Parameters)
{
    using namespace ChildActorRefreshTests;
    FFixture Fixture;
    if (!TestTrue(TEXT("Fixture created"), Fixture.Create()))
    {
        return false;
    }

    AActor* OriginalChild = Fixture.Component->GetChildActor();
    AActor* ExternalActor = Fixture.World->SpawnActor<AStaticMeshActor>();
    TestNotNull(TEXT("External actor created"), ExternalActor);
    ExternalActor->AttachToActor(OriginalChild, FAttachmentTransformRules::KeepWorldTransform);

    const FChildActorRefreshResult Result = FChildActorRefreshService::ForceRebuild({Fixture.Owner}, true);
    TestFalse(TEXT("Operation did not modify"), Result.bModified);
    TestTrue(TEXT("External attachment reported"), !Result.Errors.IsEmpty());
    TestEqual(TEXT("Original child remains"), Fixture.Component->GetChildActor(), OriginalChild);
    TestEqual(TEXT("External attachment remains"), ExternalActor->GetAttachParentActor(), OriginalChild);
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorForceRebuildDeduplicatesParentChildSelectionTest,
    "ChildActorRefreshTools.ForceRebuild.DeduplicatesParentChildSelection",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorForceRebuildDeduplicatesParentChildSelectionTest::RunTest(const FString& Parameters)
{
    using namespace ChildActorRefreshTests;
    FFixture Fixture;
    if (!TestTrue(TEXT("Fixture created"), Fixture.Create()))
    {
        return false;
    }

    AActor* OriginalChild = Fixture.Component->GetChildActor();
    const FChildActorRefreshResult Result = FChildActorRefreshService::ForceRebuild(
        {Fixture.Owner, OriginalChild},
        true);
    TestTrue(TEXT("Operation modified"), Result.bModified);
    TestEqual(TEXT("Parent and child collapse to one root"), Result.RootActorCount, 1);
    TestEqual(TEXT("Component rebuilt once"), Result.ChildComponentCount, 1);
    TestTrue(TEXT("Child was replaced"), Fixture.Component->GetChildActor() != OriginalChild);
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorRefreshNoTargetsTest,
    "ChildActorRefreshTools.Validation.NoChildActorsDoesNothing",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorRefreshNoTargetsTest::RunTest(const FString& Parameters)
{
    UWorld* World = FAutomationEditorCommonUtils::CreateNewMap();
    AActor* PlainActor = World ? World->SpawnActor<AActor>() : nullptr;
    if (!TestNotNull(TEXT("Plain actor created"), PlainActor))
    {
        return false;
    }

    const FChildActorRefreshResult SafeResult = FChildActorRefreshService::SafeRefresh({PlainActor});
    const FChildActorRefreshResult ForceResult = FChildActorRefreshService::ForceRebuild({PlainActor}, true);
    TestFalse(TEXT("Safe refresh leaves actor unchanged"), SafeResult.bModified);
    TestFalse(TEXT("Force rebuild leaves actor unchanged"), ForceResult.bModified);
    TestTrue(TEXT("Safe refresh reports no target"), !SafeResult.Warnings.IsEmpty());
    TestTrue(TEXT("Force rebuild reports no target"), !ForceResult.Warnings.IsEmpty());
    return true;
}

IMPLEMENT_SIMPLE_AUTOMATION_TEST(
    FChildActorForceRebuildNestedTreeTest,
    "ChildActorRefreshTools.ForceRebuild.RecreatesNestedTree",
    EAutomationTestFlags::EditorContext | EAutomationTestFlags::EngineFilter)

bool FChildActorForceRebuildNestedTreeTest::RunTest(const FString& Parameters)
{
    using namespace ChildActorRefreshTests;
    FFixture Fixture;
    if (!TestTrue(TEXT("Nested fixture created"), Fixture.Create(AChildActorRefreshNestedTestActor::StaticClass())))
    {
        return false;
    }

    AChildActorRefreshNestedTestActor* OriginalFirstLevel =
        Cast<AChildActorRefreshNestedTestActor>(Fixture.Component->GetChildActor());
    if (!TestNotNull(TEXT("First-level child exists"), OriginalFirstLevel))
    {
        return false;
    }
    AActor* OriginalSecondLevel = OriginalFirstLevel->GetNestedChildComponent()->GetChildActor();
    if (!TestNotNull(TEXT("Second-level child exists"), OriginalSecondLevel))
    {
        return false;
    }

    const FChildActorRefreshResult Result = FChildActorRefreshService::ForceRebuild({Fixture.Owner}, true);
    AChildActorRefreshNestedTestActor* NewFirstLevel =
        Cast<AChildActorRefreshNestedTestActor>(Fixture.Component->GetChildActor());
    TestTrue(TEXT("Nested rebuild modified"), Result.bModified);
    TestTrue(TEXT("First-level child replaced"), NewFirstLevel && NewFirstLevel != OriginalFirstLevel);
    TestNotNull(TEXT("Nested child component recreated"), NewFirstLevel ? NewFirstLevel->GetNestedChildComponent() : nullptr);
    AActor* NewSecondLevel = NewFirstLevel && NewFirstLevel->GetNestedChildComponent()
        ? NewFirstLevel->GetNestedChildComponent()->GetChildActor()
        : nullptr;
    TestNotNull(TEXT("Second-level child recreated"), NewSecondLevel);
    TestTrue(TEXT("Second-level child replaced"), NewSecondLevel && NewSecondLevel != OriginalSecondLevel);
    TestEqual(TEXT("Only direct boundary rebuilt"), Result.ChildComponentCount, 1);
    return true;
}

#endif
