#include "SInfHeartCockpitWidget.h"
#include "InfHeartACPHost.h"
#include "InfHeartCockpitBridge.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "SWebBrowser.h"
#include "WebBrowserModule.h"
#include "IWebBrowserSingleton.h"
#include "Modules/ModuleManager.h"
#include "Interfaces/IPluginManager.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/Base64.h"
#include "DragAndDrop/AssetDragDropOp.h"
#include "DragAndDrop/ActorDragDropOp.h"
#include "GameFramework/Actor.h"
#include "Async/Async.h"

void SInfHeartCockpitWidget::Construct(const FArguments& InArgs)
{
	AcpHost = MakeShared<FInfHeartACPHost>();
	Bridge.Reset(NewObject<UInfHeartCockpitBridge>(GetTransientPackage()));
	Bridge->Initialize(AcpHost.ToSharedRef());

	TWeakPtr<SInfHeartCockpitWidget> WeakSelf = SharedThis(this);
	AcpHost->SetUiEventCallback(FInfHeartACPHost::FOnUiEventJson::CreateLambda([WeakSelf](const FString& EventJson)
	{
		if (IsInGameThread())
		{
			if (TSharedPtr<SInfHeartCockpitWidget> Self = WeakSelf.Pin())
			{
				Self->PushEventToWebUI(EventJson);
			}
		}
		else
		{
			AsyncTask(ENamedThreads::GameThread, [WeakSelf, EventJson]()
			{
				if (TSharedPtr<SInfHeartCockpitWidget> Self = WeakSelf.Pin())
				{
					Self->PushEventToWebUI(EventJson);
				}
			});
		}
	}));

	const FString HtmlDoc = LoadBundledWebUIHtml();

	// Ensure UE 5.9 WebBrowser + CEF3 module is loaded BEFORE SWebBrowser::Construct!
	// Without this, restoring the InfHeartOS tab from EditorLayout.ini at startup runs before
	// anything else loads WebBrowser, causing SWebBrowserView to skip creating the CEF window.
	if (IWebBrowserModule* WebMod = FModuleManager::LoadModulePtr<IWebBrowserModule>(TEXT("WebBrowser")))
	{
		WebMod->GetSingleton();
	}

	UE_LOG(LogInfHeartUnreal, Display, TEXT("Constructing InfHeartOS Studio Cockpit (WebBrowser available=%s, HtmlLen=%d)"),
		IWebBrowserModule::IsAvailable() ? TEXT("true") : TEXT("false"),
		HtmlDoc.Len());

	ChildSlot
	[
		SAssignNew(WebBrowser, SWebBrowser)
		.InitialURL(TEXT("about:blank"))
		.ShowControls(false)
		.ShowAddressBar(false)
		.ShowInitialThrobber(false)
		.BackgroundColor(FColor(21, 21, 21, 255))
		.SupportsTransparency(false)
		.BrowserFrameRate(60)
	];

	if (WebBrowser.IsValid())
	{
		WebBrowser->BindUObject(TEXT("infheartos"), Bridge.Get(), true);
		WebBrowser->LoadString(HtmlDoc, TEXT("http://infheart.local/cockpit"));
	}
}

SInfHeartCockpitWidget::~SInfHeartCockpitWidget()
{
	if (WebBrowser.IsValid() && Bridge.IsValid())
	{
		WebBrowser->UnbindUObject(TEXT("infheartos"), Bridge.Get(), true);
	}
	if (Bridge.IsValid())
	{
		Bridge->Shutdown();
		Bridge.Reset();
	}
	if (AcpHost.IsValid())
	{
		AcpHost->Disconnect();
		AcpHost.Reset();
	}
}

FReply SInfHeartCockpitWidget::OnKeyDown(const FGeometry& MyGeometry, const FKeyEvent& InKeyEvent)
{
	return FReply::Handled();
}

FReply SInfHeartCockpitWidget::OnKeyUp(const FGeometry& MyGeometry, const FKeyEvent& InKeyEvent)
{
	return FReply::Handled();
}

FReply SInfHeartCockpitWidget::OnDragOver(const FGeometry& MyGeometry, const FDragDropEvent& DragDropEvent)
{
	if (DragDropEvent.GetOperationAs<FAssetDragDropOp>().IsValid() ||
		DragDropEvent.GetOperationAs<FActorDragDropOp>().IsValid())
	{
		return FReply::Handled();
	}
	return SCompoundWidget::OnDragOver(MyGeometry, DragDropEvent);
}

FReply SInfHeartCockpitWidget::OnDrop(const FGeometry& MyGeometry, const FDragDropEvent& DragDropEvent)
{
	TArray<FString> Items;

	if (TSharedPtr<FAssetDragDropOp> AssetOp = DragDropEvent.GetOperationAs<FAssetDragDropOp>())
	{
		for (const FAssetData& Data : AssetOp->GetAssets())
		{
			Items.Add(Data.GetObjectPathString());
		}
	}
	else if (TSharedPtr<FActorDragDropOp> ActorOp = DragDropEvent.GetOperationAs<FActorDragDropOp>())
	{
		for (const TWeakObjectPtr<AActor>& WeakActor : ActorOp->Actors)
		{
			if (AActor* A = WeakActor.Get())
			{
				Items.Add(FString::Printf(TEXT("Actor:%s (%s)"), *A->GetActorLabel(), *A->GetClass()->GetName()));
			}
		}
	}

	if (Items.Num() > 0)
	{
		NotifyDroppedItems(Items);
		return FReply::Handled();
	}

	return SCompoundWidget::OnDrop(MyGeometry, DragDropEvent);
}

void SInfHeartCockpitWidget::PushEventToWebUI(const FString& EventJson)
{
	if (!WebBrowser.IsValid())
	{
		return;
	}
	// Base64-encode JSON to avoid any JS string escaping / Unicode / control-char issues across ExecuteJavascript
	FTCHARToUTF8 Utf8(*EventJson);
	const FString B64 = FBase64::Encode(reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length());
	const FString Js = FString::Printf(
		TEXT("if (window.__infheartReceiveB64) { window.__infheartReceiveB64('%s'); }"),
		*B64);
	WebBrowser->ExecuteJavascript(Js);
}

void SInfHeartCockpitWidget::NotifyDroppedItems(const TArray<FString>& Items)
{
	InjectContextAction(Items, FString(), false);
}

void SInfHeartCockpitWidget::InjectContextAction(const TArray<FString>& Items, const FString& OptionalPrompt, bool bTriggerFourAngle)
{
	TArray<TSharedPtr<FJsonValue>> Arr;
	for (const FString& S : Items)
	{
		Arr.Add(MakeShared<FJsonValueString>(S));
	}
	TSharedRef<FJsonObject> Payload = MakeShared<FJsonObject>();
	Payload->SetArrayField(TEXT("items"), Arr);
	if (!OptionalPrompt.IsEmpty())
	{
		Payload->SetStringField(TEXT("autoPrompt"), OptionalPrompt);
	}
	Payload->SetBoolField(TEXT("fourAngle"), bTriggerFourAngle);

	TSharedRef<FJsonObject> Envelope = MakeShared<FJsonObject>();
	Envelope->SetStringField(TEXT("type"), TEXT("assets_dropped"));
	Envelope->SetObjectField(TEXT("payload"), Payload);
	PushEventToWebUI(InfHeartHelpers::SerializeJsonObject(Envelope, false));
}

FString SInfHeartCockpitWidget::LoadBundledWebUIHtml() const
{
	FString WebUiDir;
	if (TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("InfHeartUnreal")))
	{
		WebUiDir = FPaths::Combine(Plugin->GetContentDir(), TEXT("WebUI"));
	}

	FString Html, Css, Js;
	const bool bHasHtml = !WebUiDir.IsEmpty() && FFileHelper::LoadFileToString(Html, *FPaths::Combine(WebUiDir, TEXT("index.html")));
	// feel.css and feel.js hold the look and touch response. They come second so they can build on the first two.
	const auto AppendWebUIFile = [&WebUiDir](FString& Target, const TCHAR* FileName)
	{
		FString Part;
		if (FFileHelper::LoadFileToString(Part, *FPaths::Combine(WebUiDir, FileName)))
		{
			Target += Part + TEXT("\n");
		}
		else
		{
			UE_LOG(LogInfHeartUnreal, Warning, TEXT("SLOPYDEV WebUI file could not be read: %s"), FileName);
		}
	};
	AppendWebUIFile(Css, TEXT("styles.css"));
	AppendWebUIFile(Css, TEXT("feel.css"));
	AppendWebUIFile(Js, TEXT("approvals.js")); // First: app.js uses it.
	AppendWebUIFile(Js, TEXT("app.js"));
	AppendWebUIFile(Js, TEXT("feel.js"));

	if (!bHasHtml)
	{
		return TEXT(
			"<!doctype html><html><body style='background:#151515;color:#eaeaea;font-family:sans-serif;padding:24px'>"
			"<h2>SLOPYDEV Studio for Unreal Engine 5.9</h2>"
			"<p>WebUI assets not found in Plugins/InfHeartUnreal/Content/WebUI/.</p>"
			"</body></html>");
	}

	const FString StyleBlock = FString::Printf(TEXT("<style>\n%s\n</style>"), *Css);
	const FString ScriptBlock = FString::Printf(TEXT("<script>\n%s\n</script>"), *Js);
	Html.ReplaceInline(TEXT("<!--__INFHEART_STYLES__-->"), *StyleBlock);
	Html.ReplaceInline(TEXT("<!--__INFHEART_SCRIPT__-->"), *ScriptBlock);
	return Html;
}
