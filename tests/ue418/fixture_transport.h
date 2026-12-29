#pragma once

// Compiled only in the private test directory. Requests go to stdout and
// replies come from stdin. No WinHTTP library or listening socket is used.
#include "AssistantStatus.h"
#include <iostream>
#include <windows.h>

namespace Assistant418
{
class FLoopback
{
public:
    static uint64_t NowMs() { return Elapsed(); }

    struct FReply
    {
        DWORD Status = 0;
        std::string Body;
        bool CannotConnect = false;
    };

    bool Bind(const FRegistration& Owner, bool* Missing = nullptr)
    {
        if (Missing) *Missing = Offline();
        Bound = Owner;
        Replacement = Replaced();
        return Current(Owner);
    }

    bool Current(const FRegistration& Owner) const
    {
        return !Offline() && Replacement == Replaced()
            && Bound.Matches(Owner) && Owner.IsLocal(GetCurrentProcessId());
    }

    bool Post(const FRegistration& Owner, const std::atomic<bool>& Cancelled,
        std::string Request, const std::string& Grant, DWORD TimeoutMs, DWORD Limit, FReply& Reply) const
    {
        if (!Current(Owner) || Cancelled.load()) return false;
        std::cout << '@' << Grant << '\t' << TimeoutMs << '\t' << Request << std::endl;
        uint64_t Advance = 0;
        if (!(std::cin >> Advance) || std::cin.get() != '\t'
            || !(std::cin >> Reply.Status) || std::cin.get() != '\t'
            || !std::getline(std::cin, Reply.Body)) return false;
        if (Advance >= TimeoutMs)
        {
            Elapsed() += TimeoutMs;
            return false;
        }
        Elapsed() += Advance;
        Reply.CannotConnect = Reply.Status == 0; // Pipe-only connection refusal.
        return Reply.Body.size() <= Limit && (Reply.Status == 200 || Reply.Status == 409);
    }

private:
    static uint64_t& Elapsed()
    {
        static uint64_t Value = 0;
        return Value;
    }

    static bool Replaced()
    {
        return GetEnvironmentVariableW(L"AV_TEST_REPLACED_BROKER", nullptr, 0) != 0;
    }

    static bool Offline()
    {
        return GetEnvironmentVariableW(L"AV_TEST_MISSING_BROKER", nullptr, 0) != 0;
    }

    FRegistration Bound;
    bool Replacement = false;
};
}
