#pragma once

#include "CoreMinimal.h"

class FExtender;

namespace Assistant418
{
// Keep Level Editor headers and Slate extensions out of the worker.
class FMenu
{
public:
    void Register(FSimpleDelegate Open, FSimpleDelegate Close);
    void Unregister();

private:
    TSharedPtr<FExtender> Extension;
};
}
