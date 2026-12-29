// Console-only exercise of the public session API. No editor, WebView or FFI.
#include "AssistantSession.h"
#include <windows.h>
#include <fstream>
#include <thread>
#include <type_traits>

using namespace Assistant418;

static_assert(!std::is_copy_constructible<FPanelSession>::value, "A grant must have one owner");
static_assert(!std::is_copy_assignable<FPanelSession>::value, "A grant must have one owner");

int main(int argc, char** argv)
{
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    if (argc < 2) return 5;
    const FRegistration Owner = {{{0x00ab00cd, 0x00014234, 0x8abc0123, 0x456789ef}},
        GetCurrentProcessId(), 7};
    int WakeCount = 0;
    SetEnvironmentVariableW(L"AV_TEST_MISSING_BROKER", nullptr);
    SetEnvironmentVariableW(L"AV_TEST_REPLACED_BROKER", nullptr);
    FPanelSession Client([&](const FRegistration& Bound)
    {
        // Record only the signal. This driver has no Desktop launch code.
        WakeCount += Bound.Matches(Owner) ? 1 : 100;
    });
    std::atomic<bool> Cancelled{false};
    std::ifstream Script(argv[1], std::ios::binary);
    if (!Script) return 6;
    std::string Line;
    while (std::getline(Script, Line))
    {
        if (Line == "fixture.replace")
        {
            SetEnvironmentVariableW(L"AV_TEST_REPLACED_BROKER", L"1");
            std::puts("null");
            continue;
        }
        if (Line == "fixture.offline" || Line == "fixture.online")
        {
            SetEnvironmentVariableW(L"AV_TEST_MISSING_BROKER", Line == "fixture.offline" ? L"1" : nullptr);
            std::puts("null");
            continue;
        }
        if (Line == "wake.count")
        {
            std::printf("%d\n", WakeCount);
            continue;
        }
        if (Line == "offline")
        {
            wchar_t Home[32768] = {};
            const DWORD Length = GetEnvironmentVariableW(L"CUEMESH_HOME", Home, _countof(Home));
            if (!Length || Length >= _countof(Home)
                || !SetEnvironmentVariableW(L"CUEMESH_HOME", (std::wstring(Home) + L"\\missing").c_str())) return 9;
            std::puts("null");
            continue;
        }
        if (Line == "close")
        {
            const auto Start = GetTickCount64();
            Client.Close();
            if (GetTickCount64() - Start > 2500) return 2;
            continue;
        }
        FRegistration Bound = Owner;
        const auto Split = Line.find('\t');
        std::string Method = Line.substr(0, Split);
        const std::string Params = Split == std::string::npos ? "{}" : Line.substr(Split + 1);
        if (Method == "pid") ++Bound.HostPid;
        if (Method == "uuid") ++Bound.Id[3];
        if (Method == "generation") ++Bound.Generation;
        if (Method == "missing") Bound = {};
        if (Method == "stop") Cancelled.store(true);
        const bool Interrupt = Method == "interrupt";
        std::thread Signal;
        if (Interrupt)
            Signal = std::thread([&]() { if (std::getchar() == 'x') Cancelled.store(true); });
        if (Split == std::string::npos) Method = "assistant.read";
        std::string Result = "unchanged";
        const bool Success = Client.Handle(Bound, Method, Params, Cancelled, Result);
        if (Interrupt) Signal.join();
        if (!Success && !Result.empty()) return 3;
        if (Success && Result.empty()) return 4;
        if (Result.find_first_of("\r\n") != std::string::npos || Result.find('\0') != std::string::npos)
            return 7;
        if (std::puts(Success ? Result.c_str() : "-") < 0 || std::fflush(stdout)) return 8;
    }
    return 0;
}
