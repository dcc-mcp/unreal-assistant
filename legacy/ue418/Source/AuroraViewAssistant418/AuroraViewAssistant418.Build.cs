using UnrealBuildTool;
using System.IO;

public class AuroraViewAssistant418 : ModuleRules
{
    public AuroraViewAssistant418(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PublicDependencyModuleNames.Add("Core");
        PrivateDependencyModuleNames.Add("Projects");
        PrivateDependencyModuleNames.Add("Json");
        PrivateDependencyModuleNames.AddRange(new[] {
            "CoreUObject", "Engine", "InputCore", "SlateCore", "Slate", "UnrealEd", "LevelEditor"
        });
        PrivateIncludePaths.Add(Path.Combine(ModuleDirectory, "Private"));
        PublicAdditionalLibraries.Add("bcrypt.lib");
        PublicAdditionalLibraries.Add("winhttp.lib");
        if (!File.Exists(Path.Combine(ModuleDirectory, "Private", "AssistantFiles.inl")))
        {
            throw new BuildException("Stage the reviewed UE 4.18 Assistant plugin before building.");
        }
    }
}
