#include "CoreMinimal.h"
#include "Async/Async.h"
#include "Containers/Ticker.h"
#include "Features/IModularFeatures.h"
#include "IAssistant418Registration.h"
#include "AssistantMenu.h"
#include "AssistantOwner.inl"
#if AV418_DCC_MCP_OWNER
#include "IDccMcpUnrealIdentity418.h"
#endif
#include "HAL/IConsoleManager.h"
#include "HAL/PlatformProcess.h"
#include "Interfaces/IPluginManager.h"
#include "Misc/App.h"
#include "Misc/CoreDelegates.h"
#include "Misc/Paths.h"
#include "Modules/ModuleManager.h"
#include "Runtime/Launch/Resources/Version.h"

#if !PLATFORM_WINDOWS || !PLATFORM_64BITS || !WITH_EDITOR || ENGINE_MAJOR_VERSION != 4 || ENGINE_MINOR_VERSION != 18
#error AuroraViewAssistant418 is only for the UE 4.18 Win64 Editor.
#endif

#include "Windows/AllowWindowsPlatformTypes.h"
#include "Assistant418.h"
#include "AssistantProbe.h"
#if AV418_DCC_MCP_OWNER
#include "AssistantRun.h"
#endif
#include "Windows/HideWindowsPlatformTypes.h"

namespace
{
const Assistant418::FFile Manifest[] = {
#include "AssistantFiles.inl"
};

Assistant418::FRegistration CurrentRegistration()
{
    check(IsInGameThread());
    auto& Features = IModularFeatures::Get();
    const FName Name = IAssistant418Registration::FeatureName();
#if AV418_DCC_MCP_OWNER
    // Do not choose between providers. The adapter validates the launched
    // sidecar and assigns a new UUID for each launch. Never use a PID from JS.
    if (Features.GetModularFeatureImplementationCount(Name) != 0) return {};
    const FString Value = IDccMcpUnrealIdentity418::GetCurrentInstanceId();
    FGuid Id;
    if (Value.Len() != 36 || !FGuid::ParseExact(Value, EGuidFormats::DigitsWithHyphens, Id)
        || !Id.IsValid() || !Id.ToString(EGuidFormats::DigitsWithHyphens).ToLower().Equals(
            Value, ESearchCase::CaseSensitive)) return {};
    // One short-lived status probe per open. All four words participate in
    // each match. A missing sample cancels an in-flight probe permanently.
    return {{{Id.A, Id.B, Id.C, Id.D}}, FPlatformProcess::GetCurrentProcessId(), 1};
#else
    if (Features.GetModularFeatureImplementationCount(Name) != 1) return {};
    const auto* Owner = static_cast<const IAssistant418Registration*>(
        Features.GetModularFeatureImplementation(Name, 0));
    FGuid Id;
    uint32 HostPid = 0;
    uint64 Generation = 0;
    if (!Owner || !Owner->TryGetCurrent(Id, HostPid, Generation)) return {};
    return {{{Id.A, Id.B, Id.C, Id.D}}, HostPid, Generation};
#endif
}

#if !AV418_DCC_MCP_OWNER
void ReportProbe(Assistant418::EProbeResult Result)
{
    using Assistant418::EProbeResult;
    if (Result == EProbeResult::PairingRequired)
    {
        UE_LOG(LogTemp, Display, TEXT("Assistant418 broker reported pairingRequired. The page remains offline."));
    }
    else if (Result == EProbeResult::Unavailable || Result == EProbeResult::Discarded)
    {
        UE_LOG(LogTemp, Warning, TEXT("Assistant418 registration check unavailable or stale. The page remains offline."));
    }
}
#endif
}

class FAuroraViewAssistant418Module final : public IModuleInterface
{
public:
    virtual bool SupportsDynamicReloading() override { return false; }

    virtual void StartupModule() override
    {
        if (!GIsEditor || IsRunningCommandlet() || FApp::IsUnattended() || !FApp::CanEverRender()) return;
        OpenCommand = IConsoleManager::Get().RegisterConsoleCommand(
            TEXT("AuroraView.Assistant418.Open"), TEXT("Open the Unreal Assistant companion"),
            FConsoleCommandDelegate::CreateRaw(this, &FAuroraViewAssistant418Module::Open));
        CloseCommand = IConsoleManager::Get().RegisterConsoleCommand(
            TEXT("AuroraView.Assistant418.Close"), TEXT("Close the Assistant companion"),
            FConsoleCommandDelegate::CreateRaw(this, &FAuroraViewAssistant418Module::Close));
        Menu.Register(FSimpleDelegate::CreateRaw(this, &FAuroraViewAssistant418Module::Open),
            FSimpleDelegate::CreateRaw(this, &FAuroraViewAssistant418Module::Close));
        PreExit = FCoreDelegates::OnPreExit.AddRaw(this, &FAuroraViewAssistant418Module::Stop);
    }

    virtual void ShutdownModule() override
    {
        if (PreExit.IsValid()) FCoreDelegates::OnPreExit.Remove(PreExit);
        Stop();
    }

private:
    void Open()
    {
        if (!IsInGameThread() || Ticker.IsValid()) return;
        const auto Plugin = IPluginManager::Get().FindPlugin(TEXT("AuroraViewAssistant418"));
        if (!Plugin.IsValid()) return;
        const FString Root = FPaths::ConvertRelativePathToFull(Plugin->GetBaseDir());
#if AV418_DCC_MCP_OWNER
        Panel.Owner.Begin(CurrentRegistration());
        Starting = Async<const char*>(EAsyncExecution::Thread, [this, Root]()
        {
            return Panel.Run(*Root, Manifest);
        });
#else
        AtOpen = CurrentRegistration();
        // Core can wait for WebView2 startup. Keep that wait off the editor thread.
        Starting = Async<const char*>(EAsyncExecution::Thread, [this, Root]()
        {
            return Companion.Open(*Root, Manifest);
        });
#endif
        Ticker = FTicker::GetCoreTicker().AddTicker(
            FTickerDelegate::CreateRaw(this, &FAuroraViewAssistant418Module::Tick), 0.25f);
    }

    bool Tick(float)
    {
#if AV418_DCC_MCP_OWNER
        check(IsInGameThread());
        if (!Starting.IsReady())
        {
            Panel.Owner.Sample(CurrentRegistration());
            const int32 CurrentState = !Panel.Showing.load() ? 0 : Panel.Owner.WasReplaced() ? 3 :
                Panel.Owner.Current() ? 2 : 1;
            if (CurrentState != PreviousState)
            {
                PreviousState = CurrentState;
                UE_LOG(LogTemp, Display, TEXT("Assistant418: %s"), CurrentState == 2 ?
                    TEXT("owner confirmed") : CurrentState == 3 ? TEXT("owner replaced, reopen panel") :
                    CurrentState == 1 ? TEXT("waiting for owner") : TEXT("starting or stopping"));
            }
            return true;
        }
        if (const char* Failure = Starting.Get())
            UE_LOG(LogTemp, Error, TEXT("Assistant418: %s"), UTF8_TO_TCHAR(Failure));
        UE_LOG(LogTemp, Display, TEXT("Assistant418: client retired"));
        Starting = TFuture<const char*>();
        Ticker.Reset();
        return false;
#else
        if (Starting.IsValid())
        {
            if (!Starting.IsReady()) return true;
            const char* Failure = Starting.Get();
            Starting = TFuture<const char*>();
            if (Failure)
            {
                AtOpen = {};
                UE_LOG(LogTemp, Error, TEXT("Assistant418: %s"), UTF8_TO_TCHAR(Failure));
                Ticker.Reset();
                return false;
            }
            UE_LOG(LogTemp, Display, TEXT("Assistant418 offline client created in Editor PID %u"),
                FPlatformProcess::GetCurrentProcessId());
            ReadyDeadline = FPlatformTime::Seconds() + 5.0;
        }
        if (!Companion.IsOpen())
        {
            Probe.Close();
            AtOpen = {};
            Ticker.Reset();
            return false;
        }
        if (ReadyDeadline > 0.0)
        {
            // A cold owner returns empty while it samples the live Gateway.
            // Require two matching observations. Never follow a replacement.
            const auto Current = CurrentRegistration();
            if (!AtOpen.IsLocal(FPlatformProcess::GetCurrentProcessId())
                && FPlatformTime::Seconds() < ReadyDeadline)
            {
                AtOpen = Current;
                return true;
            }
            ReadyDeadline = 0.0;
            ReportProbe(Probe.Start(AtOpen, Current));
            AtOpen = {};
        }
        else if (Probe.IsPending())
        {
            ReportProbe(Probe.Poll(CurrentRegistration()));
        }
        return true;
#endif
    }

    void Close()
    {
        if (!IsInGameThread()) return;
#if AV418_DCC_MCP_OWNER
        // UI close requests never wait on WebView2 or the service.
        Panel.Owner.Stop();
#else
        if (Ticker.IsValid()) FTicker::GetCoreTicker().RemoveTicker(Ticker);
        Ticker.Reset();
        Probe.Close();
        ReadyDeadline = 0.0;
        AtOpen = {};
        if (Starting.IsValid())
        {
            Starting.Wait();
            Starting = TFuture<const char*>();
        }
        Companion.Close();
#endif
    }

    void Stop()
    {
        Menu.Unregister();
        if (OpenCommand) IConsoleManager::Get().UnregisterConsoleObject(OpenCommand, false);
        if (CloseCommand) IConsoleManager::Get().UnregisterConsoleObject(CloseCommand, false);
        OpenCommand = CloseCommand = nullptr;
        Close();
#if AV418_DCC_MCP_OWNER
        // Stop running module code before the Editor unloads our DLL.
        if (Ticker.IsValid()) FTicker::GetCoreTicker().RemoveTicker(Ticker);
        Ticker.Reset();
        if (Starting.IsValid())
        {
            Starting.Wait();
            Starting = TFuture<const char*>();
        }
#endif
    }

    IConsoleObject* OpenCommand = nullptr;
    Assistant418::FMenu Menu;
    IConsoleObject* CloseCommand = nullptr;
    FDelegateHandle PreExit;
    FDelegateHandle Ticker;
    TFuture<const char*> Starting;
#if AV418_DCC_MCP_OWNER
    Assistant418::FPanelRun Panel;
    int32 PreviousState = -1;
#else
    double ReadyDeadline = 0.0;
    Assistant418::FRegistration AtOpen;
    Assistant418::FRegistrationProbe Probe;
    Assistant418::FCompanion Companion;
#endif
};

IMPLEMENT_MODULE(FAuroraViewAssistant418Module, AuroraViewAssistant418)
