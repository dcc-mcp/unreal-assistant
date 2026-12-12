#include "AssistantProbe.h"
#include <cstdlib>

using namespace Assistant418;

static void Require(bool Condition, int Line)
{
    if (!Condition)
    {
        std::fprintf(stderr, "Probe check failed at line %d\n", Line);
        std::exit(1);
    }
}

#define REQUIRE(Expression) Require((Expression), __LINE__)

static void CheckProtocol()
{
    const std::string Prefix = "{\"version\":1,\"endpoint\":\"http://127.0.0.1:";
    const std::string Suffix = "/assistant/v1\"}";
    REQUIRE(FStatusJson::DescriptorPort(Prefix + "1" + Suffix) == 1);
    REQUIRE(FStatusJson::DescriptorPort(Prefix + "65535" + Suffix) == 65535);
    for (const auto& Port : {"", "0", "01", "65536", "-1", "3.5", " 7", "7 ", "8@localhost:1"})
        REQUIRE(!FStatusJson::DescriptorPort(Prefix + Port + Suffix));
    const std::string Valid = Prefix + "1234" + Suffix;
    REQUIRE(!FStatusJson::DescriptorPort(Valid + std::string("\0", 1)));
    REQUIRE(!FStatusJson::DescriptorPort("{\"version\":1," + Valid.substr(1)));
    REQUIRE(!FStatusJson::DescriptorPort("{\"another\":true," + Valid.substr(1)));
    const std::string Tail = ",\"ok\":true,\"data\":{\"state\":\"pairingRequired\"}}";
    REQUIRE(FStatusJson::PairingRequired("{\"version\":1" + Tail));
    REQUIRE(!FStatusJson::PairingRequired("{\"version\":1,\"ok\":false" + Tail));
    REQUIRE(!FStatusJson::PairingRequired("{\"version\":1.0" + Tail));
    REQUIRE(!FStatusJson::PairingRequired("{\"version\":1" + Tail + "x"));
}

static EProbeResult Finish(FRegistrationProbe& Probe, const FRegistration& Owner)
{
    const ULONGLONG End = GetTickCount64() + 5000;
    while (GetTickCount64() < End)
    {
        const auto Result = Probe.Poll(Owner);
        if (Result != EProbeResult::Pending) return Result;
        Sleep(1);
    }
    return EProbeResult::Pending;
}

int main(int argc, char** argv)
{
    REQUIRE(argc == 2);
    const std::string Mode(argv[1]);
    CheckProtocol();
    const FRegistration Owner = {{{0x00ab00cd, 0x00014234, 0x8abc0123, 0x456789ef}},
        GetCurrentProcessId(), 1};
    FRegistration Replaced = Owner;
    ++Replaced.Generation;
    FRegistration Other = Owner;
    ++Other.Id[3];
    FRegistrationProbe Probe;
    if (Mode == "offline")
    {
        FRegistration Invalid = Owner;
        ++Invalid.HostPid;
        REQUIRE(Probe.Start(Invalid, Invalid) == EProbeResult::Offline);
        Invalid = Owner;
        Invalid.Id = {};
        REQUIRE(Probe.Start(Invalid, Invalid) == EProbeResult::Offline);
        Invalid = Owner;
        Invalid.Generation = 0;
        REQUIRE(Probe.Start(Invalid, Invalid) == EProbeResult::Offline);
        REQUIRE(Probe.Start({}, Owner) == EProbeResult::Offline);
        REQUIRE(Probe.Start(Owner, {}) == EProbeResult::Discarded);
        REQUIRE(Probe.Start(Owner, Other) == EProbeResult::Discarded);
        REQUIRE(Probe.Start(Owner, Replaced) == EProbeResult::Discarded);
        REQUIRE(!Probe.IsPending());
        return 0;
    }

    REQUIRE(Probe.Start(Owner, Owner) == EProbeResult::Pending);
    REQUIRE(Probe.Start(Owner, Owner) == EProbeResult::Pending); // no second worker
    if (Mode == "close" || Mode == "destroy" || Mode == "replace" || Mode == "lost")
    {
        // The test server signals once the POST is in flight.
        REQUIRE(std::getchar() == 'x');
        if (Mode == "destroy") return 0;
        if (Mode == "close")
        {
            Probe.Close();
            REQUIRE(!Probe.IsPending());
            REQUIRE(Probe.Start(Other, Other) == EProbeResult::Pending);
            REQUIRE(Finish(Probe, Other) == EProbeResult::PairingRequired);
        }
        else
        {
            const auto First = Probe.Poll(Mode == "lost" ? FRegistration{} : Replaced);
            REQUIRE(First == EProbeResult::Discarded ||
                (First == EProbeResult::Pending && Finish(Probe, Owner) == EProbeResult::Discarded));
        }
    }
    else
    {
        const auto Result = Finish(Probe, Owner);
        REQUIRE(Result == (Mode == "pairing" ? EProbeResult::PairingRequired : EProbeResult::Unavailable));
    }
    REQUIRE(!Probe.IsPending());
    REQUIRE(Probe.Poll(Owner) == EProbeResult::Offline);
    Probe.Close();
    Probe.Close();
    return 0;
}
