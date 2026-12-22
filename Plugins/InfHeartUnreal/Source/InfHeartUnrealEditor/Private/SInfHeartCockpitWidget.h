#pragma once

#include "CoreMinimal.h"
#include "Widgets/SCompoundWidget.h"
#include "UObject/StrongObjectPtr.h"
#include "InfHeartCockpitBridge.h"

class SWebBrowser;
class FInfHeartACPHost;

/**
 * Docked Nomad Tab Slate widget hosting the InfHeartOS Studio WebUI via SWebBrowser.
 * - Isolates keyboard focus so typing in chat never fires Level Viewport hotkeys.
 * - Supports Content Browser asset and World Outliner actor Drag-and-Drop directly into the prompt.
 * - Streams live Gemini CLI ACP events from C++ to JS via window.infHeartOnEvent(...).
 */
class SInfHeartCockpitWidget : public SCompoundWidget
{
public:
	SLATE_BEGIN_ARGS(SInfHeartCockpitWidget) {}
	SLATE_END_ARGS()

	void Construct(const FArguments& InArgs);
	virtual ~SInfHeartCockpitWidget();

	virtual FReply OnKeyDown(const FGeometry& MyGeometry, const FKeyEvent& InKeyEvent) override;
	virtual FReply OnKeyUp(const FGeometry& MyGeometry, const FKeyEvent& InKeyEvent) override;
	virtual FReply OnDragOver(const FGeometry& MyGeometry, const FDragDropEvent& DragDropEvent) override;
	virtual FReply OnDrop(const FGeometry& MyGeometry, const FDragDropEvent& DragDropEvent) override;

	void PushEventToWebUI(const FString& EventJson);
	void NotifyDroppedItems(const TArray<FString>& Items);
	void InjectContextAction(const TArray<FString>& Items, const FString& OptionalPrompt = TEXT(""), bool bTriggerFourAngle = false);

private:
	FString LoadBundledWebUIHtml() const;

	TSharedPtr<SWebBrowser> WebBrowser;
	TSharedPtr<FInfHeartACPHost> AcpHost;
	TStrongObjectPtr<UInfHeartCockpitBridge> Bridge;
};
