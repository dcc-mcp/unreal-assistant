#include "AssistantSession.h"

#include "CoreMinimal.h"
#include "Misc/DateTime.h"
#include "Misc/Guid.h"
#include "Policies/CondensedJsonPrintPolicy.h"
#include "Serialization/JsonSerializer.h"

#include "Windows/AllowWindowsPlatformTypes.h"
#include "AssistantLoopback.h"
#include "Windows/HideWindowsPlatformTypes.h"

namespace Assistant418
{
namespace Panel
{
using FObject = TSharedPtr<FJsonObject>;
using FValue = TSharedPtr<FJsonValue>;
using FArray = TArray<FValue>;

constexpr int32 MaxText = 4096;
constexpr int32 MaxImage = 1024 * 1024;
constexpr int32 MaxSessions = 16;
constexpr int32 MaxTargets = 7;
constexpr int32 MaxHandoffs = 16;
constexpr int32 MaxNoteBytes = 2048;
constexpr size_t MaxRequest = 2 * 1024 * 1024;
constexpr uint32 MaxResponse = 4 * 1024 * 1024;
const TCHAR* const AgentId = TEXT("dcc-assistant");
const TCHAR* const LevelSkill = TEXT("unreal-level");

bool Same(const FString& A, const FString& B)
{
    return A.Equals(B, ESearchCase::CaseSensitive);
}

bool Same(const FString& A, const TCHAR* B)
{
    return FCString::Strcmp(*A, B) == 0;
}

// UE 4.18 FString keys are case-insensitive and TryGetStringField coerces
// numbers and booleans. Wire names, IDs, and JSON types must match exactly.
FValue Field(const FObject& Object, const TCHAR* Name, EJson Type)
{
    if (Object.IsValid())
    {
        for (const auto& Pair : Object->Values)
            if (Pair.Value->Type == Type && Same(Pair.Key, Name)) return Pair.Value;
    }
    return {};
}

FObject ObjectOf(const FValue& Value)
{
    return Value.IsValid() && Value->Type == EJson::Object ? Value->AsObject() : FObject();
}

FObject Child(const FObject& Object, const TCHAR* Name)
{
    return ObjectOf(Field(Object, Name, EJson::Object));
}

const FArray* Array(const FObject& Object, const TCHAR* Name)
{
    const auto Value = Field(Object, Name, EJson::Array);
    return Value.IsValid() ? &Value->AsArray() : nullptr;
}

FString String(const FObject& Object, const TCHAR* Name)
{
    const auto Value = Field(Object, Name, EJson::String);
    return Value.IsValid() ? Value->AsString() : FString();
}

bool Integer(const FObject& Object, const TCHAR* Name, int64& Out)
{
    const auto Value = Field(Object, Name, EJson::Number);
    if (!Value.IsValid()) return false;
    const double Number = Value->AsNumber();
    if (!(Number >= -1 && Number <= 9007199254740991.0)) return false;
    Out = static_cast<int64>(Number);
    return Number == static_cast<double>(Out);
}

int32 Utf8Bytes(const FString& Text)
{
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, *Text, Text.Len(), nullptr, 0, nullptr, nullptr);
}

bool Fits(const FString& Text, int32 Limit)
{
    const int32 Bytes = Utf8Bytes(Text);
    return Bytes > 0 && Bytes <= Limit;
}

// Bound nesting and DOM growth before using the legacy reader. It pops its
// parse stack on a closing delimiter, accepts a missing final value and folds
// duplicate members. Count wire fields and compare to the parsed tree.
bool CheckWire(const std::string& Bytes, int32& Fields)
{
    const size_t Start = Bytes.find_first_not_of(" \t\r\n");
    if (Start == std::string::npos || Bytes[Start] != '{') return false;
    char Ends[16];
    size_t Depth = 0;
    char Previous = 0;
    int32 Separators = 0;
    for (size_t I = Start; I < Bytes.size(); ++I)
    {
        const char C = Bytes[I];
        if (C == ' ' || C == '\t' || C == '\r' || C == '\n') continue;
        if (!Depth && I != Start) return false;
        if (C == '"')
        {
            while (++I < Bytes.size() && Bytes[I] != '"')
            {
                if (static_cast<unsigned char>(Bytes[I]) < 32) return false;
                if (Bytes[I] == '\\' && (++I == Bytes.size() || Bytes.compare(I, 5, "u0000") == 0))
                    return false;
            }
            if (I == Bytes.size()) return false;
        }
        else if (C == '{' || C == '[')
        {
            if (Depth == sizeof(Ends)) return false;
            Ends[Depth++] = C == '{' ? '}' : ']';
        }
        else if (C == '}' || C == ']')
        {
            if (!Depth || Ends[--Depth] != C || Previous == ':' || Previous == ',') return false;
        }
        else if (C == ',' || C == ':')
        {
            if (++Separators > 131072) return false;
            if (C == ':') ++Fields;
        }
        else if (C == '\0' || (C >= 'A' && C <= 'Z' && C != 'E')) return false;
        Previous = C;
    }
    return !Depth;
}

int32 CountFields(const FValue& Value)
{
    int32 Count = 0;
    if (Value->Type == EJson::Object)
        for (const auto& Pair : Value->AsObject()->Values) Count += 1 + CountFields(Pair.Value);
    if (Value->Type == EJson::Array)
        for (const auto& Item : Value->AsArray()) Count += CountFields(Item);
    return Count;
}

FObject Decode(const std::string& Bytes)
{
    int32 Fields = 0;
    if (!CheckWire(Bytes, Fields)) return {};
    const int32 Length = static_cast<int32>(Bytes.size());
    FString Text;
    auto& Chars = Text.GetCharArray();
    Chars.SetNumUninitialized(Length + 1);
    const int32 Written = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS,
        Bytes.data(), Length, Chars.GetData(), Length);
    if (!Written) return {};
    Chars.SetNum(Written + 1, false);
    Chars[Written] = 0;
    FValue Root;
    if (!FJsonSerializer::Deserialize(TJsonReaderFactory<>::Create(MoveTemp(Text)), Root)
        || CountFields(Root) != Fields) return {};
    return ObjectOf(Root);
}

bool Encode(const FObject& Object, std::string& Bytes)
{
    FString Text;
    auto Writer = TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Text);
    if (!FJsonSerializer::Serialize(Object.ToSharedRef(), Writer)) return false;
    const int32 Size = Utf8Bytes(Text);
    if (!Size) return false;
    Bytes.resize(Size);
    if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, *Text, Text.Len(),
        &Bytes[0], Size, nullptr, nullptr) != Size) return false;
    // 4.18's writer escapes the common control characters only.
    const char* Hex = "0123456789abcdef";
    std::string Escaped;
    size_t Begin = 0;
    for (size_t I = 0; I < Bytes.size(); ++I)
    {
        const unsigned char C = Bytes[I];
        if (C < 32)
        {
            Escaped.append(Bytes, Begin, I - Begin).append("\\u00");
            Escaped += Hex[C >> 4];
            Escaped += Hex[C & 15];
            Begin = I + 1;
        }
    }
    if (Begin)
    {
        Escaped.append(Bytes, Begin, std::string::npos);
        Bytes.swap(Escaped);
    }
    return true;
}

bool Identifier(const FString& Id)
{
    if (Id.IsEmpty() || Id.Len() > 100) return false;
    for (TCHAR C : Id)
        if (!((C >= 'A' && C <= 'Z') || (C >= 'a' && C <= 'z') || (C >= '0' && C <= '9')
            || C == '-' || C == '_')) return false;
    return true;
}

FString InstanceId(const FRegistration& Owner)
{
    return FGuid(Owner.Id[0], Owner.Id[1], Owner.Id[2], Owner.Id[3])
        .ToString(EGuidFormats::DigitsWithHyphens).ToLower();
}

bool Uuid(const FString& Text)
{
    // ParseExact in 4.18 indexes the separators before checking the length.
    FGuid Id;
    return Text.Len() == 36 && FGuid::ParseExact(Text, EGuidFormats::DigitsWithHyphens, Id)
        && Id.IsValid() && Same(Text, Id.ToString(EGuidFormats::DigitsWithHyphens).ToLower());
}

bool Digest(const FString& Text)
{
    if (Text.Len() != 64) return false;
    for (TCHAR C : Text)
        if (!FChar::IsHexDigit(C)) return false;
    return true;
}

struct FPeer
{
    FString Host;
    FString Instance;
    int64 Pid = 0;

    bool Parse(const FObject& Row)
    {
        Host = String(Row, TEXT("dccType"));
        Instance = String(Row, TEXT("instanceId"));
        return (Same(Host, TEXT("maya")) || Same(Host, TEXT("unreal")) || Same(Host, TEXT("houdini"))
            || Same(Host, TEXT("3dsmax")) || Same(Host, TEXT("blender")))
            && Uuid(Instance) && Integer(Row, TEXT("pid"), Pid) && Pid > 0 && Pid <= MAX_uint32;
    }

    bool IsOwner(const FRegistration& Owner) const
    {
        return Same(Host, TEXT("unreal")) && Pid == Owner.HostPid
            && Same(Instance, InstanceId(Owner));
    }

    bool IsRemote(const FRegistration& Owner) const
    {
        // A peer must be a distinct registered process. A mismatched host
        // string cannot turn this instance or PID into another destination.
        return Pid != Owner.HostPid && !Same(Instance, InstanceId(Owner));
    }

    void Project(const FObject& Public) const
    {
        Public->SetStringField(TEXT("dccType"), Host);
        Public->SetStringField(TEXT("instanceId"), Instance);
        Public->SetNumberField(TEXT("pid"), static_cast<double>(Pid));
    }
};

// Rebuild public rows from typed fields. The label and short display detail
// never select a process. Only the opaque id from this grant can be sent.
bool ProjectCard(const FObject& Row, const FObject& Public, bool WithDigest)
{
    const auto Label = Field(Row, TEXT("label"), EJson::String);
    const auto Detail = Field(Row, TEXT("detail"), EJson::String);
    const FString Id = String(Row, TEXT("id"));
    if (!Uuid(Id) || !Label.IsValid() || Label->AsString().TrimStartAndEnd().IsEmpty()
        || !Detail.IsValid()) return false;
    Public->SetStringField(TEXT("id"), Id);
    Public->SetField(TEXT("label"), Label);
    Public->SetField(TEXT("detail"), Detail);
    if (WithDigest)
    {
        const FString Hash = String(Row, TEXT("sha256"));
        if (!Digest(Hash)) return false;
        Public->SetStringField(TEXT("sha256"), Hash);
    }
    return true;
}

// Optional broker provenance is display-only. Never add any of these
// fields to the selector lists or accept them in a send context.
bool ProjectOrigin(const FObject& Row, const FObject& Public, const FString& Sender,
    const FString& SenderSession = FString())
{
    const auto MatchIfPresent = [&](const TCHAR* Name, const FString& Expected)
    {
        if (!Row->HasField(Name)) return true;
        if (!Same(String(Row, Name), Expected)) return false;
        Public->SetStringField(Name, Expected);
        return true;
    };
    if (!MatchIfPresent(TEXT("clientId"), Sender)
        || !MatchIfPresent(TEXT("recordId"), String(Row, TEXT("id")))
        || !MatchIfPresent(TEXT("kind"), TEXT("handoff"))) return false;
    if (Row->HasField(TEXT("contextId")))
    {
        const FString Context = String(Row, TEXT("contextId"));
        // Only the sending host can also check its own session selection.
        if (!Identifier(Context) || (!SenderSession.IsEmpty() && !Same(Context, SenderSession)))
            return false;
        Public->SetStringField(TEXT("contextId"), Context);
    }
    return true;
}

bool ProjectIncoming(const FObject& Row, const FRegistration& Owner, const FObject& Public)
{
    FPeer Source, Target;
    const auto Note = Field(Row, TEXT("note"), EJson::String);
    if (!Source.Parse(Child(Row, TEXT("source"))) || !Source.IsRemote(Owner)
        || !Target.Parse(Child(Row, TEXT("target"))) || !Target.IsOwner(Owner)
        || !ProjectOrigin(Row, Public, Source.Instance)
        || !Note.IsValid() || (!Note->AsString().IsEmpty() && !Fits(Note->AsString(), MaxNoteBytes)))
        return false;
    auto From = MakeShared<FJsonObject>();
    auto To = MakeShared<FJsonObject>();
    Source.Project(From);
    Target.Project(To);
    Public->SetObjectField(TEXT("source"), From);
    Public->SetObjectField(TEXT("target"), To);
    // Legacy brokers may still include text. Only an explicit reference
    // may resolve it in the broker, never publish it in the picker.
    Public->SetStringField(TEXT("note"), TEXT(""));
    return true;
}

struct FHandoffs
{
    TArray<FString> Targets;
    TArray<FString> Incoming;

    bool Project(const FObject& Source, const FObject& Composer, const FRegistration& Owner,
        const FString& Selected)
    {
        if (Source->HasField(TEXT("targets")))
        {
            const auto* Rows = Array(Source, TEXT("targets"));
            if (!Rows || Rows->Num() > MaxTargets) return false;
            FArray Public;
            TArray<FString> Instances;
            for (const auto& Value : *Rows)
            {
                const auto Row = ObjectOf(Value);
                auto Item = MakeShared<FJsonObject>();
                FPeer Peer;
                if (!Peer.Parse(Row) || !ProjectCard(Row, Item, false)) return false;
                if (Peer.IsOwner(Owner)) continue;
                const FString Id = String(Row, TEXT("id"));
                if (!Peer.IsRemote(Owner) || Instances.Contains(Peer.Instance) || Targets.Contains(Id))
                    return false;
                Instances.Add(Peer.Instance);
                Targets.Add(Id);
                Peer.Project(Item);
                Public.Add(MakeShared<FJsonValueObject>(Item));
            }
            Composer->SetArrayField(TEXT("targets"), Public);
        }
        if (Source->HasField(TEXT("handoffs")))
        {
            const auto* Rows = Array(Source, TEXT("handoffs"));
            if (!Rows || Rows->Num() > MaxHandoffs) return false;
            FArray Public;
            for (const auto& Value : *Rows)
            {
                const auto Row = ObjectOf(Value);
                auto Item = MakeShared<FJsonObject>();
                if (!ProjectCard(Row, Item, true) || !ProjectIncoming(Row, Owner, Item)) return false;
                const FString Id = String(Row, TEXT("id"));
                if (Incoming.Contains(Id) || Targets.Contains(Id)) return false;
                Incoming.Add(Id);
                Public.Add(MakeShared<FJsonValueObject>(Item));
            }
            Composer->SetArrayField(TEXT("handoffs"), Public);
        }
        if (!Selected.IsEmpty() && Source->HasField(TEXT("lastHandoff")))
        {
            const auto Row = Child(Source, TEXT("lastHandoff"));
            auto Last = MakeShared<FJsonObject>();
            if (!ProjectCard(Row, Last, true)
                || !ProjectOrigin(Row, Last, InstanceId(Owner), Selected)) return false;
            Composer->SetObjectField(TEXT("lastHandoff"), Last);
        }
        return true;
    }

    static bool Allows(const TArray<FString>& Ids, const FString& Id)
    {
        // Unlike FString::operator== the wire capability is case-sensitive.
        return Ids.FindByPredicate([&](const FString& Item) { return Same(Item, Id); }) != nullptr;
    }
};

struct FConversation
{
    FString Id;
    FString Title;
};

using FList = TArray<FConversation>;

const FConversation* FindSession(const FList& Sessions, const FString& Id)
{
    return Sessions.FindByPredicate([&](const FConversation& Item) { return Same(Item.Id, Id); });
}

bool ImageSize(const FString& Data, int64 Limit)
{
    const int32 Length = Data.Len();
    if (!Length || Length % 4 || Length > ((Limit + 2) / 3) * 4) return false;
    const int32 Padding = Data.EndsWith(TEXT("==")) ? 2 : Data.EndsWith(TEXT("=")) ? 1 : 0;
    if (Length / 4 * 3 - Padding > Limit) return false;
    for (int32 I = 0; I < Length - Padding; ++I)
    {
        const TCHAR C = Data[I];
        if (!((C >= 'A' && C <= 'Z') || (C >= 'a' && C <= 'z') || (C >= '0' && C <= '9')
            || C == '+' || C == '/')) return false;
    }
    return true;
}

struct FComposer
{
    int64 TextBytes = 0;
    int64 ImageBytes = 0;
    bool Available = false;
    bool HasSkill = false;
    FHandoffs Handoffs;

    bool Project(const FObject& Snapshot, const FObject& View, const FRegistration* HandoffOwner)
    {
        if (!Snapshot->HasField(TEXT("composer"))) return true;
        const auto Source = Child(Snapshot, TEXT("composer"));
        const FArray* Skills = Array(Source, TEXT("skills"));
        if (!Skills || Skills->Num() > 1
            || !Integer(Source, TEXT("attachmentBytes"), TextBytes) || TextBytes < 0 || TextBytes > MaxText
            || !Integer(Source, TEXT("imageBytes"), ImageBytes) || ImageBytes < 0 || ImageBytes > MaxImage)
            return false;
        FArray PublicSkills;
        for (const auto& Value : *Skills)
        {
            const auto Skill = ObjectOf(Value);
            if (!Same(String(Skill, TEXT("id")), LevelSkill)) return false;
            auto Public = MakeShared<FJsonObject>();
            Public->SetStringField(TEXT("id"), LevelSkill);
            Public->SetStringField(TEXT("label"), String(Skill, TEXT("label")));
            const FString Detail = String(Skill, TEXT("detail"));
            if (!Detail.IsEmpty()) Public->SetStringField(TEXT("detail"), Detail);
            PublicSkills.Add(MakeShared<FJsonValueObject>(Public));
            HasSkill = true;
        }
        auto Composer = MakeShared<FJsonObject>();
        Composer->SetNumberField(TEXT("attachmentBytes"), static_cast<double>(TextBytes));
        Composer->SetNumberField(TEXT("imageBytes"), static_cast<double>(ImageBytes));
        Composer->SetArrayField(TEXT("skills"), PublicSkills);
        if (HandoffOwner && !Handoffs.Project(Source, Composer, *HandoffOwner,
            String(Snapshot, TEXT("sessionId")))) return false;
        View->SetObjectField(TEXT("composer"), Composer);
        Available = true;
        return true;
    }

    bool ValidContext(const FObject& Context, const FList& Sessions, const FString& Selected,
        const FString& Text) const
    {
        if (!Available || !Context.IsValid()) return false;
        const bool Share = Context->HasField(TEXT("handoffTargetId"));
        const bool Reference = Context->HasField(TEXT("handoffId"));
        if ((Share && Reference) || Context->Values.Num() != (Share || Reference ? 4 : 3))
            return false;
        const auto* Refs = Array(Context, TEXT("referenceSessionIds"));
        const auto* Skills = Array(Context, TEXT("skillIds"));
        const auto* Files = Array(Context, TEXT("attachments"));
        if (!Refs || Refs->Num() > 8 || !Skills || Skills->Num() > 1 || !Files || Files->Num() > 8)
            return false;
        if (Share)
            return !Refs->Num() && !Skills->Num() && !Files->Num()
                && Fits(Text.TrimStartAndEnd(), MaxNoteBytes)
                && FHandoffs::Allows(Handoffs.Targets, String(Context, TEXT("handoffTargetId")));
        if (Reference && (Refs->Num()
            || !FHandoffs::Allows(Handoffs.Incoming, String(Context, TEXT("handoffId"))))) return false;
        for (const auto& Ref : *Refs)
        {
            if (Ref->Type != EJson::String) return false;
            const FString Id = Ref->AsString();
            if (Same(Id, Selected) || !FindSession(Sessions, Id)) return false;
        }
        for (const auto& Skill : *Skills)
            if (!HasSkill || Skill->Type != EJson::String || !Same(Skill->AsString(), LevelSkill)) return false;

        bool HasImage = false;
        for (const auto& Entry : *Files)
        {
            const auto File = ObjectOf(Entry);
            if (!File.IsValid() || File->Values.Num() != 4) return false;
            const FString Name = String(File, TEXT("name"));
            if (!Fits(Name, 255)) return false;
            for (TCHAR C : Name)
                if (C == '/' || C == '\\' || C < 32 || (C >= 127 && C <= 159)) return false;
            const FString Encoding = String(File, TEXT("encoding"));
            const FString Mime = String(File, TEXT("mimeType"));
            const FString Data = String(File, TEXT("data"));
            if (Same(Encoding, TEXT("text")))
            {
                if (!Same(Mime, TEXT("text/plain")) || !Fits(Data, static_cast<int32>(TextBytes))) return false;
            }
            else
            {
                if (Reference || !Same(Encoding, TEXT("base64")) || HasImage || !ImageSize(Data, ImageBytes)
                    || !(Same(Mime, TEXT("image/png")) || Same(Mime, TEXT("image/jpeg"))
                        || Same(Mime, TEXT("image/webp")))) return false;
                HasImage = true;
            }
        }
        return true;
    }
};

// chrono emits up to nine fractional digits. 4.18 ParseIso8601 accepts three.
bool Expiry(const FString& Stamp, FDateTime& Out)
{
    if (Stamp.Len() < 20 || Stamp.Len() > 35 || Stamp[4] != '-' || Stamp[7] != '-'
        || Stamp[10] != 'T' || Stamp[13] != ':' || Stamp[16] != ':') return false;
    for (int32 I = 0; I < 19; ++I)
        if (I != 4 && I != 7 && I != 10 && I != 13 && I != 16
            && (Stamp[I] < '0' || Stamp[I] > '9')) return false;
    int32 Zone = 19;
    if (Stamp[Zone] == '.')
    {
        ++Zone;
        while (Zone < Stamp.Len() && Stamp[Zone] >= '0' && Stamp[Zone] <= '9') ++Zone;
        if (Zone == 20 || Zone > 29) return false;
    }
    const FString Offset = Stamp.Mid(Zone);
    if (!FDateTime::ParseIso8601(*Stamp.Left(FMath::Min(Zone, 23)), Out)) return false;
    if (!Same(Offset, TEXT("Z")))
    {
        if (Offset.Len() != 6 || (Offset[0] != '+' && Offset[0] != '-') || Offset[3] != ':') return false;
        for (int32 I : {1, 2, 4, 5})
            if (Offset[I] < '0' || Offset[I] > '9') return false;
        const int32 Hours = FCString::Atoi(*Offset + 1);
        const int32 Minutes = FCString::Atoi(*Offset + 4);
        if (Hours > 23 || Minutes > 59) return false;
        Out -= FTimespan::FromMinutes((Offset[0] == '-' ? -1 : 1) * (Hours * 60 + Minutes));
    }
    return Out > FDateTime::UtcNow();
}

struct FRun
{
    FString Key;
    FString Text;
    int64 After = -1;
    bool CanCancel = false;
};

bool ActiveStatus(const FString& Status)
{
    return Same(Status, TEXT("queued")) || Same(Status, TEXT("running"))
        || Same(Status, TEXT("retry_wait")) || Same(Status, TEXT("cancel_requested"));
}

bool TerminalStatus(const FString& Status)
{
    return Same(Status, TEXT("completed")) || Same(Status, TEXT("cancelled")) || Same(Status, TEXT("failed"));
}

bool Receipt(const FObject& Data, const FString& Selected, FString& Key, FString& Status)
{
    Key = String(Data, TEXT("runKey"));
    Status = String(Data, TEXT("status"));
    return !Selected.IsEmpty() && Same(String(Data, TEXT("sessionId")), Selected)
        && Identifier(Key) && (ActiveStatus(Status) || TerminalStatus(Status));
}

struct FSnapshot
{
    FList Sessions;
    FComposer Composer;
    FRun Run;
    FString LastUser;
    FString UserMessageId;

    bool ProjectMessages(const FArray& Messages, const FObject& View, FString& Title)
    {
        FArray Public;
        for (const auto& Item : Messages)
        {
            const auto Row = ObjectOf(Item);
            const FString Role = String(Row, TEXT("role"));
            if (!Same(Role, TEXT("user")) && !Same(Role, TEXT("assistant"))) continue;
            const FString Id = String(Row, TEXT("id"));
            const auto Content = Field(Row, TEXT("content"), EJson::String);
            if (Id.IsEmpty() || !Content.IsValid()) return false;
            auto Message = MakeShared<FJsonObject>();
            Message->SetStringField(TEXT("id"), Id);
            Message->SetStringField(TEXT("role"), Role);
            Message->SetField(TEXT("content"), Content);
            const auto Created = Field(Row, TEXT("created_at"), EJson::String);
            if (Created.IsValid()) Message->SetField(TEXT("created_at"), Created);
            Public.Add(MakeShared<FJsonValueObject>(Message));
            if (Same(Role, TEXT("user")))
            {
                UserMessageId = Id;
                LastUser = Content->AsString();
                if (Title.IsEmpty())
                {
                    Title = LastUser.TrimStartAndEnd().Left(48);
                    if (Title.Len() && Title[Title.Len() - 1] >= 0xd800 && Title[Title.Len() - 1] <= 0xdbff)
                        Title = Title.LeftChop(1);
                    Title.ReplaceInline(TEXT("\n"), TEXT(" "));
                    Title.ReplaceInline(TEXT("\r"), TEXT(" "));
                }
            }
        }
        View->SetArrayField(TEXT("messages"), Public);
        return true;
    }

    bool Project(const FObject& Data, const FString& Selected, const FSnapshot& Previous, const FObject& View)
    {
        const auto Agent = Child(Data, TEXT("agent"));
        const auto* Rows = Array(Data, TEXT("sessions"));
        const auto* Messages = Array(Data, TEXT("messages"));
        const auto* Runs = Array(Data, TEXT("runs"));
        if (!Same(String(Agent, TEXT("id")), AgentId) || !Rows || Rows->Num() > MaxSessions
            || !Messages || !Runs) return false;
        if (Selected.IsEmpty())
        {
            if (!Field(Data, TEXT("sessionId"), EJson::Null).IsValid() || Messages->Num() || Runs->Num())
                return false;
        }
        else if (!Same(String(Data, TEXT("sessionId")), Selected)) return false;
        auto PublicAgent = MakeShared<FJsonObject>();
        PublicAgent->SetStringField(TEXT("id"), AgentId);
        PublicAgent->SetStringField(TEXT("name"), String(Agent, TEXT("name")));
        View->SetObjectField(TEXT("agent"), PublicAgent);

        FString FirstUser;
        if (!ProjectMessages(*Messages, View, FirstUser)) return false;
        FArray Public;
        for (const auto& Item : *Rows)
        {
            const auto Row = ObjectOf(Item);
            const FString Id = String(Row, TEXT("id"));
            if (!Identifier(Id) || FindSession(Sessions, Id)
                || !Same(String(Row, TEXT("agent_id")), AgentId)) return false;
            FString Title = String(Row, TEXT("title"));
            // Current v1 omits titles. Retain the first prompt within this grant only.
            const auto* Prior = FindSession(Previous.Sessions, Id);
            if (Title.IsEmpty() && Prior) Title = Prior->Title;
            if (Title.IsEmpty() && Same(Id, Selected)) Title = FirstUser;
            Sessions.Add(FConversation{Id, Title});
            auto Session = MakeShared<FJsonObject>();
            Session->SetStringField(TEXT("id"), Id);
            Session->SetStringField(TEXT("agent_id"), AgentId);
            Session->SetStringField(TEXT("updated_at"), String(Row, TEXT("updated_at")));
            if (!Title.IsEmpty()) Session->SetStringField(TEXT("title"), Title);
            Public.Add(MakeShared<FJsonValueObject>(Session));
        }
        if (!Selected.IsEmpty() && !FindSession(Sessions, Selected)) return false;
        View->SetArrayField(TEXT("sessions"), Public);
        View->SetField(TEXT("sessionId"), Data->TryGetField(TEXT("sessionId")));

        if (Runs->Num())
        {
            FString Key, Status;
            if (!Receipt(ObjectOf(Runs->Last()), Selected, Key, Status)) return false;
            if (ActiveStatus(Status))
            {
                if (Same(Previous.Run.Key, Key)) Run = Previous.Run;
                Run.Key = Key;
                Run.CanCancel = !Same(Status, TEXT("cancel_requested"));
            }
            else if (Same(Status, TEXT("failed")))
            {
                auto Notice = MakeShared<FJsonObject>();
                Notice->SetStringField(TEXT("kind"), TEXT("error"));
                Notice->SetStringField(TEXT("text"), TEXT("The turn failed. Check the Desktop model runtime."));
                View->SetObjectField(TEXT("notice"), Notice);
            }
        }
        View->SetBoolField(TEXT("canCreate"), Run.Key.IsEmpty() && Sessions.Num() < MaxSessions);
        View->SetBoolField(TEXT("canSend"), Run.Key.IsEmpty() && !Selected.IsEmpty());
        View->SetBoolField(TEXT("canCancel"), Run.CanCancel);
        return true;
    }

    bool ProjectEvents(const FObject& Page, const FString& Selected, const FObject& View)
    {
        const auto* Events = Array(Page, TEXT("events"));
        int64 Cursor = -1;
        if (!Events || !Same(String(Page, TEXT("sessionId")), Selected)
            || !Integer(Page, TEXT("after"), Cursor) || Cursor < Run.After) return false;
        for (const auto& Item : *Events)
        {
            const auto Event = ObjectOf(Item);
            int64 Seq = -1;
            if (!Integer(Event, TEXT("seq"), Seq) || Seq > Cursor) return false;
            if (Seq <= Run.After) continue;
            Run.After = Seq;
            const auto Data = Child(Event, TEXT("data"));
            if (!Same(String(Event, TEXT("type")), TEXT("prompt.delta"))
                || !Same(String(Data, TEXT("runKey")), Run.Key)) continue;
            const auto Delta = Field(Data, TEXT("delta"), EJson::String);
            if (!Delta.IsValid()) return false;
            Run.Text += Delta->AsString();
        }
        Run.After = Cursor;
        if (Run.Text.Len() > 32768)
        {
            Run.Text = Run.Text.Right(32768);
            if (Run.Text[0] >= 0xdc00 && Run.Text[0] <= 0xdfff) Run.Text = Run.Text.RightChop(1);
        }
        auto Pending = MakeShared<FJsonObject>();
        Pending->SetStringField(TEXT("key"), Run.Key);
        Pending->SetStringField(TEXT("text"), Run.Text);
        Pending->SetStringField(TEXT("input"), LastUser);
        if (!UserMessageId.IsEmpty()) Pending->SetStringField(TEXT("userMessageId"), UserMessageId);
        View->SetObjectField(TEXT("pending"), Pending);
        return true;
    }
};

struct FCall
{
    const FRegistration& Bound;
    const std::atomic<bool>& Cancelled;
};

struct FState
{
    FRegistration Owner;
    FLoopback Endpoint;
    std::string Grant;
    FDateTime Expires{0};
    uint64 NextBootstrap = 0;
    FString Selected;
    FSnapshot Snapshot;
    bool Ready = false;
    bool Retired = false;
    bool HandoffV1 = false;

    void ClearView()
    {
        HandoffV1 = false;
        Ready = false;
        Selected.Empty();
        Snapshot = FSnapshot();
    }

    void Forget()
    {
        if (!Grant.empty()) SecureZeroMemory(&Grant[0], Grant.size());
        Grant.clear();
        Expires = FDateTime(0);
        ClearView();
        NextBootstrap = 0;
    }

    FObject Post(const FCall& Call, const TCHAR* Operation, const FObject& Payload)
    {
        const bool Bootstrap = FCString::Strcmp(Operation, TEXT("bootstrap")) == 0;
        const bool Revoke = FCString::Strcmp(Operation, TEXT("revoke")) == 0;
        if (Call.Cancelled.load() || !Owner.Matches(Call.Bound) || !Endpoint.Current(Call.Bound)
            || Bootstrap != Grant.empty()) return {};
        if (!Bootstrap && !Revoke && FDateTime::UtcNow() >= Expires)
        {
            Forget();
            return {};
        }
        auto Instance = MakeShared<FJsonObject>();
        Instance->SetStringField(TEXT("dccType"), TEXT("unreal"));
        Instance->SetStringField(TEXT("instanceId"), InstanceId(Owner));
        Instance->SetNumberField(TEXT("pid"), Owner.HostPid);
        auto Envelope = MakeShared<FJsonObject>();
        Envelope->SetNumberField(TEXT("version"), 1);
        Envelope->SetStringField(TEXT("operation"), Operation);
        Envelope->SetObjectField(TEXT("instance"), Instance);
        Envelope->SetObjectField(TEXT("payload"), Payload);
        std::string Body;
        if (!Encode(Envelope, Body) || Body.size() > MaxRequest) return {};

        FLoopback::FReply Reply;
        if (!Endpoint.Post(Call.Bound, Call.Cancelled, std::move(Body), Grant,
            Revoke ? 1500 : Bootstrap ? 60000 : 10000, Bootstrap || Revoke ? 4096 : MaxResponse, Reply))
        {
            if (!Bootstrap && (Reply.Status == 401 || Reply.Status == 403)) Forget();
            return {};
        }
        const auto Response = Decode(Reply.Body);
        if (Bootstrap) SecureZeroMemory(&Reply.Body[0], Reply.Body.size());
        int64 Version = 0;
        const auto Ok = Field(Response, TEXT("ok"), EJson::Boolean);
        if (!Response.IsValid() || Response->Values.Num() != 3
            || !Integer(Response, TEXT("version"), Version) || Version != 1 || !Ok.IsValid()) return {};
        if (Reply.Status != 200 || !Ok->AsBool())
        {
            if (Reply.Status == 409 && !Ok->AsBool()
                && Same(String(Child(Response, TEXT("error")), TEXT("code")), TEXT("instance_unavailable")))
            {
                // A handoff can lose the other editor between read and send.
                // Dispatch has already dropped the selectors. Only a new read
                // can revalidate our own registration, never replay the write.
                const auto Context = Child(Payload, TEXT("context"));
                if (!Context.IsValid() || (!Context->HasField(TEXT("handoffTargetId"))
                    && !Context->HasField(TEXT("handoffId")))) Retired = true;
            }
            return {};
        }
        return Child(Response, TEXT("data"));
    }

    bool Connect(const FCall& Call)
    {
        if (Call.Cancelled.load() || GetTickCount64() < NextBootstrap || !Endpoint.Bind(Call.Bound))
            return false;
        NextBootstrap = GetTickCount64() + 2000;
        const auto Data = Post(Call, TEXT("bootstrap"), MakeShared<FJsonObject>());
        const FString Token = String(Data, TEXT("grant"));
        if (Token.Len() != 64 || !Expiry(String(Data, TEXT("expiresAt")), Expires)) return false;
        for (TCHAR C : Token)
            if (!((C >= '0' && C <= '9') || (C >= 'a' && C <= 'f'))) return false;
        Grant.reserve(64);
        for (TCHAR C : Token) Grant.push_back(static_cast<char>(C));
        int64 Version = 0;
        HandoffV1 = Integer(Data, TEXT("handoffVersion"), Version) && Version == 1;
        return true;
    }

    bool ReadOnce(const FCall& Call, std::string& Result)
    {
        auto Selection = MakeShared<FJsonObject>();
        if (!Selected.IsEmpty()) Selection->SetStringField(TEXT("sessionId"), Selected);
        if (HandoffV1) Selection->SetNumberField(TEXT("handoffVersion"), 1);
        const auto Data = Post(Call, TEXT("getSnapshot"), Selection);
        if (!Data.IsValid()) return false;
        FSnapshot Next;
        auto View = MakeShared<FJsonObject>();
        if (!Next.Project(Data, Selected, Snapshot, View)
            || !Next.Composer.Project(Data, View, HandoffV1 ? &Owner : nullptr)) return false;
        if (!Next.Run.Key.IsEmpty())
        {
            auto Page = MakeShared<FJsonObject>();
            Page->SetStringField(TEXT("sessionId"), Selected);
            Page->SetNumberField(TEXT("after"), static_cast<double>(Next.Run.After));
            const auto Events = Post(Call, TEXT("events"), Page);
            if (!Next.ProjectEvents(Events, Selected, View)) return false;
        }
        View->SetBoolField(TEXT("connected"), true);
        View->SetStringField(TEXT("instanceId"), InstanceId(Owner));
        if (!Encode(View, Result) || Result.size() > MaxResponse || Result.find(Grant) != std::string::npos)
            return false;
        Snapshot = MoveTemp(Next);
        Ready = true;
        return true;
    }

    bool Read(const FCall& Call, std::string& Result)
    {
        Ready = false;
        Snapshot.Composer = FComposer();
        if (!Grant.empty() && FDateTime::UtcNow() >= Expires) Forget();
        if (Grant.empty() && !Connect(Call)) return false;
        if (ReadOnce(Call, Result)) return true;
        // Only loss of authorization clears the grant mid-read. Retry a read
        // once with a fresh, empty scope. Dispatch never takes this path.
        return Grant.empty() && Endpoint.Current(Call.Bound) && Connect(Call) && ReadOnce(Call, Result);
    }

    bool Dispatch(const FCall& Call, const FObject& Intent)
    {
        if (!Ready || Grant.empty()) return false;
        const FString Type = String(Intent, TEXT("type"));
        const FString Id = String(Intent, TEXT("sessionId"));
        const int32 Count = Intent->Values.Num();
        auto Payload = MakeShared<FJsonObject>();
        const TCHAR* Operation = nullptr;
        bool Sharing = false;
        if (Same(Type, TEXT("cancel")))
        {
            if (Count != 3 || !Snapshot.Run.CanCancel || !Same(Id, Selected)
                || !Same(String(Intent, TEXT("runKey")), Snapshot.Run.Key)) return false;
            Operation = TEXT("cancel");
            Payload->SetStringField(TEXT("sessionId"), Selected);
            Payload->SetStringField(TEXT("runKey"), Snapshot.Run.Key);
        }
        else if (!Snapshot.Run.Key.IsEmpty()) return false;
        else if (Same(Type, TEXT("createSession")))
        {
            if (Count != 2 || Snapshot.Sessions.Num() >= MaxSessions
                || !Same(String(Intent, TEXT("agentId")), AgentId)) return false;
            Operation = TEXT("create");
            Payload->SetStringField(TEXT("agentId"), AgentId);
        }
        else if (Same(Type, TEXT("openSession")))
        {
            if (Count != 2 || !FindSession(Snapshot.Sessions, Id)) return false;
            Operation = TEXT("open");
            Payload->SetStringField(TEXT("sessionId"), Id);
        }
        else if (Same(Type, TEXT("send")))
        {
            const FString Text = String(Intent, TEXT("text"));
            if (Selected.IsEmpty() || !Same(Id, Selected) || !Fits(Text, 16384)
                || Text.TrimStartAndEnd().IsEmpty()) return false;
            if (Count == 4)
            {
                const auto Context = Child(Intent, TEXT("context"));
                if (!Snapshot.Composer.ValidContext(Context, Snapshot.Sessions, Selected, Text)) return false;
                Sharing = Context->HasField(TEXT("handoffTargetId"));
                Payload->SetObjectField(TEXT("context"), Context);
            }
            else if (Count != 3) return false;
            Operation = TEXT("send");
            Payload->SetStringField(TEXT("sessionId"), Selected);
            Payload->SetStringField(TEXT("text"), Text);
            FGuid Request = FGuid::NewGuid();
            if (!Request.IsValid()) return false;
            // Windows GUID layout differs from the four FGuid words on the wire.
            Request.B = (Request.B & 0xffff0fffu) | 0x4000u;
            Request.C = (Request.C & 0x3fffffffu) | 0x80000000u;
            Payload->SetStringField(TEXT("requestId"), Request.ToString(EGuidFormats::DigitsWithHyphens).ToLower());
        }
        else return false;

        Ready = false; // even a lost reply must be reconciled by a new read
        Snapshot.Composer = FComposer();
        const auto Data = Post(Call, Operation, Payload);
        if (!Data.IsValid()) return false;
        // A read-only delivery creates no model run. The next snapshot owns
        // the display receipt, which never authorizes a reference by itself.
        if (Sharing)
            return Data->Values.Num() == 3 && Same(String(Data, TEXT("status")), TEXT("delivered"))
                && Uuid(String(Data, TEXT("handoffId"))) && Digest(String(Data, TEXT("sha256")));
        const FString Returned = String(Data, TEXT("sessionId"));
        if (Same(Type, TEXT("createSession")) || Same(Type, TEXT("openSession")))
        {
            if (!Identifier(Returned) || (Same(Type, TEXT("openSession")) && !Same(Returned, Id))) return false;
            Selected = Returned;
            Snapshot.Run = FRun();
            return true;
        }
        FString Key, Status;
        return Receipt(Data, Selected, Key, Status)
            && (!Same(Type, TEXT("cancel")) || Same(Key, Snapshot.Run.Key));
    }

    bool Handle(const FCall& Call, const std::string& Method, const std::string& ParamsJson, std::string& Result)
    {
        if (Retired || Call.Cancelled.load() || !Call.Bound.IsLocal(GetCurrentProcessId())
            || (Owner.Generation && !Owner.Matches(Call.Bound)))
        {
            Retired = true;
            ClearView();
            return false;
        }
        const bool Reading = Method == "assistant.read";
        if ((!Reading && Method != "assistant.dispatch") || ParamsJson.size() > MaxRequest) return false;
        const auto Params = Decode(ParamsJson);
        if (!Params.IsValid() || (Reading && Params->Values.Num())) return false;
        if (!Owner.Generation)
        {
            if (!Reading) return false;
            Owner = Call.Bound;
        }
        if (!Grant.empty() && !Endpoint.Current(Call.Bound))
        {
            Forget();
            return false;
        }
        const bool Success = Reading ? Read(Call, Result) : Dispatch(Call, Params);
        if (Call.Cancelled.load() || !Owner.Matches(Call.Bound)) Retired = true;
        if (Retired) ClearView(); // keep only the original authority for Close
        if (!Grant.empty() && !Endpoint.Current(Call.Bound)) Forget();
        if (Retired || !Success || Grant.empty()) return false;
        if (!Reading) Result = "null";
        return true;
    }

    void Close()
    {
        // Do not follow a changed descriptor or bootstrap during teardown.
        const std::atomic<bool> Cleanup{false};
        if (!Grant.empty() && Endpoint.Current(Owner))
            Post({Owner, Cleanup}, TEXT("revoke"), MakeShared<FJsonObject>());
        Forget();
    }
};
}

FPanelSession::FPanelSession() : State(new Panel::FState()) {}
FPanelSession::~FPanelSession() { Close(); }

bool FPanelSession::Handle(const FRegistration& Bound, const std::string& Method, const std::string& ParamsJson,
    const std::atomic<bool>& Cancelled, std::string& ResultJson)
{
    std::string Result;
    const bool Success = State && State->Handle({Bound, Cancelled}, Method, ParamsJson, Result);
    ResultJson = Success ? std::move(Result) : std::string();
    return Success;
}

void FPanelSession::Close()
{
    if (State) State->Close();
    State.reset();
}
}
