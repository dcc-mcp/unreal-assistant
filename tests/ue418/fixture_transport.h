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
    struct FReply
    {
        DWORD Status = 0;
        std::string Body;
        bool CannotConnect = false;
    };

    bool Bind(const FRegistration& Owner, bool* Missing = nullptr)
    {
        if (Missing) *Missing = false;
        Bound = Owner;
        return Current(Owner);
    }

    bool Current(const FRegistration& Owner) const
    {
        return Bound.Matches(Owner) && Owner.IsLocal(GetCurrentProcessId());
    }

    bool Post(const FRegistration& Owner, const std::atomic<bool>& Cancelled,
        std::string Request, const std::string& Grant, DWORD TimeoutMs, DWORD Limit, FReply& Reply) const
    {
        if (!Current(Owner) || Cancelled.load()) return false;
        std::cout << '@' << Grant << '\t' << TimeoutMs << '\t' << Request << std::endl;
        if (!(std::cin >> Reply.Status) || std::cin.get() != '\t'
            || !std::getline(std::cin, Reply.Body)) return false;
        return Reply.Body.size() <= Limit && (Reply.Status == 200 || Reply.Status == 409);
    }

private:
    FRegistration Bound;
};
}
