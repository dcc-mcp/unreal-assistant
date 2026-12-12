// Compile-only consumer of the staged public header. No owner is installed.
#include "IAssistant418Registration.h"
#include "Features/IModularFeatures.h"

namespace Assistant418Test
{
class FOwner final : public IAssistant418Registration
{
public:
    bool TryGetCurrent(FGuid&, uint32&, uint64&) const override { return false; }
};

void CheckRegistrationApi(IModularFeatures& Features)
{
    FOwner Owner;
    Features.RegisterModularFeature(FOwner::FeatureName(), &Owner);
    Features.UnregisterModularFeature(FOwner::FeatureName(), &Owner);
}
}
