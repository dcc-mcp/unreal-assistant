#pragma once

#include "AssistantLoopback.h"
#include <process.h>

namespace Assistant418
{
enum class EProbeResult { Offline, Pending, Unavailable, PairingRequired, Discarded };

// One owner (the game thread). Only the immutable registration snapshot and
// cancellation flag cross to the worker. No UE, provider or FFI calls there.
class FRegistrationProbe
{
public:
    FRegistrationProbe() = default;
    FRegistrationProbe(const FRegistrationProbe&) = delete;
    FRegistrationProbe& operator=(const FRegistrationProbe&) = delete;
    ~FRegistrationProbe() { Close(); }

    EProbeResult Start(const FRegistration& AtOpen, const FRegistration& Current)
    {
        if (Thread) return EProbeResult::Pending;
        if (!AtOpen.IsLocal(GetCurrentProcessId())) return EProbeResult::Offline;
        if (!AtOpen.Matches(Current)) return EProbeResult::Discarded;
        Bound = AtOpen;
        Cancelled.store(false);
        Thread = reinterpret_cast<HANDLE>(_beginthreadex(nullptr, 0, Run, this, 0, nullptr));
        return Thread ? EProbeResult::Pending : EProbeResult::Unavailable;
    }

    bool IsPending() const { return Thread != nullptr; }

    EProbeResult Poll(const FRegistration& Current)
    {
        if (!Thread) return EProbeResult::Offline;
        if (!Bound.Matches(Current)) Cancelled.store(true);
        if (WaitForSingleObject(Thread, 0) != WAIT_OBJECT_0) return EProbeResult::Pending;
        DWORD Result = 0;
        const bool PairingRequired = GetExitCodeThread(Thread, &Result) && Result == 1;
        const bool Discard = Cancelled.load();
        Release();
        if (Discard) return EProbeResult::Discarded;
        return PairingRequired ? EProbeResult::PairingRequired : EProbeResult::Unavailable;
    }

    void Close()
    {
        if (!Thread) return;
        Cancelled.store(true);
        WaitForSingleObject(Thread, INFINITE);
        Release();
    }

private:
    static unsigned __stdcall Run(void* Context)
    {
        auto& Self = *static_cast<FRegistrationProbe*>(Context);
        return FLoopbackStatus::Check(Self.Bound, Self.Cancelled) ? 1u : 0u;
    }

    void Release()
    {
        CloseHandle(Thread);
        Thread = nullptr;
        Bound = {};
    }

    HANDLE Thread = nullptr;
    FRegistration Bound;
    std::atomic<bool> Cancelled{false};
};
}
