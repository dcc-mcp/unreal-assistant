#include "Assistant418.h"
#include "AssistantOwner.inl"
#if AV418_DCC_MCP_OWNER
#include "AssistantRun.h"
#endif
#include <cassert>

static const Assistant418::FFile Manifest[] = {
#include "AssistantFiles.inl"
};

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
