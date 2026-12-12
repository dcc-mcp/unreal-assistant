#include <windows.h>
#include <cassert>
#include <cstdio>
#include <auroraview.h>

// Export the real v1 names while compiling the test functions against
// the same dllimport header as the consumer. No WebView2 code is linked.
#pragma comment(linker, "/export:av_abi_version=mock_version")
#pragma comment(linker, "/export:av_client_features=mock_features")
#pragma comment(linker, "/export:av_client_create=mock_create")
#pragma comment(linker, "/export:av_client_poll=mock_poll")
#pragma comment(linker, "/export:av_event_free=mock_free")
#pragma comment(linker, "/export:av_client_release=mock_release")
#pragma comment(linker, "/export:av_client_request=mock_request")
#pragma comment(linker, "/export:av_operation_wait=mock_wait")

static bool Active;
static int Polls;
static uint32_t EventPending;
static bool Fixed;
static bool Waiting;

extern "C" uint32_t mock_version()
{
    return GetEnvironmentVariableW(L"AV_TEST_WRONG_VERSION", nullptr, 0) ? 2 : 1;
}

extern "C" uint32_t mock_features()
{
    return GetEnvironmentVariableW(L"AV_TEST_NO_FIXED", nullptr, 0) ? 0u : 1u;
}

extern "C" av_status mock_create(const char* Config, av_handle* Out)
{
    assert(!Active && *Out == 0);
    if (GetEnvironmentVariableW(L"AV_TEST_UNSUPPORTED", nullptr, 0)) return AV_UNSUPPORTED;
    puts(Config);
    Fixed = strstr(Config, "\"kind\":\"fixed_assets\"") != nullptr;
    *Out = GetCurrentProcessId();
    Active = true;
    Polls = 0;
    return AV_OK;
}

extern "C" av_status mock_poll(av_handle Client, uint32_t Timeout, av_event* Event)
{
    assert(Active && Client == GetCurrentProcessId() && Timeout == (Fixed ? 50u : 0u));
    wchar_t Kind[16] = {};
    if (GetEnvironmentVariableW(L"AV_TEST_EVENT", Kind, _countof(Kind)))
    {
        assert(!EventPending);
        EventPending = (!wcscmp(Kind, L"call") || !wcscmp(Kind, L"identity")) ? AV_CALL
            : !wcscmp(Kind, L"overflow") ? AV_OVERFLOW : AV_EVENT;
        Event->kind = EventPending;
        Event->id = EventPending == AV_CALL ? 123 : 0;
        static char Name[] = "unexpected";
        static char Payload[] = "{}";
        static char Identity[] = "assistant.identity";
        Event->name = Fixed && !wcscmp(Kind, L"identity") ? Identity : Name;
        Event->json = Payload;
        return AV_OK;
    }
    return ++Polls == 1 ? AV_TIMEOUT : AV_CLOSED;
}

extern "C" av_status mock_request(av_handle Client, const char* Json, av_handle* Out)
{
    assert(Active && Fixed && !EventPending && !Waiting && Client == GetCurrentProcessId());
    assert(*Out == 0 && strstr(Json, "\"id\":123"));
    assert(strstr(Json, "\"value\":\"valid\"") || strstr(Json, "\"code\":\"UNAVAILABLE\""));
    *Out = 902;
    Waiting = true;
    return AV_OK;
}

extern "C" av_status mock_wait(av_handle Ticket, uint32_t Timeout)
{
    assert(Active && Waiting && Ticket == 902 && Timeout == 2000);
    Waiting = false;
    return AV_OK;
}

extern "C" void mock_free(av_event* Event)
{
    assert(EventPending && Event->kind == EventPending && Event->name && Event->json);
    *Event = {};
    EventPending = 0;
}

extern "C" av_status mock_release(av_handle Client)
{
    assert(Active && !Waiting && !EventPending && Client == GetCurrentProcessId());
    Active = false;
    return AV_OK;
}
