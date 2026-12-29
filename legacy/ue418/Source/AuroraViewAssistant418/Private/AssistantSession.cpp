#include "AssistantSession.h"
#include <utility>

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

bool LowUuid(const FString& Text)
{
    if (!Uuid(Text)) return false;
    for (TCHAR C : Text)
        if (!((C >= '0' && C <= '9') || (C >= 'a' && C <= 'f') || C == '-')) return false;
    return true;
}

bool InspectionValue(const FString& Text, bool Node)
{
    if (Text.IsEmpty() || Text.Len() > 512) return false;
    FString Path = Node && Text[0] == '|' ? Text.RightChop(1) : Text;
    if (Path.IsEmpty()) return false;
    TArray<FString> Parts;
    if (Node) Path.ParseIntoArray(Parts, TEXT("|"), false), Path = TEXT("");
    const TArray<FString> Fields = Node ? Parts : TArray<FString>{Path};
    for (const FString& Part : Fields)
    {
        if (Part.IsEmpty() || !FChar::IsAlpha(Part[0])) return false;
        for (TCHAR C : Part)
            if (!FChar::IsAlnum(C) && C != '_') return false;
    }
    return true;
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

bool ImageSize(const FString& Data, int64 Limit, int64& Remaining)
{
    const int32 Length = Data.Len();
    if (!Length || Length % 4 || Length > ((Limit + 2) / 3) * 4) return false;
    const int32 Padding = Data.EndsWith(TEXT("==")) ? 2 : Data.EndsWith(TEXT("=")) ? 1 : 0;
    const int64 Bytes = Length / 4 * 3 - Padding;
    if (Bytes > Limit || Bytes > Remaining) return false;
    for (int32 I = 0; I < Length - Padding; ++I)
    {
        const TCHAR C = Data[I];
        if (!((C >= 'A' && C <= 'Z') || (C >= 'a' && C <= 'z') || (C >= '0' && C <= '9')
            || C == '+' || C == '/')) return false;
    }
    Remaining -= Bytes;
    return true;
}

// Preserve the legacy defaults when a field is absent. A broker can lower
// these limits (including to zero), never enlarge the 2 MiB native envelope.
int64 AttachmentLimit(const FObject& Source, const TCHAR* Name, int64 Maximum)
{
    if (!Source->HasField(Name)) return Maximum;
    int64 Value = 0;
    if (!Integer(Source, Name, Value) || Value <= 0) return 0;
    return Value < Maximum ? Value : Maximum;
}

struct FComposer
{
    int64 TextBytes = 0;
    int64 ImageBytes = 0;
    int64 FileCount = 0;
    int64 ImageCount = 0;
    int64 TotalBytes = 0;
    bool Available = false;
    bool HasSkill = false;
    FString InspectionKind;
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
            InspectionKind = String(Skill, TEXT("inspection"));
            if (!InspectionKind.IsEmpty())
            {
                if (!Same(InspectionKind, TEXT("structure")) && !Same(InspectionKind, TEXT("modelViews")))
                    return false;
                Public->SetStringField(TEXT("inspection"), InspectionKind);
            }
            PublicSkills.Add(MakeShared<FJsonValueObject>(Public));
            HasSkill = true;
        }
        auto Composer = MakeShared<FJsonObject>();
        Composer->SetNumberField(TEXT("attachmentBytes"), static_cast<double>(TextBytes));
        Composer->SetNumberField(TEXT("imageBytes"), static_cast<double>(ImageBytes));
        FileCount = AttachmentLimit(Source, TEXT("maxAttachments"), 8);
        ImageCount = AttachmentLimit(Source, TEXT("maxImages"), FileCount ? 1 : 0);
        TotalBytes = AttachmentLimit(Source, TEXT("totalAttachmentBytes"), MaxImage + 8 * MaxText);
        if (Source->HasField(TEXT("maxAttachments")))
            Composer->SetNumberField(TEXT("maxAttachments"), static_cast<double>(FileCount));
        if (Source->HasField(TEXT("maxImages")))
            Composer->SetNumberField(TEXT("maxImages"), static_cast<double>(ImageCount));
        if (Source->HasField(TEXT("totalAttachmentBytes")))
            Composer->SetNumberField(TEXT("totalAttachmentBytes"), static_cast<double>(TotalBytes));
        Composer->SetArrayField(TEXT("skills"), PublicSkills);
        if (HandoffOwner && !Handoffs.Project(Source, Composer, *HandoffOwner,
            String(Snapshot, TEXT("sessionId")))) return false;
        View->SetObjectField(TEXT("composer"), Composer);
        Available = true;
        return true;
    }

    bool ValidContext(const FObject& Context, const FList& Sessions,
        const FString& Selected, const FString& Text, bool Coding, const FString& WorkspaceSelection) const
    {
        if (!Available || !Context.IsValid()) return false;
        const bool Share = Context->HasField(TEXT("handoffTargetId"));
        const bool Reference = Context->HasField(TEXT("handoffId"));
        const bool Workspace = Context->HasField(TEXT("workspaceId"));
        const bool Inspection = Context->HasField(TEXT("inspection"));
        int32 Fields = Share || Reference ? 4 : 3;
        if (Workspace) ++Fields;
        if (Inspection) ++Fields;
        if ((Share && Reference) || Context->Values.Num() != Fields) return false;
        if (Workspace != Coding) return false;
        if (Workspace && (Share || Reference || !LowUuid(String(Context, TEXT("workspaceId")))
            || !Same(String(Context, TEXT("workspaceId")), WorkspaceSelection))) return false;
        if (Inspection && (Share || Reference || InspectionKind.IsEmpty())) return false;
        if (Inspection)
        {
            const auto Row = Child(Context, TEXT("inspection"));
            if (!Row.IsValid() || Row->Values.Num() > 2) return false;
            for (const auto& Pair : Row->Values)
            {
                const bool Node = Same(Pair.Key, TEXT("nodeName"));
                if ((!Node && !Same(Pair.Key, TEXT("attribute")))
                    || Pair.Value->Type != EJson::String
                    || !InspectionValue(Pair.Value->AsString(), Node)) return false;
            }
            if (!InspectionKind.IsEmpty() && !Same(InspectionKind, TEXT("structure"))
                && Row->HasField(TEXT("attribute"))) return false;
        }
        const auto* Refs = Array(Context, TEXT("referenceSessionIds"));
        const auto* Skills = Array(Context, TEXT("skillIds"));
        const auto* Files = Array(Context, TEXT("attachments"));
        if (!Refs || Refs->Num() > 8 || !Skills || Skills->Num() > 1 || !Files || Files->Num() > FileCount)
            return false;
        if (Inspection && Skills->Num() != 1) return false;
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

        int64 Remaining = TotalBytes;
        int64 Images = ImageCount;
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
                const int32 Bytes = Utf8Bytes(Data);
                if (!Same(Mime, TEXT("text/plain")) || Bytes <= 0 || Bytes > TextBytes || Bytes > Remaining)
                    return false;
                Remaining -= Bytes;
            }
            else
            {
                if (Reference || (Inspection && Same(InspectionKind, TEXT("modelViews"))) || !Images
                    || !Same(Encoding, TEXT("base64")) || !ImageSize(Data, ImageBytes, Remaining)
                    || !(Same(Mime, TEXT("image/png")) || Same(Mime, TEXT("image/jpeg"))
                        || Same(Mime, TEXT("image/webp")))) return false;
                --Images;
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
    int64 Attempt = -1;
    bool CanCancel = false;
};

struct FWorkspace
{
    bool Supported = false;
    FString Id;
    FString Label;

    bool Project(const FObject& Source, const FObject& View)
    {
        if (Source.IsValid())
        {
            const auto Flag = Field(Source, TEXT("supported"), EJson::Boolean);
            const bool HasChoice = Source->HasField(TEXT("selected"));
            if (!Flag.IsValid() || !Flag->AsBool() || Source->Values.Num() != (HasChoice ? 2 : 1)) return false;
            Supported = true;
            if (HasChoice)
            {
                const auto Selected = Child(Source, TEXT("selected"));
                if (!Selected.IsValid() || Selected->Values.Num() != 2) return false;
                Id = String(Selected, TEXT("id"));
                Label = String(Selected, TEXT("label"));
                if (!LowUuid(Id) || Label.IsEmpty() || Label.Len() > 96 || Label.StartsWith(TEXT("."))
                    || !Same(Label, Label.TrimStartAndEnd()) || Label.Contains(TEXT(":"))) return false;
                for (TCHAR C : Label)
                    if (C == '/' || C == '\\' || C < 32 || C == 127) return false;
            }
        }
        if (!Supported) return true;
        auto Result = MakeShared<FJsonObject>();
        Result->SetBoolField(TEXT("supported"), true);
        if (!Id.IsEmpty())
        {
            auto Selected = MakeShared<FJsonObject>();
            Selected->SetStringField(TEXT("id"), Id);
            Selected->SetStringField(TEXT("label"), Label);
            Result->SetObjectField(TEXT("selected"), Selected);
        }
        View->SetObjectField(TEXT("workspace"), Result);
        return true;
    }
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

struct FDictation
{
    bool Chinese = false;
    bool English = false;

    bool Accepts(const FString& Language) const
    {
        return (Chinese && Same(Language, TEXT("zh-CN"))) || (English && Same(Language, TEXT("en-US")));
    }

    bool Project(const FObject& Source, const FObject& View)
    {
        if (!Source.IsValid()) return true;
        const auto Flag = Field(Source, TEXT("supported"), EJson::Boolean);
        const auto* Languages = Array(Source, TEXT("languages"));
        if (!Flag.IsValid() || !Flag->AsBool() || !Languages || Languages->Num() < 1
            || Languages->Num() > 2 || Source->Values.Num() != 2) return false;
        for (const auto& Language : *Languages)
        {
            if (Language->Type != EJson::String) return false;
            if (Same(Language->AsString(), TEXT("zh-CN")) && !Chinese) Chinese = true;
            else if (Same(Language->AsString(), TEXT("en-US")) && !English) English = true;
            else return false;
        }
        View->SetObjectField(TEXT("dictation"), Source);
        return true;
    }
};

struct FSnapshot
{
    FDictation Voice;
    FList Sessions;
    FComposer Composer;
    FRun Run;
    FWorkspace Workspace;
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

    // The editor consumes a small, optional presentation contract. No raw
    // Desktop preference object or sensitive fields may cross into the page.
    static void ProjectPreferences(const FObject& Source, const FObject& View)
    {
        int64 Version = 0;
        if (!Source.IsValid() || !Integer(Source, TEXT("version"), Version) || Version != 1) return;
        const FString Theme = String(Source, TEXT("theme"));
        const FString Font = String(Source, TEXT("chatFont"));
        const FString Display = String(Source, TEXT("reasoningDisplayMode"));
        if (!Same(Theme, TEXT("dark")) && !Same(Theme, TEXT("light"))) return;
        if (!Same(Font, TEXT("codex-sans")) && !Same(Font, TEXT("antigravity-sans"))
            && !Same(Font, TEXT("crisp-medium"))) return;
        if (!Same(Display, TEXT("hidden")) && !Same(Display, TEXT("minimal"))
            && !Same(Display, TEXT("steps_only")) && !Same(Display, TEXT("expanded"))) return;
        auto Result = MakeShared<FJsonObject>();
        Result->SetNumberField(TEXT("version"), 1);
        Result->SetStringField(TEXT("theme"), Theme);
        Result->SetStringField(TEXT("chatFont"), Font);
        Result->SetStringField(TEXT("reasoningDisplayMode"), Display);
        if (Source->HasField(TEXT("dictationLocale")))
        {
            const FString Language = String(Source, TEXT("dictationLocale"));
            if (!Same(Language, TEXT("zh-CN")) && !Same(Language, TEXT("en-US"))) return;
            Result->SetStringField(TEXT("dictationLocale"), Language);
        }
        View->SetObjectField(TEXT("preferences"), Result);
    }

    bool Project(const FObject& Data, const FString& Selected, const FSnapshot& Previous, const FObject& View)
    {
        const auto Agent = Child(Data, TEXT("agent"));
        ProjectPreferences(Child(Data, TEXT("preferences")), View);
        if (!Selected.IsEmpty() && !Voice.Project(Child(Data, TEXT("dictation")), View)) return false;
        FWorkspace NextWorkspace;
        if (!NextWorkspace.Project(Child(Data, TEXT("workspace")), View)) return false;
        Workspace = NextWorkspace;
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
            Run = FRun();
            if (ActiveStatus(Status))
            {
                if (Same(Previous.Run.Key, Key)) Run = Previous.Run;
                Run.Key = Key;
                Run.CanCancel = !Same(Status, TEXT("cancel_requested"));
                const auto Last = ObjectOf(Runs->Last());
                if (Last->HasField(TEXT("attempt")))
                {
                    if (!Integer(Last, TEXT("attempt"), Run.Attempt)
                        || Run.Attempt < 0 || Run.Attempt > 9007199254740991LL) return false;
                }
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
        if (Run.Attempt >= 0) Pending->SetNumberField(TEXT("attempt"), static_cast<double>(Run.Attempt));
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
    // The JS read expires after 65 s. Bootstrap, snapshot, events and a
    // possible read-only reauthentication share a single worker deadline.
    const uint64 Deadline = FLoopback::NowMs() + 62000;

    uint32 Timeout(uint32 Maximum) const
    {
        const uint64 Now = FLoopback::NowMs();
        if (Now >= Deadline) return 0;
        const uint64 Remaining = Deadline - Now;
        return Remaining < Maximum ? static_cast<uint32>(Remaining) : Maximum;
    }
};

struct FState
{
    FPanelSession::FOnOffline FirstRead;
    FRegistration Owner;
    FLoopback Endpoint;
    std::string Grant;
    FDateTime Expires{0};
    uint64 NextBootstrap = 0;
    FString Selected;
    FString Recording;
    FSnapshot Snapshot;
    bool Ready = false;
    bool Retired = false;
    bool HandoffV1 = false;

    void ClearView()
    {
        HandoffV1 = false;
        Ready = false;
        Selected.Empty();
        Recording.Empty();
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

    FObject Post(const FCall& Call, const TCHAR* Operation, const FObject& Payload, bool* CannotConnect = nullptr)
    {
        const bool Bootstrap = FCString::Strcmp(Operation, TEXT("bootstrap")) == 0;
        const bool Revoke = FCString::Strcmp(Operation, TEXT("revoke")) == 0;
        const bool Picker = FCString::Strcmp(Operation, TEXT("chooseWorkspace")) == 0
            || FCString::Strcmp(Operation, TEXT("clearWorkspace")) == 0;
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
        const uint32 TimeoutMs = Call.Timeout(Revoke ? 1500 : Bootstrap || Picker ? 60000 : 10000);
        if (!TimeoutMs) return {};
        if (!Endpoint.Post(Call.Bound, Call.Cancelled, std::move(Body), Grant,
            TimeoutMs, Bootstrap || Revoke ? 4096 : MaxResponse, Reply))
        {
            if (Bootstrap && CannotConnect) *CannotConnect = Reply.CannotConnect;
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
        const uint64 Now = FLoopback::NowMs();
        if (Call.Cancelled.load() || Now >= Call.Deadline) return false;
        // A retired listener must not throttle its successor, even if the
        // same port is reused. Keep the cooldown for the same publication.
        if (Now < NextBootstrap && Endpoint.Current(Call.Bound)) return false;
        // Consume the opportunity on any first contact, including success
        // or a denial. Reauthentication and descriptor rotation never rearm it.
        auto Notify = std::exchange(FirstRead, nullptr);
        bool Missing = false;
        if (!Endpoint.Bind(Call.Bound, &Missing))
        {
            if (Missing && Notify && !Call.Cancelled.load()) Notify(Call.Bound);
            return false;
        }
        NextBootstrap = FLoopback::NowMs() + 2000;
        bool CannotConnect = false;
        const auto Data = Post(Call, TEXT("bootstrap"), MakeShared<FJsonObject>(), &CannotConnect);
        if (CannotConnect && Notify && !Call.Cancelled.load()) Notify(Call.Bound);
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

    bool Progress(const FCall& Call, const FObject& Intent, std::string& Result)
    {
        if (!Ready || Grant.empty() || Selected.IsEmpty() || Snapshot.Run.Key.IsEmpty()) return false;
        const FString Session = String(Intent, TEXT("sessionId"));
        const FString Key = String(Intent, TEXT("runKey"));
        const bool HasAttempt = Intent->HasField(TEXT("attempt"));
        if (Intent->Values.Num() != (HasAttempt ? 3 : 2)
            || !Same(Session, Selected) || !Same(Key, Snapshot.Run.Key)) return false;
        int64 Attempt = -1;
        if (HasAttempt && (!Integer(Intent, TEXT("attempt"), Attempt)
            || Attempt < 0 || Attempt != Snapshot.Run.Attempt)) return false;
        if (!Grant.empty() && FDateTime::UtcNow() >= Expires) Forget();
        if (Grant.empty() || Call.Cancelled.load() || !Endpoint.Current(Call.Bound)) return false;

        auto Page = MakeShared<FJsonObject>();
        Page->SetStringField(TEXT("sessionId"), Selected);
        Page->SetNumberField(TEXT("after"), static_cast<double>(Snapshot.Run.After));
        const auto Events = Post(Call, TEXT("events"), Page);
        if (!Events.IsValid() || !Same(String(Events, TEXT("sessionId")), Selected)) return false;
        const auto* Rows = Array(Events, TEXT("events"));
        int64 Cursor = -1;
        if (!Rows || !Integer(Events, TEXT("after"), Cursor) || Cursor < Snapshot.Run.After) return false;

        FString Text = Snapshot.Run.Text;
        bool Changed = false;
        bool Refresh = false;
        bool Reordered = false;
        for (const auto& Item : *Rows)
        {
            const auto Event = ObjectOf(Item);
            int64 Seq = -1;
            if (!Integer(Event, TEXT("seq"), Seq) || Seq < Snapshot.Run.After || Seq > Cursor)
            {
                Reordered = true;
                break;
            }
            const auto Data = Child(Event, TEXT("data"));
            const FString Type = String(Event, TEXT("type"));
            const FString EventKey = String(Data, TEXT("runKey"));
            if (Type.IsEmpty() || (Same(Type, TEXT("prompt.delta")) && EventKey.IsEmpty()))
            {
                Reordered = true;
                break;
            }
            if (!Same(EventKey, Key)) continue;
            if (Same(Type, TEXT("prompt.delta")))
            {
                const auto Delta = Field(Data, TEXT("delta"), EJson::String);
                if (!Delta.IsValid())
                {
                    Reordered = true;
                    break;
                }
                Text += Delta->AsString();
                Changed = true;
            }
            else if (Same(Type, TEXT("prompt.completed")) || Same(Type, TEXT("prompt.cancelled"))
                || Same(Type, TEXT("prompt.failed")))
            {
                // A terminal event is a request for one authoritative full read.
                Refresh = true;
            }
            else if (Same(Type, TEXT("prompt.queued")) || Same(Type, TEXT("prompt.started")))
                Refresh = true;
        }
        if (Reordered)
        {
            // Let one authoritative snapshot repair an out-of-order page.
            // Keep the last good cursor so its next event page cannot skip a delta.
            Refresh = true;
            Changed = false;
            Text = Snapshot.Run.Text;
        }
        else
        {
            Snapshot.Run.After = Cursor;
        }
        if (Text.Len() > 32768)
        {
            Text = Text.Right(32768);
            if (Text[0] >= 0xdc00 && Text[0] <= 0xdfff) Text = Text.RightChop(1);
        }
        if (!Reordered) Snapshot.Run.Text = Text;

        auto View = MakeShared<FJsonObject>();
        View->SetStringField(TEXT("instanceId"), InstanceId(Owner));
        View->SetStringField(TEXT("sessionId"), Selected);
        View->SetStringField(TEXT("runKey"), Key);
        if (HasAttempt) View->SetNumberField(TEXT("attempt"), static_cast<double>(Attempt));
        if (Changed) View->SetStringField(TEXT("text"), Text);
        if (Refresh) View->SetBoolField(TEXT("refresh"), true);
        // An empty page must fall back to the full snapshot. Success with an
        // empty result encodes the explicit null progress response.
        if (!Encode(View, Result) || Result.size() > MaxResponse || Result.find(Grant) != std::string::npos)
            return false;
        return true;
    }

    bool Dictate(const FCall& Call, const FObject& Params, std::string& Result)
    {
        const FString Id = String(Params, TEXT("recordingId"));
        const FString Action = String(Params, TEXT("action"));
        const bool Starting = Same(Action, TEXT("start"));
        const bool Cancelling = Same(Action, TEXT("cancel"));
        if (!Ready || Grant.empty() || Selected.IsEmpty() || !Same(String(Params, TEXT("sessionId")), Selected)
            || !Same(String(Params, TEXT("type")), TEXT("dictation")) || !LowUuid(Id)
            || Id[14] != '4' || !FCString::Strchr(TEXT("89ab"), Id[19])
            || Params->Values.Num() != (Starting ? 5 : 4)) return false;
        if (Starting)
        {
            if (!Recording.IsEmpty() || !Snapshot.Run.Key.IsEmpty()
                || !Snapshot.Voice.Accepts(String(Params, TEXT("language")))) return false;
        }
        else if (!Same(Recording, Id) || (!Cancelling && !Same(Action, TEXT("read"))
            && !Same(Action, TEXT("finish")))) return false;

        auto Payload = MakeShared<FJsonObject>();
        Payload->SetStringField(TEXT("sessionId"), Selected);
        Payload->SetStringField(TEXT("recordingId"), Id);
        Payload->SetStringField(TEXT("action"), Action);
        if (Starting) Payload->SetStringField(TEXT("language"), String(Params, TEXT("language")));
        const auto Data = Post(Call, TEXT("dictation"), Payload);
        if (!Data.IsValid()) { Recording.Empty(); return false; }
        const FString State = String(Data, TEXT("state"));
        const bool Error = Same(State, TEXT("error"));
        const bool Terminal = Error || Same(State, TEXT("cancelled")) || Same(State, TEXT("ended"));
        const auto Text = Field(Data, TEXT("text"), EJson::String);
        const auto Partial = Field(Data, TEXT("partial"), EJson::String);
        if (!Same(String(Data, TEXT("recordingId")), Id)
            || (!Terminal && !Same(State, TEXT("listening")) && !Same(State, TEXT("starting"))
                && !Same(State, TEXT("finishing")))
            || (Cancelling && !Terminal)
            || !Text.IsValid() || !Partial.IsValid() || Text->AsString().Len() > 8192
            || Partial->AsString().Len() > 8192
            || Data->Values.Num() != (Error ? 5 : 4)) return false;
        if (Error)
        {
            const FString Code = String(Data, TEXT("error"));
            if (Code.IsEmpty() || Code.Len() > 64) return false;
            for (TCHAR C : Code)
                if ((C < 'a' || C > 'z') && C != '_') return false;
        }
        if (Terminal) Recording.Empty();
        else Recording = Id;
        return Encode(Data, Result) && Result.size() <= MaxResponse && Result.find(Grant) == std::string::npos;
    }

    bool Dispatch(const FCall& Call, const FObject& Intent)
    {
        if (!Ready || Grant.empty() || !Recording.IsEmpty()) return false;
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
        else if (Same(Type, TEXT("chooseWorkspace")) || Same(Type, TEXT("clearWorkspace")))
        {
            const bool Clear = Same(Type, TEXT("clearWorkspace"));
            if (Count != (Clear ? 3 : 2) || Selected.IsEmpty() || !Same(Id, Selected)
                || !Snapshot.Workspace.Supported) return false;
            if (Clear && (Snapshot.Workspace.Id.IsEmpty()
                || !Same(String(Intent, TEXT("workspaceId")), Snapshot.Workspace.Id))) return false;
            Operation = Clear ? TEXT("clearWorkspace") : TEXT("chooseWorkspace");
            Payload->SetStringField(TEXT("sessionId"), Selected);
            if (Clear) Payload->SetStringField(TEXT("workspaceId"), Snapshot.Workspace.Id);
        }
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
            const bool Mode = Intent->HasField(TEXT("mode"));
            if (Selected.IsEmpty() || !Same(Id, Selected) || !Fits(Text, 16384)
                || Text.TrimStartAndEnd().IsEmpty()) return false;
            if (Mode && (!Same(String(Intent, TEXT("mode")), TEXT("coding"))
                || !Child(Intent, TEXT("context")).IsValid()
                || !Child(Intent, TEXT("context"))->HasField(TEXT("workspaceId")))) return false;
            if (Count == (Mode ? 5 : 4))
            {
                const auto Context = Child(Intent, TEXT("context"));
                if (!Context.IsValid()) return false;
                if (!Snapshot.Composer.ValidContext(Context, Snapshot.Sessions, Selected, Text, Mode,
                    Snapshot.Workspace.Id)) return false;
                Sharing = Context->HasField(TEXT("handoffTargetId"));
                Payload->SetObjectField(TEXT("context"), Context);
            }
            else if (Count != 3 || Mode || Intent->HasField(TEXT("context"))) return false;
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
        if (Same(Type, TEXT("chooseWorkspace")) || Same(Type, TEXT("clearWorkspace")))
        {
            if (!Data.IsValid() || Data->Values.Num() != 0) return false;
            Ready = false;
            return true;
        }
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
        const bool Progressing = Method == "assistant.progress";
        const bool Workspace = Method == "assistant.workspace";
        const bool Voice = Method == "assistant.dictation";
        if ((!Reading && !Progressing && !Workspace && !Voice && Method != "assistant.dispatch")
            || ParamsJson.size() > MaxRequest) return false;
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
            // Discover a replacement only on a full read. No selection,
            // grant or mutation crosses the publication boundary.
            if (!Reading) return false;
        }
        const FString Type = String(Params, TEXT("type"));
        const bool Picker = Same(Type, TEXT("chooseWorkspace")) || Same(Type, TEXT("clearWorkspace"));
        if (Picker != Workspace) return false;
        const bool Success = Voice ? Dictate(Call, Params, Result) : Reading ? Read(Call, Result)
            : Progressing ? Progress(Call, Params, Result) : Dispatch(Call, Params);
        if (Call.Cancelled.load() || !Owner.Matches(Call.Bound)) Retired = true;
        if (Retired) ClearView(); // keep only the original authority for Close
        if (!Grant.empty() && !Endpoint.Current(Call.Bound)) Forget();
        if (Retired || !Success || Grant.empty()) return false;
        if (!Reading && !Progressing && !Voice) Result = "null";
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

FPanelSession::FPanelSession(FOnOffline OnOffline) : State(new Panel::FState())
{
    State->FirstRead = std::move(OnOffline);
}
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
