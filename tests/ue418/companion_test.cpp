#include "Assistant418.h"
#include "AssistantOwner.inl"
#if AV418_DCC_MCP_OWNER
#include "AssistantRun.h"
#endif
#include <cassert>

static const Assistant418::FFile Manifest[] = {
#include "AssistantFiles.inl"
};

#if AV418_DCC_MCP_OWNER && !AV418_PACKAGED_SERVICE
// No registry or shell access in this test, including on a developer PC
// where a real protocol handler is installed.
struct FTestProtocol
{
    std::wstring Command = L"\"C:\\Program Files\\DCC Buddy\\dcc-mcp-desktop.exe\" --protocol \"%1\"";
    std::wstring Link;
    int Lookups = 0;
    bool HasProtocol = true;
    bool HasFile = true;

    bool Registered(std::wstring& Out) { ++Lookups; Out = Command; return HasProtocol; }
    bool Installed(const std::wstring& Path) const
    {
        assert(Path == L"C:\\Program Files\\DCC Buddy\\dcc-mcp-desktop.exe");
        return HasFile;
    }
    bool Open(const std::wstring& Value) { assert(Link.empty()); Link = Value; return true; }
};

static void CheckRegistration()
{
    const auto Command = FTestProtocol().Command;
    for (const std::wstring& Mode : {L"valid", L"absent", L"wrong-type", L"nonempty",
        L"delegate", L"denied", L"expand", L"oversize", L"truncated", L"embedded-null"})
    {
        auto Query = [&](HKEY Key, const wchar_t* Name, DWORD*, DWORD* Type, BYTE* Data, DWORD* Size) -> LONG
        {
            if (Key == HKEY_CLASSES_ROOT)
            {
                assert(Name && !std::wcscmp(Name, L"URL Protocol"));
                if (Mode == L"absent") return ERROR_FILE_NOT_FOUND;
                *Type = Mode == L"wrong-type" ? REG_BINARY : REG_SZ;
                *reinterpret_cast<wchar_t*>(Data) = Mode == L"nonempty" ? L'x' : 0;
                return ERROR_SUCCESS;
            }
            assert(Key == HKEY_CURRENT_USER);
            if (Name)
            {
                assert(!std::wcscmp(Name, L"DelegateExecute"));
                if (Mode == L"denied") return ERROR_ACCESS_DENIED;
                return Mode == L"delegate" ? ERROR_SUCCESS : ERROR_FILE_NOT_FOUND;
            }
            *Type = Mode == L"expand" ? REG_EXPAND_SZ : REG_SZ;
            const DWORD Bytes = static_cast<DWORD>((Command.size() + 1) * sizeof(wchar_t));
            if (!Data) *Size = Mode == L"oversize" ? 1000000 : Bytes;
            else
            {
                assert(*Size == Bytes);
                memcpy(Data, Command.c_str(), Bytes);
                if (Mode == L"truncated") *Size -= sizeof(wchar_t);
                if (Mode == L"embedded-null") reinterpret_cast<wchar_t*>(Data)[3] = 0;
            }
            return ERROR_SUCCESS;
        };
        std::wstring Value;
        const bool Valid = Assistant418::DesktopLaunch::ReadHandler(HKEY_CLASSES_ROOT, HKEY_CURRENT_USER, Value, Query);
        assert(Valid == (Mode == L"valid"));
        if (Valid) assert(Value == Command);
    }
}

static void CheckDesktopLaunch()
{
    using namespace Assistant418;
    const DWORD Pid = GetCurrentProcessId();
    FRegistration Owner = {{{0x00ab00cd, 0x00014234, 0x8abc0123, 0x456789ef}}, Pid, 7};
    FTestProtocol Handler;
    auto Current = []() { return true; };
    SetEnvironmentVariableW(L"DCC_BUDDY_LAUNCH_DESKTOP", L"0");
    SetEnvironmentVariableW(L"DCC_BUDDY_AUTOSTART", nullptr);
    assert(!DesktopLaunch::Request(Owner, Handler, Current));
    SetEnvironmentVariableW(L"DCC_BUDDY_LAUNCH_DESKTOP", nullptr);
    SetEnvironmentVariableW(L"DCC_BUDDY_AUTOSTART", L"1");
    assert(!DesktopLaunch::Request(Owner, Handler, Current));
    SetEnvironmentVariableW(L"DCC_BUDDY_AUTOSTART", nullptr);
    assert(!DesktopLaunch::Request(Owner, Handler, []() { return false; }));
    for (int Invalid = 0; Invalid < 5; ++Invalid)
    {
        auto Other = Owner;
        if (Invalid == 0) ++Other.HostPid;
        if (Invalid == 1) Other.Id[1] = 0x00011234;
        if (Invalid == 2) Other.Id[2] = 0xcabc0123;
        if (Invalid == 3) Other.Id = {};
        if (Invalid == 4) Other.Generation = 0;
        assert(!DesktopLaunch::Request(Other, Handler, Current));
    }
    assert(Handler.Lookups == 0 && Handler.Link.empty());
    const auto Command = Handler.Command;
    Handler.HasProtocol = false;
    assert(!DesktopLaunch::Request(Owner, Handler, Current));
    Handler.HasProtocol = true;
    Handler.HasFile = false;
    assert(!DesktopLaunch::Request(Owner, Handler, Current));
    Handler.HasFile = true;
    int Checks = 0;
    assert(!DesktopLaunch::Request(Owner, Handler, [&]() { return ++Checks == 1; }));
    assert(Checks == 2);
    for (const auto& Bad : {
        Command + L" --extra", Command.substr(1), Command.substr(0, Command.size() - 1),
        std::wstring(L"\"C:\\Buddy\\other.exe\" --protocol \"%1\""),
        std::wstring(L"\"C:\\Buddy\\dcc-mcp-desktop.exe\" --protocol %1"),
        std::wstring(L"\"C:\\Buddy\\dcc-mcp-desktop.exe\" --other \"%1\""),
        std::wstring(L"\"\\\\server\\share\\dcc-mcp-desktop.exe\" --protocol \"%1\""),
        std::wstring(L"\"C:\\Buddy\\..\\dcc-mcp-desktop.exe\" --protocol \"%1\""),
        std::wstring(L"\"C:\\Buddy\\dcc-mcp-desktop.exe\" --protocol \"%2\""),
        std::wstring(L"\"C:\\%TEMP%\\dcc-mcp-desktop.exe\" --protocol \"%1\""),
        std::wstring(L"\"C:\\Buddy\\other.exe\" \"C:\\Buddy\\dcc-mcp-desktop.exe\" --protocol \"%1\"")})
    {
        Handler.Command = Bad;
        assert(!DesktopLaunch::Request(Owner, Handler, Current));
    }
    assert(Handler.Link.empty());
    Handler.Command = Command;
    assert(DesktopLaunch::Request(Owner, Handler, Current));
    assert(Handler.Link == L"dcc-buddy://launch?dcc=unreal&instanceId=00ab00cd-0001-4234-8abc-0123456789ef&dccPid="
        + std::to_wstring(Pid));
}
#endif

int wmain(int argc, wchar_t** argv)
{
    assert(argc == 2);
    const std::wstring Root(argv[1]);
    const std::wstring Entry = Root + L"/Resources/Assistant/index.html";
    Assistant418::FCompanion Client;

    SetEnvironmentVariableW(L"AV_TEST_WRONG_VERSION", L"1");
    assert(strstr(Client.Open(Root, Manifest), "ABI v1"));
    SetEnvironmentVariableW(L"AV_TEST_WRONG_VERSION", nullptr);
    SetEnvironmentVariableW(L"AV_TEST_UNSUPPORTED", L"1");
    assert(strstr(Client.Open(Root, Manifest), "native feature"));
    SetEnvironmentVariableW(L"AV_TEST_UNSUPPORTED", nullptr);

    assert(!Client.Open(Root, Manifest));
    assert(Client.Open(Root, Manifest));
    assert(Client.IsOpen());
    assert(!DeleteFileW(Entry.c_str()) && GetLastError() == ERROR_SHARING_VIOLATION);
    assert(!Client.IsOpen()); // mock window closed
    Client.Close();
    assert(!Client.Open(Root, Manifest));
    Client.Close();
    assert(!Client.IsOpen());
    for (const auto* Kind : {L"call", L"event", L"overflow"})
    {
        SetEnvironmentVariableW(L"AV_TEST_EVENT", Kind);
        assert(!Client.Open(Root, Manifest));
        assert(!Client.IsOpen()); // every unexpected event is freed before teardown
        Client.Close();
    }
    SetEnvironmentVariableW(L"AV_TEST_EVENT", nullptr);

#if AV418_DCC_MCP_OWNER
#if !AV418_PACKAGED_SERVICE
    CheckRegistration();
    CheckDesktopLaunch();
#endif
    SetEnvironmentVariableW(L"AV_TEST_NO_FIXED", L"1");
    assert(strstr(Client.Open(Root, Manifest, true), "fixed_assets"));
    SetEnvironmentVariableW(L"AV_TEST_NO_FIXED", nullptr);
    assert(!Client.Open(Root, Manifest, true));
    SetEnvironmentVariableW(L"AV_TEST_EVENT", L"identity");
    auto Authorize = [](const std::string& Name, const std::string& Params, std::string& Result)
    {
        assert((Name == "assistant.identity" || Name == "assistant.progress") && Params == "{}");
        Result = "\"valid\"";
        return true;
    };
    assert(Client.PumpOne(Authorize));
    assert(Client.PumpOne([](const std::string&, const std::string&, std::string&) { return false; }));
    SetEnvironmentVariableW(L"AV_TEST_EVENT", L"unexpected");
    assert(!Client.PumpOne(Authorize));
    SetEnvironmentVariableW(L"AV_TEST_EVENT", nullptr);
    Client.Close();

    Assistant418::FCurrentOwner Current;
    Assistant418::FRegistration Identity = {{{1, 2, 3, 4}}, GetCurrentProcessId(), 1};
    Current.Begin({});
    assert(!Current.Current());
    Current.Sample(Identity);
    assert(!Current.Current());
    Current.Sample(Identity);
    assert(Current.Current());
    ++Identity.Generation;
    Current.Sample(Identity);
    assert(!Current.Current() && Current.Cancelled.load());
    Current.Sample(Identity);
    assert(!Current.Current());
    Current.Begin(Identity);
    Current.Sample(Identity);
    assert(Current.Current());
    Current.Sample({});
    assert(!Current.Current());
    assert(!Current.ShouldStop() && !Current.WasReplaced() && Current.Cancelled.load());
    assert(!Current.Resume());
    Current.Sample(Identity);
    assert(Current.Current() && Current.Cancelled.load());
    assert(Current.Resume() && !Current.Cancelled.load());
    ++Identity.Id[3];
    Current.Sample(Identity);
    assert(Current.WasReplaced() && !Current.Resume());
    --Identity.Id[3];
    Current.Sample(Identity);
    assert(!Current.Current() && !Current.ShouldStop());
    Current.Stop();
    assert(Current.ShouldStop());
#endif

    HANDLE Changed = CreateFileW(Entry.c_str(), GENERIC_WRITE, 0, nullptr,
        TRUNCATE_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    assert(Changed != INVALID_HANDLE_VALUE);
    CloseHandle(Changed);
    assert(strstr(Client.Open(Root, Manifest), "changed"));
    assert(DeleteFileW(Entry.c_str()));
    return 0;
}
