#include "AssistantMenu.h"
#include "Framework/MultiBox/MultiBoxBuilder.h"
#include "Framework/MultiBox/MultiBoxExtender.h"
#include "LevelEditor.h"

namespace Assistant418
{
void FMenu::Register(FSimpleDelegate Open, FSimpleDelegate Close)
{
    check(IsInGameThread());
    if (Extension.IsValid()) return;
    auto& Editor = FModuleManager::LoadModuleChecked<FLevelEditorModule>(TEXT("LevelEditor"));
    Extension = MakeShared<FExtender>();
    Extension->AddMenuBarExtension(TEXT("Help"), EExtensionHook::Before, nullptr,
        FMenuBarExtensionDelegate::CreateLambda([Open, Close](FMenuBarBuilder& Bar)
    {
        Bar.AddPullDownMenu(
            NSLOCTEXT("AuroraViewAssistant418", "Menu", "DCC Buddy"),
            NSLOCTEXT("AuroraViewAssistant418", "MenuHint", "Tools for this editor instance"),
            FNewMenuDelegate::CreateLambda([Open, Close](FMenuBuilder& Menu)
        {
            Menu.AddMenuEntry(NSLOCTEXT("AuroraViewAssistant418", "Open", "Open Assistant"),
                NSLOCTEXT("AuroraViewAssistant418", "OpenHint", "Open the Assistant for this editor"),
                FSlateIcon(), FUIAction(Open));
            Menu.AddMenuEntry(NSLOCTEXT("AuroraViewAssistant418", "Close", "Close Assistant"),
                NSLOCTEXT("AuroraViewAssistant418", "CloseHint", "End the current Assistant session"),
                FSlateIcon(), FUIAction(Close));
        }), TEXT("DccBuddy"));
    }));
    Editor.GetMenuExtensibilityManager()->AddExtender(Extension);
}

void FMenu::Unregister()
{
    check(IsInGameThread());
    if (!Extension.IsValid()) return;
    if (auto* Editor = FModuleManager::GetModulePtr<FLevelEditorModule>(TEXT("LevelEditor")))
    {
        const auto Manager = Editor->GetMenuExtensibilityManager();
        if (Manager.IsValid()) Manager->RemoveExtender(Extension);
    }
    Extension.Reset();
}
}
