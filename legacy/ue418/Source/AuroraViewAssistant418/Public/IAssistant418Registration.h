#pragma once

#include "Features/IModularFeature.h"
#include "Misc/Guid.h"
#include "UObject/NameTypes.h"

// Optional contract for the trusted native owner of this Editor's registration.
// Register exactly one provider with IModularFeatures. Register, sample and
// unregister on the game thread. Unregister before destroying the provider.
class IAssistant418Registration : public IModularFeature
{
public:
    static FName FeatureName() { return FName(TEXT("AuroraViewAssistant418.Registration.v1")); }

    // Return false unless the owner's live registration explicitly binds this
    // Editor PID. Never infer it from --watch-pid, a name or gateway discovery.
    // Generation is nonzero and changes on replacement, including owner restart.
    // This call reads a local snapshot only and must not block.
    virtual bool TryGetCurrent(FGuid& InstanceId, uint32& HostPid, uint64& Generation) const = 0;
};
