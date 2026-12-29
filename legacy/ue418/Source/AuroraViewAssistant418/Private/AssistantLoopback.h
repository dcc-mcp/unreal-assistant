#pragma once

#include "AssistantStatus.h"
#include <atomic>
#include <memory>
#include <utility>
#include <windows.h>
#include <winhttp.h>

namespace Assistant418
{
namespace Panel { struct FState; }

// Pin the publication as well as the port. The broker atomically replaces the
// descriptor on restart and can reuse a port previously occupied by a grant.
class FLoopback
{
public:
    static uint64_t NowMs() { return GetTickCount64(); }

    struct FReply
    {
        DWORD Status = 0;
        std::string Body;
        bool CannotConnect = false;
    };

    bool Bind(const FRegistration& Bound, bool* Missing = nullptr)
    {
        if (Missing) *Missing = false;
        Owner = Bound;
        Port = Owner.IsLocal(GetCurrentProcessId()) ? Discover(FileInfo, Missing) : 0;
        return Port != 0;
    }

    bool Current(const FRegistration& Bound) const
    {
        BY_HANDLE_FILE_INFORMATION Info = {};
        return Port && Owner.Matches(Bound) && Owner.IsLocal(GetCurrentProcessId())
            && Discover(Info) == Port && Info.dwVolumeSerialNumber == FileInfo.dwVolumeSerialNumber
            && Info.nFileIndexHigh == FileInfo.nFileIndexHigh && Info.nFileIndexLow == FileInfo.nFileIndexLow
            && CompareFileTime(&Info.ftLastWriteTime, &FileInfo.ftLastWriteTime) == 0;
    }

private:
    friend class FLoopbackStatus;
    friend struct Panel::FState;

    // All network operations are initiated by the caller. WinHTTP completion
    // callbacks only signal the worker and own buffers until the last callback.
    bool Post(const FRegistration& Bound, const std::atomic<bool>& Cancelled, std::string Body,
        const std::string& Grant, DWORD TimeoutMs, DWORD Limit, FReply& Reply) const
    {
        const ULONGLONG Deadline = GetTickCount64() + TimeoutMs;
        const auto Active = [&]() {
            return !Cancelled.load() && GetTickCount64() < Deadline && Current(Bound) && !Cancelled.load();
        };
        if (Body.empty() || Body.size() > 2 * 1024 * 1024 || !Active()) return false;
        using FInternet = std::unique_ptr<void, decltype(&WinHttpCloseHandle)>;
        FInternet Session(WinHttpOpen(L"AuroraViewAssistant418", WINHTTP_ACCESS_TYPE_NO_PROXY,
            nullptr, nullptr, WINHTTP_FLAG_ASYNC), WinHttpCloseHandle);
        if (!Session || !WinHttpSetTimeouts(Session.get(), 1000, 1000, 2000, TimeoutMs)
            || !Active()) return false;
        FInternet Connection(WinHttpConnect(Session.get(), L"127.0.0.1", Port, 0), WinHttpCloseHandle);
        if (!Connection || !Active()) return false;
        std::shared_ptr<void> Closed;
        const auto CloseRequest = [&Closed](HINTERNET Handle) {
            // Normally the last callback drains inline. A cancelled read can
            // complete later, so its buffers and signal outlive this wait.
            if (WinHttpCloseHandle(Handle) && Closed) WaitForSingleObject(Closed.get(), 250);
        };
        std::unique_ptr<void, decltype(CloseRequest)> Request(
            WinHttpOpenRequest(Connection.get(), L"POST", L"/assistant/v1",
                nullptr, nullptr, nullptr, WINHTTP_FLAG_REFRESH), CloseRequest);
        if (!Request || !Configure(Request.get(), TimeoutMs)) return false;

        auto Pending = std::make_unique<FTransfer>();
        Pending->Body = std::move(Body);
        if (!Grant.empty())
        {
            if (Grant.size() != 64 || Grant.find_first_not_of("0123456789abcdef") != std::string::npos)
                return false;
            Pending->Headers.reserve(128);
            Pending->Headers += L"Authorization: Bearer ";
            Pending->Headers.append(Grant.begin(), Grant.end());
            Pending->Headers += L"\r\n";
        }
        DWORD_PTR Context = reinterpret_cast<DWORD_PTR>(Pending.get());
        if (!Pending->Event || !Pending->Closed || !Active()
            || !WinHttpSetOption(Request.get(), WINHTTP_OPTION_CONTEXT_VALUE, &Context, sizeof(Context))
            || WinHttpSetStatusCallback(Request.get(), FTransfer::Complete,
                WINHTTP_CALLBACK_FLAG_SENDREQUEST_COMPLETE | WINHTTP_CALLBACK_FLAG_HEADERS_AVAILABLE
                | WINHTTP_CALLBACK_FLAG_READ_COMPLETE | WINHTTP_CALLBACK_FLAG_REQUEST_ERROR
                | WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING, 0) == WINHTTP_INVALID_STATUS_CALLBACK)
            return false;
        // Closing an asynchronous request can race an outstanding read. Only
        // HANDLE_CLOSING releases its context. It holds no panel or UE pointers.
        Closed = Pending->Closed;
        FTransfer* IO = Pending.release();
        const auto Completed = [&](DWORD Expected) {
            while (!Cancelled.load() && GetTickCount64() < Deadline)
            {
                const DWORD Wait = WaitForSingleObject(IO->Event, 50);
                if (Wait == WAIT_OBJECT_0) return IO->Status == Expected && Active();
                if (Wait != WAIT_TIMEOUT || !Current(Bound)) break;
            }
            return false;
        };
        const DWORD Length = static_cast<DWORD>(IO->Body.size());
        if (!Active()) return false;
        if (!WinHttpSendRequest(Request.get(), IO->Headers.c_str(),
                static_cast<DWORD>(-1), &IO->Body[0], Length, Length, Context))
        {
            Reply.CannotConnect = GetLastError() == ERROR_WINHTTP_CANNOT_CONNECT && Active();
            return false;
        }
        if (!Completed(WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE))
        {
            // Only a failed initial connect is evidence of an absent listener.
            // A timeout, lost reply or HTTP error must never trigger activation.
            Reply.CannotConnect = IO->ConnectFailed.load() && Active();
            return false;
        }
        if (!WinHttpReceiveResponse(Request.get(), nullptr)
            || !Completed(WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE)) return false;

        DWORD Size = sizeof(Reply.Status);
        if (!WinHttpQueryHeaders(Request.get(), WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
                nullptr, &Reply.Status, &Size, nullptr)) return false;
        // v1 uses 409 for both a replaceable turn conflict and registration
        // loss. Only authenticated operations need that bounded error body.
        if (Reply.Status == 409 && !Grant.empty()) Limit = 4096;
        else if (Reply.Status != 200) return false;
        if (!IsJsonResponse(Request.get())) return false;

        // WinHTTP can report EOF without an error on a truncated response.
        DWORD Expected = 0;
        Size = sizeof(Expected);
        const bool HasLength = WinHttpQueryHeaders(Request.get(),
            WINHTTP_QUERY_CONTENT_LENGTH | WINHTTP_QUERY_FLAG_NUMBER,
            nullptr, &Expected, &Size, nullptr) != 0;
        if (HasLength ? Expected > Limit : GetLastError() != ERROR_WINHTTP_HEADER_NOT_FOUND)
            return false;
        Reply.Body.clear();
        if (HasLength) Reply.Body.reserve(Expected);
        while (Active())
        {
            if (!WinHttpReadData(Request.get(), IO->Buffer, sizeof(IO->Buffer), nullptr)
                || !Completed(WINHTTP_CALLBACK_STATUS_READ_COMPLETE)) return false;
            if (!IO->Read) return (!HasLength || Reply.Body.size() == Expected) && Active();
            if (IO->Read > Limit - Reply.Body.size()) return false;
            Reply.Body.append(IO->Buffer, IO->Read);
        }
        return false;
    }

    struct FTransfer
    {
        HANDLE Event = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        std::shared_ptr<void> Closed{CreateEventW(nullptr, TRUE, FALSE, nullptr),
            [](HANDLE Handle) { if (Handle) CloseHandle(Handle); }};
        DWORD Status = 0;
        DWORD Read = 0;
        std::atomic<bool> ConnectFailed{false};
        std::string Body;
        std::wstring Headers = L"Content-Type: application/json\r\n";
        char Buffer[16384];

        ~FTransfer()
        {
            SecureZeroMemory(&Headers[0], Headers.size() * sizeof(wchar_t));
            SecureZeroMemory(Buffer, sizeof(Buffer));
            if (Event) CloseHandle(Event);
        }

        static void CALLBACK Complete(HINTERNET, DWORD_PTR Context, DWORD Signal, void* Details, DWORD Bytes)
        {
            auto* Transfer = reinterpret_cast<FTransfer*>(Context);
            if (!Transfer) return;
            if (Signal == WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING)
            {
                auto ClosedSignal = std::move(Transfer->Closed);
                delete Transfer;
                SetEvent(ClosedSignal.get());
                return;
            }
            if (Signal == WINHTTP_CALLBACK_STATUS_REQUEST_ERROR && Details && Bytes == sizeof(WINHTTP_ASYNC_RESULT))
                Transfer->ConnectFailed.store(
                    static_cast<WINHTTP_ASYNC_RESULT*>(Details)->dwError == ERROR_WINHTTP_CANNOT_CONNECT);
            Transfer->Status = Signal;
            Transfer->Read = Bytes;
            SetEvent(Transfer->Event);
        }
    };

    static bool Configure(HINTERNET Request, DWORD TimeoutMs)
    {
        DWORD Disabled = WINHTTP_DISABLE_REDIRECTS | WINHTTP_DISABLE_COOKIES
            | WINHTTP_DISABLE_AUTHENTICATION | WINHTTP_DISABLE_KEEP_ALIVE;
        DWORD HeaderLimit = 8192;
        DWORD Attempts = 1;
        return WinHttpSetOption(Request, WINHTTP_OPTION_DISABLE_FEATURE, &Disabled, sizeof(Disabled))
            && WinHttpSetOption(Request, WINHTTP_OPTION_MAX_RESPONSE_HEADER_SIZE, &HeaderLimit, sizeof(HeaderLimit))
            && WinHttpSetOption(Request, WINHTTP_OPTION_CONNECT_RETRIES, &Attempts, sizeof(Attempts))
            && WinHttpSetOption(Request, WINHTTP_OPTION_RECEIVE_RESPONSE_TIMEOUT, &TimeoutMs, sizeof(TimeoutMs));
    }

    static bool IsJsonResponse(HINTERNET Request)
    {
        wchar_t Type[64] = {};
        DWORD Size = sizeof(Type);
        return WinHttpQueryHeaders(Request, WINHTTP_QUERY_CONTENT_TYPE, nullptr, Type, &Size, nullptr)
            && (!_wcsicmp(Type, L"application/json") || !_wcsicmp(Type, L"application/json; charset=utf-8"));
    }

    static uint16_t Discover(BY_HANDLE_FILE_INFORMATION& Info, bool* Missing = nullptr)
    {
        wchar_t Base[32768];
        DWORD Length = GetEnvironmentVariableW(L"CUEMESH_HOME", Base, _countof(Base));
        const bool Default = !Length;
        if (Default) Length = GetEnvironmentVariableW(L"USERPROFILE", Base, _countof(Base));
        if (Length < 3 || Length >= _countof(Base) || Base[1] != L':'
            || (Base[2] != L'\\' && Base[2] != L'/')) return 0;
        const wchar_t Drive[] = {Base[0], L':', L'\\', 0};
        if (GetDriveTypeW(Drive) != DRIVE_FIXED) return 0;
        std::wstring Path(Base, Length);
        if (Default) Path += L"\\.dcc-buddy\\cuemesh";
        Path += L"\\run\\assistant-v1.json";

        HANDLE File = CreateFileW(Path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
            nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (File == INVALID_HANDLE_VALUE)
        {
            const DWORD Error = GetLastError();
            if (Missing) *Missing = Error == ERROR_FILE_NOT_FOUND || Error == ERROR_PATH_NOT_FOUND;
            return 0;
        }
        char Buffer[4097];
        DWORD Count = 0;
        const bool Valid = GetFileType(File) == FILE_TYPE_DISK && GetFileInformationByHandle(File, &Info)
            && !(Info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))
            && !Info.nFileSizeHigh && Info.nFileSizeLow < sizeof(Buffer)
            && ReadFile(File, Buffer, sizeof(Buffer), &Count, nullptr) && Count == Info.nFileSizeLow;
        CloseHandle(File);
        return Valid ? FStatusJson::DescriptorPort(std::string(Buffer, Count)) : 0;
    }

    FRegistration Owner;
    uint16_t Port = 0;
    BY_HANDLE_FILE_INFORMATION FileInfo = {};
};

// There is deliberately no endpoint, operation, header or payload parameter.
class FLoopbackStatus
{
public:
    static bool Check(const FRegistration& Registration, const std::atomic<bool>& Cancelled)
    {
        FLoopback Endpoint;
        FLoopback::FReply Reply;
        return !Cancelled.load() && Endpoint.Bind(Registration)
            && Endpoint.Post(Registration, Cancelled, Registration.StatusBody(GetCurrentProcessId()),
                {}, 1500, 4096, Reply)
            && FStatusJson::PairingRequired(Reply.Body) && !Cancelled.load() && Endpoint.Current(Registration);
    }
};
}
