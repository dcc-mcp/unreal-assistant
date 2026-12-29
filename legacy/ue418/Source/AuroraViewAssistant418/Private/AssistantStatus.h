#pragma once

#include <array>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>

namespace Assistant418
{
// A value snapshot, never a reference to the provider or a UE object.
// Preserve FGuid's numeric A/B/C/D order, independent of machine endianness.
struct FRegistration
{
    std::array<uint32_t, 4> Id = {};
    uint32_t HostPid = 0;
    uint64_t Generation = 0;

    bool Matches(const FRegistration& Other) const
    {
        return Id == Other.Id && HostPid == Other.HostPid && Generation == Other.Generation;
    }

    bool IsLocal(uint32_t ProcessId) const
    {
        return HostPid && HostPid == ProcessId && Generation && (Id[0] | Id[1] | Id[2] | Id[3]);
    }

    std::string CanonicalId() const
    {
        char Text[37] = {};
        const int Count = std::snprintf(Text, sizeof(Text), "%08x-%04x-%04x-%04x-%04x%08x",
            Id[0], Id[1] >> 16, Id[1] & 0xffffu, Id[2] >> 16, Id[2] & 0xffffu, Id[3]);
        return Count == 36 ? std::string(Text, 36) : std::string();
    }

    std::string StatusBody(uint32_t ProcessId) const
    {
        if (!IsLocal(ProcessId)) return {};
        const auto IdText = CanonicalId();
        if (IdText.empty()) return {};
        char Body[200];
        const int Count = std::snprintf(Body, sizeof(Body),
            "{\"version\":1,\"operation\":\"status\",\"instance\":{\"dccType\":\"unreal\","
            "\"instanceId\":\"%s\",\"pid\":%u},\"payload\":{}}", IdText.c_str(), ProcessId);
        return Count > 0 && size_t(Count) < sizeof(Body) ? std::string(Body, Count) : std::string();
    }
};

// Only two small, closed wire shapes are accepted. Consume whole JSON tokens,
// including punctuation. No escaped strings, extra fields, duplicates or
// arbitrary values (in particular no URLs to pass through to an HTTP library).
class FStatusJson
{
public:
    static uint16_t DescriptorPort(const std::string& Text)
    {
        FStatusJson Json(Text);
        if (!Json.Take("{")) return 0;
        bool Version = false;
        unsigned Port = 0;
        do
        {
            if (!Version && Json.Take("\"version\""))
            {
                if (!Json.Take(":") || !Json.Take("1")) return 0;
                Version = true;
            }
            else if (!Port && Json.Take("\"endpoint\""))
            {
                if (!Json.Take(":") || !Json.Take("\"http://127.0.0.1:")) return 0;
                if (Json.Pos == Text.size() || Text[Json.Pos] == '0') return 0;
                while (Json.Pos < Text.size() && Text[Json.Pos] >= '0' && Text[Json.Pos] <= '9')
                {
                    Port = Port * 10 + unsigned(Text[Json.Pos++] - '0');
                    if (Port > 65535) return 0;
                }
                if (!Port || !Json.Literal("/assistant/v1\"")) return 0;
            }
            else return 0;
        } while (Json.Take(","));
        return Version && Json.Finish() ? uint16_t(Port) : 0;
    }

    // Without a grant, the v1 broker can ONLY return pairingRequired.
    static bool PairingRequired(const std::string& Text)
    {
        FStatusJson Json(Text);
        if (!Json.Take("{")) return false;
        bool Version = false, Ok = false, Data = false;
        do
        {
            if (!Version && Json.Take("\"version\""))
            {
                if (!Json.Take(":") || !Json.Take("1")) return false;
                Version = true;
            }
            else if (!Ok && Json.Take("\"ok\""))
            {
                if (!Json.Take(":") || !Json.Take("true")) return false;
                Ok = true;
            }
            else if (!Data && Json.Take("\"data\""))
            {
                if (!Json.Take(":") || !Json.Take("{") || !Json.Take("\"state\"")
                    || !Json.Take(":") || !Json.Take("\"pairingRequired\"") || !Json.Take("}"))
                    return false;
                Data = true;
            }
            else return false;
        } while (Json.Take(","));
        return Version && Ok && Data && Json.Finish();
    }

private:
    explicit FStatusJson(const std::string& Source) : Text(Source) {}

    void SkipSpace()
    {
        while (Pos < Text.size() && (Text[Pos] == ' ' || Text[Pos] == '\t'
            || Text[Pos] == '\n' || Text[Pos] == '\r')) ++Pos;
    }

    bool Literal(const char* Token)
    {
        const size_t Size = std::strlen(Token);
        if (Text.compare(Pos, Size, Token)) return false;
        Pos += Size;
        return true;
    }

    bool Take(const char* Token)
    {
        SkipSpace();
        return Literal(Token);
    }

    bool Finish()
    {
        if (!Take("}")) return false;
        SkipSpace();
        return Pos == Text.size();
    }

    const std::string& Text;
    size_t Pos = 0;
};
}
