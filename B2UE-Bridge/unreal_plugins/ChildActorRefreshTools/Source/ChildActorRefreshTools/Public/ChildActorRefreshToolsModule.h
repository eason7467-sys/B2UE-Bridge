#pragma once

#include "Modules/ModuleManager.h"

class FChildActorRefreshToolsModule final : public IModuleInterface
{
public:
    virtual void StartupModule() override;
    virtual void ShutdownModule() override;

private:
    void RegisterMenus();
    void ExecuteSafeRefresh();
    void ExecuteForceRebuild();
    bool CanExecuteRefresh() const;
};
