#pragma once

#include "CoreMinimal.h"

class AActor;

struct CHILDACTORREFRESHTOOLS_API FChildActorRefreshResult
{
    int32 InputActorCount = 0;
    int32 RootActorCount = 0;
    int32 ChildComponentCount = 0;
    int32 RefreshedActorCount = 0;
    bool bModified = false;
    TArray<FString> Warnings;
    TArray<FString> Errors;
};

/** Editor-only operations used by the UI and automation tests. */
class CHILDACTORREFRESHTOOLS_API FChildActorRefreshService
{
public:
    /** Returns the currently selected editor-world actors. */
    static TArray<AActor*> GetSelectedEditorActors();

    /** Explains why refresh operations cannot run in the current editor state. */
    static bool CanOperateInCurrentEditor(FText& OutReason);

    /** Re-runs construction scripts deepest-first and keeps child instance data. */
    static FChildActorRefreshResult SafeRefresh(const TArray<AActor*>& Actors);

    /**
     * Recreates selected Child Actor boundaries from class defaults.
     * This deliberately discards child actor instance overrides and stale caches.
     */
    static FChildActorRefreshResult ForceRebuild(
        const TArray<AActor*>& Actors,
        bool bBlockExternalAttachments = true);
};
