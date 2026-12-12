#pragma once

// Win64 only. Keep this boundary independent of Unreal and the UE5 dock API.
#include <string>
#include <vector>
#include <windows.h>
#include <bcrypt.h>
#include "auroraview.h"

namespace Assistant418
{
struct FFile
{
    const wchar_t* RelativePath;
    const char* Sha256;
};

// UE 4.18's generic GetSHA256Signature asserts on Windows. Use CNG and
// retain read-only handles until Core has stopped serving these files.
class FVerifiedFiles
{
public:
    FVerifiedFiles() = default;
    FVerifiedFiles(const FVerifiedFiles&) = delete;
    FVerifiedFiles& operator=(const FVerifiedFiles&) = delete;
    ~FVerifiedFiles() { Clear(); }

    void Clear()
    {
        for (HANDLE File : Files) CloseHandle(File);
        Files.clear();
    }

    bool Check(const std::wstring& Path, const char* Expected)
    {
        HANDLE File = CreateFileW(Path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
            OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN, nullptr);
        if (File == INVALID_HANDLE_VALUE) return false;
        Files.push_back(File);
        BY_HANDLE_FILE_INFORMATION Info = {};
        if (!GetFileInformationByHandle(File, &Info)
            || (Info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
            return false;

        BCRYPT_ALG_HANDLE Algorithm = nullptr;
        if (BCryptOpenAlgorithmProvider(&Algorithm, BCRYPT_SHA256_ALGORITHM, nullptr, 0) < 0)
            return false;
        BCRYPT_HASH_HANDLE Hash = nullptr;
        bool Ok = BCryptCreateHash(Algorithm, &Hash, nullptr, 0, nullptr, 0, 0) >= 0;
        BYTE Buffer[16384];
        while (Ok)
        {
            DWORD Count = 0;
            Ok = ReadFile(File, Buffer, sizeof(Buffer), &Count, nullptr) != 0;
            if (!Ok || Count == 0) break;
            Ok = BCryptHashData(Hash, Buffer, Count, 0) >= 0;
        }
        BYTE Digest[32];
        Ok = Ok && BCryptFinishHash(Hash, Digest, sizeof(Digest), 0) >= 0;
        if (Hash) BCryptDestroyHash(Hash);
        BCryptCloseAlgorithmProvider(Algorithm, 0);
        if (!Ok) return false;
        const char* Hex = "0123456789abcdef";
        for (BYTE Value : Digest)
        {
            if (*Expected++ != Hex[Value >> 4] || *Expected++ != Hex[Value & 15]) return false;
        }
        return *Expected == 0;
    }

private:
    std::vector<HANDLE> Files;
};

class FCompanion
{
public:
    FCompanion() = default;
    FCompanion(const FCompanion&) = delete;
    FCompanion& operator=(const FCompanion&) = delete;
    ~FCompanion() { Close(); }

    // The native module supplies both mode and file set at build time.
    template <size_t N>
    const char* Open(const std::wstring& Root, const FFile (&Manifest)[N], bool Fixed = false)
    {
        if (Client) return "Assistant is already open";
        for (const FFile& File : Manifest)
        {
            if (!Files.Check(Root + L"/" + File.RelativePath, File.Sha256))
                return Fail("Assistant file missing, locked or changed");
        }
        // The first compiled manifest entry is always the pinned native DLL.
        const std::wstring Library = Root + L"/" + Manifest[0].RelativePath;
        if (!Module)
        {
            Module = LoadLibraryExW(Library.c_str(), nullptr,
                LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
        }
        if (!Module) return Fail("Cannot load AuroraView Win64 runtime");
        const auto Version = Symbol<decltype(&av_abi_version)>("av_abi_version");
        const auto Create = Symbol<decltype(&av_client_create)>("av_client_create");
        Poll = Symbol<decltype(Poll)>("av_client_poll");
        FreeEvent = Symbol<decltype(FreeEvent)>("av_event_free");
        Release = Symbol<decltype(Release)>("av_client_release");
        if (!Version || Version() != 1 || !Create || !Poll || !FreeEvent || !Release)
            return Fail("AuroraView C ABI v1 is required");

        if (Fixed)
        {
            const auto Features = Symbol<uint32_t(*)()>("av_client_features");
            if (!Features || !(Features() & 1u))
                return Fail("The bundled AuroraView DLL lacks fixed_assets support");
            Request = Symbol<decltype(Request)>("av_client_request");
            Wait = Symbol<decltype(Wait)>("av_operation_wait");
            if (!Request || !Wait) return Fail("Missing native reply support");
        }
        std::wstring Entry = Root + (Fixed ? L"/Resources/Assistant/assistant-entry.html"
                                          : L"/Resources/Assistant/index.html");
        for (wchar_t& C : Entry)
        {
            if (C == L'\\') C = L'/';
            if (C < 32 || C == L'"') return Fail("Invalid plugin path");
        }
        const int Size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, Entry.c_str(),
            -1, nullptr, 0, nullptr, nullptr);
        if (Size <= 0) return Fail("Invalid plugin path");
        std::vector<char> Path(Size);
        if (!WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, Entry.c_str(),
            -1, Path.data(), Size, nullptr, nullptr)) return Fail("Invalid plugin path");
        std::string Config;
        if (Fixed)
        {
            // Refuse ordinary assets mode if the installed FFI predates
            // fixed_assets. Only the three dedicated panel calls are exposed.
            std::string Resources;
            const std::wstring Prefix = L"Resources/Assistant/";
            for (const FFile& File : Manifest)
            {
                const std::wstring Name = File.RelativePath;
                if (Name.compare(0, Prefix.size(), Prefix) != 0) continue;
                const std::wstring Relative = Name.substr(Prefix.size());
                if (Relative != L"assistant-entry.js" && Relative != L"host.js"
                    && Relative.compare(0, 7, L"assets/") != 0) continue;
                if (Relative.find_first_not_of(L"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./-")
                    != std::wstring::npos) return Fail("Invalid native asset name");
                if (!Resources.empty()) Resources += ',';
                Resources += '"';
                for (wchar_t Ch : Relative) Resources += static_cast<char>(Ch);
                Resources += '"';
            }
            Config = std::string(R"({"content":{"kind":"fixed_assets","value":{"entry":")")
                + Path.data() + R"(","resources":[)" + Resources
                + R"(]}},"title":"DCC Buddy for Unreal","width":440,"height":600,"dev_tools":false,)"
                  R"("call_timeout_ms":70000,"bindings":["assistant.identity","assistant.read","assistant.progress","assistant.dispatch","assistant.workspace","assistant.dictation"],"events":[]})";
        }
        else
        {
            Config = std::string("{\"content\":{\"kind\":\"assets\",\"value\":\"")
                + Path.data() + "\"},\"title\":\"Unreal Assistant (offline)\",\"width\":440,"
                  "\"height\":600,\"dev_tools\":false,\"bindings\":[],\"events\":[]}";
        }
        const av_status Status = Create(Config.c_str(), &Client);
        if (Status == AV_UNSUPPORTED) return Fail("Build auroraview-ffi with the native feature");
        if (Status != AV_OK || !Client) return Fail("AuroraView WebView2 startup failed");
        return nullptr;
    }

    bool IsOpen()
    {
        if (!Client) return false;
        av_event Event = {};
        const av_status Status = Poll(Client, 0, &Event);
        if (Status == AV_TIMEOUT) return true;
        // An unbound offline view expects no calls. Retire on close or error.
        if (Status == AV_OK) FreeEvent(&Event);
        Close();
        return false;
    }

    // Only the owned background worker consumes the FFI queue. Reply values
    // come from the typed session or the native UUID formatter.
    template <typename FHandler>
    bool PumpOne(FHandler Handle)
    {
        if (!Client || !Request || !Wait) return false;
        av_event Event = {};
        const av_status Status = Poll(Client, 50, &Event);
        if (Status == AV_TIMEOUT) return true;
        if (Status != AV_OK) return false;
        const uint64_t Id = Event.id;
        const bool IsCall = Event.kind == AV_CALL && Id && Event.name && Event.json;
        const std::string Name = IsCall ? Event.name : "";
        const std::string Params = IsCall ? Event.json : "";
        FreeEvent(&Event);
        if (!IsCall || (Name != "assistant.identity" && Name != "assistant.read"
            && Name != "assistant.progress" && Name != "assistant.workspace" && Name != "assistant.dictation"
            && Name != "assistant.dispatch")) return false;
        std::string Value;
        const bool Ok = Handle(Name, Params, Value) && !Value.empty() && Value.size() <= 4 * 1024 * 1024;
        const std::string Reply = Ok
            ? std::string(R"({"command":"resolve","id":)") + std::to_string(Id) + ",\"value\":" + Value + "}"
            : std::string(R"({"command":"reject","id":)") + std::to_string(Id)
                + R"(,"code":"UNAVAILABLE","message":"The native Assistant session is unavailable."})";
        av_handle Operation = 0;
        if (Request(Client, Reply.c_str(), &Operation) != AV_OK || !Operation) return false;
        return Wait(Operation, 2000) == AV_OK;
    }

    void Close()
    {
        if (Client) Release(Client);
        Client = 0;
        Files.Clear();
    }

private:
    const char* Fail(const char* Message)
    {
        Close();
        return Message;
    }

    template <typename T>
    T Symbol(const char* Name) const
    {
        FARPROC Address = GetProcAddress(Module, Name);
        T Function = nullptr;
        static_assert(sizeof(Function) == sizeof(Address), "Unexpected function pointer size");
        memcpy(&Function, &Address, sizeof(Function));
        return Function;
    }

    FVerifiedFiles Files;
    // Keep one DLL reference for the process. A timed-out native start may
    // still be unwinding on Core's window thread. Never unload code under it.
    HMODULE Module = nullptr;
    av_handle Client = 0;
    decltype(&av_client_poll) Poll = nullptr;
    decltype(&av_event_free) FreeEvent = nullptr;
    decltype(&av_client_release) Release = nullptr;
    decltype(&av_client_request) Request = nullptr;
    decltype(&av_operation_wait) Wait = nullptr;
};
}
