#pragma once

// Used only on the native panel worker, never by a web method or a status probe.
#include "AssistantStatus.h"
#include <windows.h>
#include <objbase.h>
#include <shellapi.h>
#include <cwchar>
#include <vector>

namespace Assistant418
{
namespace DesktopLaunch
{
inline bool Enabled()
{
    wchar_t Value[2] = {};
    if (GetEnvironmentVariableW(L"DCC_BUDDY_AUTOSTART", Value, 2) == 1 && Value[0] == L'1')
        return false;
    const DWORD Length = GetEnvironmentVariableW(L"DCC_BUDDY_LAUNCH_DESKTOP", Value, 2);
    return Length == 0 ? GetLastError() == ERROR_ENVVAR_NOT_FOUND : Length == 1 && Value[0] == L'1';
}

inline std::wstring Url(const FRegistration& Owner, uint32_t ProcessId)
{
    // FGuid stores the third UUID group in the low half of B and the
    // RFC variant in the high bits of C. No URL fields come from the page.
    if (!Owner.IsLocal(ProcessId) || (Owner.Id[1] & 0xf000u) != 0x4000u
        || (Owner.Id[2] & 0xc0000000u) != 0x80000000u) return {};
    const std::string Id = Owner.CanonicalId();
    if (Id.empty()) return {};
    return L"dcc-buddy://launch?dcc=unreal&instanceId=" + std::wstring(Id.begin(), Id.end())
        + L"&dccPid=" + std::to_wstring(ProcessId);
}

inline std::wstring HandlerPath(const std::wstring& Command)
{
    const std::wstring Suffix = L"\" --protocol \"%1\"";
    const std::wstring Leaf = L"\\dcc-mcp-desktop.exe";
    if (Command.size() < 5 + Leaf.size() + Suffix.size() || Command.front() != L'"'
        || Command.compare(Command.size() - Suffix.size(), Suffix.size(), Suffix)) return {};
    const std::wstring Path = Command.substr(1, Command.size() - Suffix.size() - 1);
    if (!((Path[0] >= L'A' && Path[0] <= L'Z') || (Path[0] >= L'a' && Path[0] <= L'z'))
        || Path[1] != L':' || Path[2] != L'\\'
        || Path.compare(Path.size() - Leaf.size(), Leaf.size(), Leaf)) return {};
    for (size_t I = 3; I < Path.size(); ++I)
    {
        const wchar_t C = Path[I];
        if (C < 32 || std::wcschr(L"\"%:/<>|?*", C)) return {};
        if (C == L'\\' && (Path[I - 1] == L'\\' || Path[I - 1] == L'.' || Path[I - 1] == L' '))
            return {};
    }
    return Path;
}

// Keep registration validation independently testable without touching HKCR.
template <typename TQuery>
bool ReadHandler(HKEY Scheme, HKEY Key, std::wstring& Command, TQuery Query)
{
    wchar_t Marker = 1;
    DWORD Type = 0, Size = sizeof(Marker);
    if (Query(Scheme, L"URL Protocol", nullptr, &Type, reinterpret_cast<BYTE*>(&Marker), &Size)
        != ERROR_SUCCESS || Type != REG_SZ || Size != sizeof(Marker) || Marker != 0) return false;
    if (Query(Key, L"DelegateExecute", nullptr, nullptr, nullptr, nullptr) != ERROR_FILE_NOT_FOUND)
        return false;
    Size = 0;
    if (Query(Key, nullptr, nullptr, &Type, nullptr, &Size) != ERROR_SUCCESS
        || Type != REG_SZ || !Size || Size > 32768 * sizeof(wchar_t) || Size % sizeof(wchar_t))
        return false;
    std::vector<wchar_t> Data(Size / sizeof(wchar_t));
    DWORD Read = Size;
    if (Query(Key, nullptr, nullptr, &Type, reinterpret_cast<BYTE*>(Data.data()), &Read)
        != ERROR_SUCCESS || Type != REG_SZ || Read != Size || Data.back() != 0) return false;
    Command.assign(Data.data(), Data.size() - 1);
    return Command.find(L'\0') == std::wstring::npos;
}

class FWindowsProtocol
{
public:
    FWindowsProtocol() = default;
    FWindowsProtocol(const FWindowsProtocol&) = delete;
    FWindowsProtocol& operator=(const FWindowsProtocol&) = delete;
    ~FWindowsProtocol() { if (Scheme) RegCloseKey(Scheme); }

    bool Registered(std::wstring& Command)
    {
        if (RegOpenKeyExW(HKEY_CLASSES_ROOT, L"dcc-buddy", 0, KEY_READ, &Scheme) != ERROR_SUCCESS)
            return false;
        HKEY Key = nullptr;
        if (RegOpenKeyExW(Scheme, L"shell\\open\\command", 0, KEY_QUERY_VALUE, &Key) != ERROR_SUCCESS)
            return false;
        const bool Ok = ReadHandler(Scheme, Key, Command, RegQueryValueExW);
        RegCloseKey(Key);
        return Ok;
    }

    bool Installed(const std::wstring& Path) const
    {
        const wchar_t Drive[] = {Path[0], L':', L'\\', 0};
        if (GetDriveTypeW(Drive) != DRIVE_FIXED) return false;
        const DWORD Attributes = GetFileAttributesW(Path.c_str());
        return Attributes != INVALID_FILE_ATTRIBUTES
            && !(Attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT));
    }

    bool Open(const std::wstring& Link) const
    {
        // Bind the open verb to the inspected class. Never fall back to
        // another association, a command interpreter or the app chooser.
        const HRESULT Init = CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE);
        if (FAILED(Init) && Init != RPC_E_CHANGED_MODE) return false;
        SHELLEXECUTEINFOW Info = {};
        Info.cbSize = sizeof(Info);
        Info.fMask = SEE_MASK_FLAG_NO_UI | SEE_MASK_NOASYNC | SEE_MASK_CLASSKEY;
        Info.hkeyClass = Scheme;
        Info.lpVerb = L"open";
        Info.lpFile = Link.c_str();
        Info.nShow = SW_SHOWNORMAL;
        const bool Ok = ShellExecuteExW(&Info) != FALSE;
        if (SUCCEEDED(Init)) CoUninitialize();
        return Ok;
    }

private:
    HKEY Scheme = nullptr;
};

template <typename TProtocol, typename TCurrent>
bool Request(const FRegistration& Owner, TProtocol& Protocol, TCurrent Current)
{
    if (!Enabled() || !Current()) return false;
    const std::wstring Link = Url(Owner, GetCurrentProcessId());
    std::wstring Command;
    if (Link.empty() || !Protocol.Registered(Command)) return false;
    const std::wstring Path = HandlerPath(Command);
    return !Path.empty() && Protocol.Installed(Path) && Current() && Protocol.Open(Link);
}
}
}
