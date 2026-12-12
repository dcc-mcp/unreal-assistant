#pragma once

#include "AssistantStatus.h"
#include <atomic>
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
class FPanelSession
{
public:
    FPanelSession();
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
