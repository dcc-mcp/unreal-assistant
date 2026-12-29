#pragma once

#include "Assistant418.h"
#include "AssistantLoopback.h"
#include "AssistantSession.h"
#if !AV418_PACKAGED_SERVICE
#include "AssistantLaunch.h"
#endif
#include <atomic>
#include <utility>

namespace Assistant418
{
// The game thread is the only publisher. The registered owner never changes
// during one open. A missing identity cancels work. A replacement requires reopening.
class FCurrentOwner
{
public:
    void Begin(const FRegistration& Initial)
    {
        Stopping.store(false);
        Replaced.store(false);
        Cancelled.store(false);
        Published.store(false);
        ValidUntil.store(0);
        Candidate = Initial;
        Bound = {};
    }

    void Sample(const FRegistration& Next)
    {
        if (Stopping.load() || Replaced.load()) return;
        const uint32_t Pid = GetCurrentProcessId();
        if (!Candidate.IsLocal(Pid))
        {
            Candidate = Next;
            return;
        }
        if (!Candidate.Matches(Next))
        {
            // A slow tick or a failed lookup is not a user request to close.
            // A different nonempty identity can never inherit this window.
            if (Next.IsLocal(Pid)) Replaced.store(true);
            ValidUntil.store(0);
            Cancelled.store(true);
            return;
        }
        if (!Published.load()) Bound = Next;
        ValidUntil.store(GetTickCount64() + 2000);
        Published.store(true);
    }

    bool Current() const
    {
        return !Stopping.load() && !Replaced.load() && Published.load()
            && GetTickCount64() < ValidUntil.load();
    }

    // Only the worker can clear the interruption flag, after destroying the
    // old session. No earlier operation is retried, even on the same owner.
    bool Resume()
    {
        if (!Current()) return false;
        Cancelled.store(false);
        return Current();
    }

    void Stop()
    {
        Stopping.store(true);
        Cancelled.store(true);
    }

    bool ShouldStop() const { return Stopping.load(); }
    bool WasReplaced() const { return Replaced.load(); }
    const FRegistration& Registration() const { return Bound; }
    std::atomic<bool> Cancelled{false};

private:
    FRegistration Candidate;
    FRegistration Bound;
    std::atomic<ULONGLONG> ValidUntil{0};
    std::atomic<bool> Published{false};
    std::atomic<bool> Replaced{false};
    std::atomic<bool> Stopping{false};
};

// A launch is optional and always refers to the pinned executable included
// in the native manifest. The broker owns its per-profile lock and idle exit.
class FPackagedService
{
public:
    ~FPackagedService() { if (Process) CloseHandle(Process); }
    void Ensure(const std::wstring& Root, const FRegistration& Registration)
    {
#if AV418_PACKAGED_SERVICE
        if (Process && WaitForSingleObject(Process, 0) != WAIT_OBJECT_0) return;
        if (GetTickCount64() < RetryAfter) return;
        wchar_t OptIn[8] = {};
        if (GetEnvironmentVariableW(L"DCC_BUDDY_AUTOSTART", OptIn, _countof(OptIn)) != 1 || OptIn[0] != L'1')
            return;
        FLoopback Published;
        if (Published.Bind(Registration)) return;
        if (Process) { CloseHandle(Process); Process = nullptr; }
        RetryAfter = GetTickCount64() + 15000;
        const std::wstring Directory = Root + L"/ThirdParty/AuroraView";
        const std::wstring Program = Directory + L"/dcc-buddy-service.exe";
        STARTUPINFOW Startup = {};
        Startup.cb = sizeof(Startup);
        PROCESS_INFORMATION Child = {};
        if (CreateProcessW(Program.c_str(), nullptr, nullptr, nullptr, FALSE, CREATE_NO_WINDOW,
            nullptr, Directory.c_str(), &Startup, &Child))
        {
            CloseHandle(Child.hThread);
            Process = Child.hProcess;
        }
#else
        (void)Root;
        (void)Registration;
#endif
    }
private:
    HANDLE Process = nullptr;
    ULONGLONG RetryAfter = 0;
};

class FPanelRun
{
public:
    FCurrentOwner Owner;
    std::atomic<bool> Showing{false};

    // This function and all FFI operations run on a single worker. Only
    // value types cross the thread boundary. No UObjects are captured.
    template <size_t N>
    const char* Run(const std::wstring& Root, const FFile (&Manifest)[N])
    {
        if (Owner.ShouldStop()) return nullptr;
        if (const char* Error = Companion.Open(Root, Manifest, true)) return Error;
        Showing.store(true);
        std::unique_ptr<FPanelSession> Session;
        // One opportunity per explicit Open, even if a lost registration
        // destroys the session and a later read creates another one.
        FPanelSession::FOnOffline OnOffline;
#if !AV418_PACKAGED_SERVICE
        OnOffline = [this](const FRegistration& Bound)
        {
            DesktopLaunch::FWindowsProtocol Protocol;
            DesktopLaunch::Request(Bound, Protocol, [&]()
            {
                return Owner.Current() && !Owner.Cancelled.load() && Owner.Registration().Matches(Bound);
            });
        };
#endif
        auto Dispatch = [&](const std::string& Name, const std::string& Params, std::string& Reply)
        {
            if (!Owner.Current() || Owner.Cancelled.load()) Session.reset();
            if (!Owner.Current() || (!Session && !Owner.Resume())) return false;
            const FRegistration& Bound = Owner.Registration();
            if (Name == "assistant.identity" && Params == "{}")
            {
                const auto Id = Bound.CanonicalId();
                if (Id.empty()) return false;
                Reply = "\"" + Id + "\"";
                return Owner.Current() && !Owner.Cancelled.load();
            }
            if (Name == "assistant.read")
            {
                if (!Session) Session.reset(new FPanelSession(std::exchange(OnOffline, nullptr)));
                Service.Ensure(Root, Bound);
            }
            return Session && Owner.Current() && !Owner.Cancelled.load()
                && Session->Handle(Bound, Name, Params, Owner.Cancelled, Reply)
                && Owner.Current() && !Owner.Cancelled.load();
        };
        while (!Owner.ShouldStop() && Companion.PumpOne(Dispatch))
        {
            if (!Owner.Current() || Owner.Cancelled.load()) Session.reset();
        }
        Showing.store(false);
        Session.reset();
        Companion.Close();
        return nullptr;
    }

private:
    FCompanion Companion;
    FPackagedService Service;
};
}
