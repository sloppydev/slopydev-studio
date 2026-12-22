#include "InfHeartEnhancedInputToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "InputAction.h"
#include "InputMappingContext.h"
#include "InputModifiers.h"
#include "InputTriggers.h"
#include "InputCoreTypes.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "UObject/Package.h"
#include "UObject/SavePackage.h"
#include "Misc/PackageName.h"
#include "ScopedTransaction.h"
#include "ToolsetRegistry/RaiseScriptError.h"

namespace
{
	bool SaveAssetPackage(UPackage* Package, UObject* Asset, FString& OutError)
	{
		if (!Package || !Asset)
		{
			OutError = TEXT("Null package or asset.");
			return false;
		}
		Package->MarkPackageDirty();
		const FString PackageFilename = FPackageName::LongPackageNameToFilename(
			Package->GetName(), FPackageName::GetAssetPackageExtension());
		FSavePackageArgs SaveArgs;
		SaveArgs.TopLevelFlags = RF_Public | RF_Standalone;
		SaveArgs.SaveFlags = SAVE_NoError;
		const bool bSaved = UPackage::SavePackage(Package, Asset, *PackageFilename, SaveArgs);
		if (!bSaved)
		{
			OutError = FString::Printf(TEXT("Failed saving package to %s"), *PackageFilename);
		}
		return bSaved;
	}

	FString NormalizePackagePath(const FString& PackagePath, const FString& AssetName)
	{
		FString Dir = PackagePath;
		Dir.TrimStartAndEndInline();
		if (!Dir.StartsWith(TEXT("/")))
		{
			Dir = TEXT("/Game/") + Dir;
		}
		while (Dir.EndsWith(TEXT("/")))
		{
			Dir.LeftChopInline(1);
		}
		return Dir + TEXT("/") + AssetName;
	}
}

FString UInfHeartEnhancedInputToolset::CreateInputAction(
	const FString& PackagePath,
	const FString& AssetName,
	const FString& ValueType)
{
	if (AssetName.IsEmpty())
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("AssetName cannot be empty."));
		return TEXT("{}");
	}

	const FString FullPkgName = NormalizePackagePath(PackagePath, AssetName);
	UPackage* Package = CreatePackage(*FullPkgName);
	if (!Package)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Failed to create package '%s'."), *FullPkgName));
		return TEXT("{}");
	}

	UInputAction* Action = FindObject<UInputAction>(Package, *AssetName);
	if (!Action)
	{
		Action = NewObject<UInputAction>(Package, *AssetName, RF_Public | RF_Standalone);
	}

	if (ValueType.Equals(TEXT("Axis1D"), ESearchCase::IgnoreCase))
	{
		Action->ValueType = EInputActionValueType::Axis1D;
	}
	else if (ValueType.Equals(TEXT("Axis2D"), ESearchCase::IgnoreCase))
	{
		Action->ValueType = EInputActionValueType::Axis2D;
	}
	else if (ValueType.Equals(TEXT("Axis3D"), ESearchCase::IgnoreCase))
	{
		Action->ValueType = EInputActionValueType::Axis3D;
	}
	else
	{
		Action->ValueType = EInputActionValueType::Boolean;
	}

	FAssetRegistryModule::AssetCreated(Action);
	FString SaveErr;
	const bool bSaved = SaveAssetPackage(Package, Action, SaveErr);

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), bSaved);
	Root->SetStringField(TEXT("asset_path"), Action->GetPathName());
	Root->SetStringField(TEXT("value_type"), ValueType);
	if (!bSaved) Root->SetStringField(TEXT("error"), SaveErr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartEnhancedInputToolset::CreateInputMappingContext(
	const FString& PackagePath,
	const FString& AssetName)
{
	if (AssetName.IsEmpty())
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("AssetName cannot be empty."));
		return TEXT("{}");
	}

	const FString FullPkgName = NormalizePackagePath(PackagePath, AssetName);
	UPackage* Package = CreatePackage(*FullPkgName);
	if (!Package)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Failed to create package '%s'."), *FullPkgName));
		return TEXT("{}");
	}

	UInputMappingContext* IMC = FindObject<UInputMappingContext>(Package, *AssetName);
	if (!IMC)
	{
		IMC = NewObject<UInputMappingContext>(Package, *AssetName, RF_Public | RF_Standalone);
	}

	FAssetRegistryModule::AssetCreated(IMC);
	FString SaveErr;
	const bool bSaved = SaveAssetPackage(Package, IMC, SaveErr);

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), bSaved);
	Root->SetStringField(TEXT("asset_path"), IMC->GetPathName());
	if (!bSaved) Root->SetStringField(TEXT("error"), SaveErr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartEnhancedInputToolset::AddInputKeyMapping(
	const FString& MappingContextPath,
	const FString& InputActionPath,
	const FString& KeyName,
	bool bNegate,
	bool bSwizzleYXZ,
	float DeadZoneLower,
	const FString& TriggerType)
{
	UInputMappingContext* IMC = LoadObject<UInputMappingContext>(nullptr, *MappingContextPath);
	if (!IMC)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("UInputMappingContext not found: %s"), *MappingContextPath));
		return TEXT("{}");
	}

	UInputAction* Action = LoadObject<UInputAction>(nullptr, *InputActionPath);
	if (!Action)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("UInputAction not found: %s"), *InputActionPath));
		return TEXT("{}");
	}

	const FKey Key(*KeyName);
	if (!Key.IsValid())
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Invalid FKey name: '%s'."), *KeyName));
		return TEXT("{}");
	}

	FScopedTransaction Transaction(FText::FromString(TEXT("InfHeartOS Add Enhanced Input Mapping")));
	IMC->Modify();

	FEnhancedActionKeyMapping& Mapping = IMC->MapKey(Action, Key);

	if (bSwizzleYXZ)
	{
		UInputModifierSwizzleAxis* Swiz = NewObject<UInputModifierSwizzleAxis>(IMC);
		Swiz->Order = EInputAxisSwizzle::YXZ;
		Mapping.Modifiers.Add(Swiz);
	}
	if (bNegate)
	{
		UInputModifierNegate* Neg = NewObject<UInputModifierNegate>(IMC);
		Mapping.Modifiers.Add(Neg);
	}
	if (DeadZoneLower > 0.0f)
	{
		UInputModifierDeadZone* DZ = NewObject<UInputModifierDeadZone>(IMC);
		DZ->LowerThreshold = FMath::Clamp(DeadZoneLower, 0.01f, 0.95f);
		Mapping.Modifiers.Add(DZ);
	}

	if (TriggerType.Equals(TEXT("Pressed"), ESearchCase::IgnoreCase))
	{
		Mapping.Triggers.Add(NewObject<UInputTriggerPressed>(IMC));
	}
	else if (TriggerType.Equals(TEXT("Down"), ESearchCase::IgnoreCase))
	{
		Mapping.Triggers.Add(NewObject<UInputTriggerDown>(IMC));
	}
	else if (TriggerType.Equals(TEXT("Released"), ESearchCase::IgnoreCase))
	{
		Mapping.Triggers.Add(NewObject<UInputTriggerReleased>(IMC));
	}
	else if (TriggerType.Equals(TEXT("Hold"), ESearchCase::IgnoreCase))
	{
		Mapping.Triggers.Add(NewObject<UInputTriggerHold>(IMC));
	}
	else if (TriggerType.Equals(TEXT("Tap"), ESearchCase::IgnoreCase))
	{
		Mapping.Triggers.Add(NewObject<UInputTriggerTap>(IMC));
	}

	FString SaveErr;
	const bool bSaved = SaveAssetPackage(IMC->GetOutermost(), IMC, SaveErr);

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), bSaved);
	Root->SetStringField(TEXT("mapping_context"), IMC->GetPathName());
	Root->SetStringField(TEXT("action"), Action->GetPathName());
	Root->SetStringField(TEXT("key"), Key.ToString());
	Root->SetNumberField(TEXT("total_mappings"), IMC->GetMappings().Num());
	if (!bSaved) Root->SetStringField(TEXT("error"), SaveErr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartEnhancedInputToolset::InspectInputMappingContext(const FString& MappingContextPath)
{
	UInputMappingContext* IMC = LoadObject<UInputMappingContext>(nullptr, *MappingContextPath);
	if (!IMC)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("UInputMappingContext not found: %s"), *MappingContextPath));
		return TEXT("{}");
	}

	TArray<TSharedPtr<FJsonValue>> MappingsArr;
	for (const FEnhancedActionKeyMapping& M : IMC->GetMappings())
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetStringField(TEXT("action"), M.Action ? M.Action->GetPathName() : TEXT("None"));
		Obj->SetStringField(TEXT("key"), M.Key.ToString());

		TArray<TSharedPtr<FJsonValue>> Mods;
		for (const TObjectPtr<UInputModifier>& Mod : M.Modifiers)
		{
			if (Mod) Mods.Add(MakeShared<FJsonValueString>(Mod->GetClass()->GetName()));
		}
		Obj->SetArrayField(TEXT("modifiers"), Mods);

		TArray<TSharedPtr<FJsonValue>> Trigs;
		for (const TObjectPtr<UInputTrigger>& Trig : M.Triggers)
		{
			if (Trig) Trigs.Add(MakeShared<FJsonValueString>(Trig->GetClass()->GetName()));
		}
		Obj->SetArrayField(TEXT("triggers"), Trigs);

		MappingsArr.Add(MakeShared<FJsonValueObject>(Obj));
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("mapping_context"), IMC->GetPathName());
	Root->SetNumberField(TEXT("mapping_count"), MappingsArr.Num());
	Root->SetArrayField(TEXT("mappings"), MappingsArr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}
