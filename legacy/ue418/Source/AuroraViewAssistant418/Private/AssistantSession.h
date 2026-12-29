#pragma once

#include "AssistantStatus.h"
#include <atomic>
#include <functional>
#include <memory>
#include <string>

namespace Assistant418
{
namespace Panel { struct FState; }

// One instance per panel. Serialize Handle and Close on the panel worker.
// The owner cancels on registration loss and checks the generation again
// before publishing a reply. Close is terminal, including after cancellation.
// Handoff negotiation belongs to the grant. Only a complete, successful read
// authorizes selectors for the next dispatch. The broker enforces their TTL.
// A narrow progress call reads events after the last reconciled cursor and
// returns only the visible, cumulative text for an already authorized run.
class FPanelSession
{
public:
    // Optional, one-shot notification for the first validated read only.
    // A standalone session or an offline test has no activation authority.
    using FOnOffline = std::function<void(const FRegistration&)>;
    explicit FPanelSession(FOnOffline OnOffline = {});
    ~FPanelSession();
    FPanelSession(const FPanelSession&) = delete;
    FPanelSession& operator=(const FPanelSession&) = delete;

    bool Handle(const FRegistration& Bound, const std::string& Method, const std::string& ParamsJson,
        const std::atomic<bool>& Cancelled, std::string& ResultJson);
    void Close();

private:
    std::unique_ptr<Panel::FState> State;
};
}
