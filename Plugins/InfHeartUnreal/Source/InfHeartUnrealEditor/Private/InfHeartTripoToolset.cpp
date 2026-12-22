#include "InfHeartTripoToolset.h"
#include "InfHeartDirect3DToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartErrorLogger.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "AssetImportTask.h"
#include "AssetToolsModule.h"
#include "IAssetTools.h"
#include "AssetRegistry/AssetRegistryModule.h"
#include "AssetRegistry/IAssetRegistry.h"
#include "EditorAssetLibrary.h"
#include "StaticMeshEditorSubsystem.h"
#include "StaticMeshEditorSubsystemHelpers.h"
#include "Subsystems/ImportSubsystem.h"
#include "MaterialEditingLibrary.h"
#include "Factories/MaterialFactoryNew.h"
#include "Factories/MaterialInstanceConstantFactoryNew.h"
#include "Materials/Material.h"
#include "Materials/MaterialInstanceConstant.h"
#include "Materials/MaterialExpressionTextureSampleParameter2D.h"
#include "Engine/StaticMesh.h"
#include "Engine/Texture2D.h"
#include "StaticMeshResources.h"
#include "PhysicsEngine/BodySetup.h"

#include "UDynamicMesh.h"
#include "GeometryScript/GeometryScriptTypes.h"
#include "GeometryScript/MeshAssetFunctions.h"
#include "GeometryScript/MeshRepairFunctions.h"
#include "GeometryScript/MeshSimplifyFunctions.h"
#include "GeometryScript/MeshRemeshFunctions.h"
#include "GeometryScript/MeshNormalsFunctions.h"

#include "Async/Async.h"
#include "Interfaces/IPluginManager.h"
#include "Containers/Ticker.h"
#include "HAL/PlatformProcess.h"
#include "HAL/PlatformMisc.h"
#include "HAL/FileManager.h"
#include "HAL/CriticalSection.h"
#include "Misc/DateTime.h"
#include "Misc/ScopeLock.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Misc/Guid.h"
#include "Serialization/JsonSerializer.h"
#include "Serialization/JsonReader.h"

namespace
{
	const TCHAR* TripoMasterMaterialPackagePath = TEXT("/Game/GeneratedAssets/Tripo");
	const TCHAR* TripoMasterMaterialAssetName = TEXT("M_SlopyDev_TripoPBR");
	const TCHAR* TripoMasterMaterialObjectPath = TEXT("/Game/GeneratedAssets/Tripo/M_SlopyDev_TripoPBR.M_SlopyDev_TripoPBR");
	const TCHAR* TripoAutoHookFolderPrefix = TEXT("/Game/GeneratedAssets/Tripo/");
	const TCHAR* Direct3DAutoHookFolderPrefix = TEXT("/Game/GeneratedAssets/Direct3D/");

	int32 GTripoSuppressAutoHookDepth = 0;
	FDelegateHandle GTripoPostImportDelegateHandle;

	struct FScopedSuppressTripoAutoHook
	{
		FScopedSuppressTripoAutoHook() { ++GTripoSuppressAutoHookDepth; }
		~FScopedSuppressTripoAutoHook() { --GTripoSuppressAutoHookDepth; }
	};

	FString FindFileInPath(const FString& ExeName)
	{
		const FString PathEnv = FPlatformMisc::GetEnvironmentVariable(TEXT("PATH"));
		TArray<FString> Dirs;
		PathEnv.ParseIntoArray(Dirs, TEXT(";"), true);
		for (FString Dir : Dirs)
		{
			Dir.TrimStartAndEndInline();
			Dir.TrimQuotesInline();
			if (Dir.IsEmpty()) continue;
			const FString Candidate = FPaths::Combine(Dir, ExeName);
			if (FPaths::FileExists(Candidate))
			{
				return Candidate;
			}
		}
		return FString();
	}

	FString FindPythonExe()
	{
		const FString PathPy = FindFileInPath(TEXT("python.exe"));
		if (!PathPy.IsEmpty() && !PathPy.Contains(TEXT("WindowsApps")))
		{
			return FPaths::ConvertRelativePathToFull(PathPy);
		}
		const FString EnginePy313 = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries"), TEXT("ThirdParty"), TEXT("Python3"), TEXT("3.13"), TEXT("Win64"), TEXT("python.exe")));
		if (FPaths::FileExists(EnginePy313))
		{
			return EnginePy313;
		}
		const FString EnginePy = FPaths::ConvertRelativePathToFull(
			FPaths::Combine(FPaths::EngineDir(), TEXT("Binaries"), TEXT("ThirdParty"), TEXT("Python3"), TEXT("Win64"), TEXT("python.exe")));
		if (FPaths::FileExists(EnginePy))
		{
			return EnginePy;
		}
		return PathPy.IsEmpty() ? TEXT("python.exe") : FPaths::ConvertRelativePathToFull(PathPy);
	}

	FString FindTripoWorkerScript()
	{
		if (TSharedPtr<IPlugin> Plugin = IPluginManager::Get().FindPlugin(TEXT("InfHeartUnreal")))
		{
			const FString Bundled = FPaths::ConvertRelativePathToFull(
				FPaths::Combine(Plugin->GetContentDir(), TEXT("Bridge"), TEXT("slopydev_tripo_worker.py")));
			if (FPaths::FileExists(Bundled))
			{
				return Bundled;
			}
		}
		return FString();
	}

	FString QuoteArg(const FString& Arg)
	{
		FString Escaped = Arg.Replace(TEXT("\""), TEXT("\\\""));
		if (Escaped.IsEmpty() || Escaped.Contains(TEXT(" ")) || Escaped.Contains(TEXT("\t")) || Escaped.Contains(TEXT("\"")))
		{
			return TEXT("\"") + Escaped + TEXT("\"");
		}
		return Escaped;
	}

	FString MakeErrorJson(const FString& Message)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetBoolField(TEXT("ok"), false);
		Obj->SetStringField(TEXT("error"), Message);
		return InfHeartHelpers::SerializeJsonObject(Obj);
	}

	/** Above this, Nanite keeps its own smaller stand-in: a full copy would only cost memory. */
	constexpr int32 MaxFullFallbackTriangles = 200000;

	/**
	 * Imports arrive with Nanite on, and then LOD0 is a stand-in with a fraction of the triangles. The LODs, and
	 * every project or view without Nanite, would use that. Keep all triangles of a game-sized mesh instead.
	 * The caller rebuilds the mesh.
	 */
	bool KeepFullLod0BesideNanite(UStaticMesh* Mesh)
	{
		if (!IsValid(Mesh) || !Mesh->IsNaniteEnabled() || Mesh->GetNumNaniteTriangles() > MaxFullFallbackTriangles)
		{
			return false;
		}
		FMeshNaniteSettings Settings = Mesh->GetNaniteSettings();
		Settings.FallbackTarget = ENaniteFallbackTarget::PercentTriangles;
		Settings.FallbackPercentTriangles = 1.0f;
		Mesh->SetNaniteSettings(Settings);
		return true;
	}

	int32 GetStaticMeshLod0Triangles(const UStaticMesh* Mesh)
	{
		if (!IsValid(Mesh)) return 0;
		const FStaticMeshRenderData* RD = Mesh->GetRenderData();
		if (RD && RD->LODResources.Num() > 0)
		{
			return RD->LODResources[0].GetNumTriangles();
		}
		return 0;
	}

	TArray<float> ParseLodPercents(const FString& Csv)
	{
		TArray<float> Out;
		TArray<FString> Parts;
		Csv.ParseIntoArray(Parts, TEXT(","), true);
		for (FString P : Parts)
		{
			P.TrimStartAndEndInline();
			if (P.IsEmpty()) continue;
			float Val = FCString::Atof(*P);
			if (Val > 1.0f && Val <= 100.0f)
			{
				Val *= 0.01f; // Accept both 0.5 and 50
			}
			Val = FMath::Clamp(Val, 0.02f, 1.0f);
			Out.Add(Val);
		}
		if (Out.Num() == 0)
		{
			Out = { 1.0f, 0.5f, 0.25f, 0.10f };
		}
		if (Out[0] < 0.99f)
		{
			Out.Insert(1.0f, 0);
		}
		return Out;
	}

	UMaterial* EnsureTripoPbrMasterMaterial()
	{
		if (UObject* ExistingObj = LoadObject<UMaterial>(nullptr, TripoMasterMaterialObjectPath))
		{
			if (UMaterial* ExistingMat = Cast<UMaterial>(ExistingObj))
			{
				return ExistingMat;
			}
		}

		UEditorAssetLibrary::MakeDirectory(TripoMasterMaterialPackagePath);

		IAssetTools& AssetTools = FModuleManager::LoadModuleChecked<FAssetToolsModule>(TEXT("AssetTools")).Get();
		UMaterialFactoryNew* MatFactory = NewObject<UMaterialFactoryNew>();
		UMaterial* MasterMat = Cast<UMaterial>(
			AssetTools.CreateAsset(TripoMasterMaterialAssetName, TripoMasterMaterialPackagePath, UMaterial::StaticClass(), MatFactory));
		if (!MasterMat)
		{
			return nullptr;
		}

		UTexture* DefaultWhite = LoadObject<UTexture>(nullptr, TEXT("/Engine/EngineResources/WhiteSquareTexture.WhiteSquareTexture"));
		UTexture* DefaultBlack = LoadObject<UTexture>(nullptr, TEXT("/Engine/EngineResources/Black.Black"));
		UTexture* DefaultNormal = LoadObject<UTexture>(nullptr, TEXT("/Engine/EngineResources/DefaultTexture.DefaultTexture"));

		auto AddTexParam = [MasterMat](const FName& ParamName, EMaterialSamplerType SamplerType, UTexture* DefaultTex, int32 PosX, int32 PosY) -> UMaterialExpressionTextureSampleParameter2D*
		{
			UMaterialExpression* Expr = UMaterialEditingLibrary::CreateMaterialExpression(
				MasterMat, UMaterialExpressionTextureSampleParameter2D::StaticClass(), PosX, PosY);
			UMaterialExpressionTextureSampleParameter2D* TexParam = Cast<UMaterialExpressionTextureSampleParameter2D>(Expr);
			if (TexParam)
			{
				TexParam->ParameterName = ParamName;
				TexParam->SamplerType = SamplerType;
				if (DefaultTex)
				{
					TexParam->Texture = DefaultTex;
				}
			}
			return TexParam;
		};

		if (auto* BaseColorExpr = AddTexParam(TEXT("BaseColor"), SAMPLERTYPE_Color, DefaultWhite, -420, -280))
		{
			UMaterialEditingLibrary::ConnectMaterialProperty(BaseColorExpr, TEXT("RGB"), MP_BaseColor);
		}
		if (auto* MetallicExpr = AddTexParam(TEXT("Metallic"), SAMPLERTYPE_LinearColor, DefaultBlack, -420, -80))
		{
			UMaterialEditingLibrary::ConnectMaterialProperty(MetallicExpr, TEXT("R"), MP_Metallic);
		}
		if (auto* RoughnessExpr = AddTexParam(TEXT("Roughness"), SAMPLERTYPE_LinearColor, DefaultWhite, -420, 120))
		{
			UMaterialEditingLibrary::ConnectMaterialProperty(RoughnessExpr, TEXT("R"), MP_Roughness);
		}
		if (auto* NormalExpr = AddTexParam(TEXT("Normal"), SAMPLERTYPE_Normal, DefaultNormal, -420, 320))
		{
			UMaterialEditingLibrary::ConnectMaterialProperty(NormalExpr, TEXT("RGB"), MP_Normal);
		}
		if (auto* AoExpr = AddTexParam(TEXT("AmbientOcclusion"), SAMPLERTYPE_LinearColor, DefaultWhite, -420, 520))
		{
			UMaterialEditingLibrary::ConnectMaterialProperty(AoExpr, TEXT("R"), MP_AmbientOcclusion);
		}

		UMaterialEditingLibrary::RecompileMaterial(MasterMat);
		MasterMat->MarkPackageDirty();
		UEditorAssetLibrary::SaveLoadedAsset(MasterMat, false);
		return MasterMat;
	}

	bool DoesMaterialHaveLinkedTextures(UMaterialInterface* Mat)
	{
		if (!IsValid(Mat))
		{
			return false;
		}
		const FString Name = Mat->GetName();
		if (Name.Contains(TEXT("WorldGridMaterial")) || Name.Contains(TEXT("DefaultMaterial")))
		{
			return false;
		}
		// Unreal's glTF materials fill unused inputs with plain placeholder textures. Those do not count.
		const auto IsOwnTexture = [](const UTexture* Texture)
		{
			return IsValid(Texture)
				&& !Texture->GetPathName().StartsWith(TEXT("/Engine/"))
				&& !Texture->GetPathName().StartsWith(TEXT("/InterchangeAssets/"));
		};

		// The old overload with a feature level is an empty stub since UE 5.7: it never reports a texture.
		TArray<UTexture*> UsedTextures;
		Mat->GetUsedTextures(UsedTextures);
		if (UsedTextures.ContainsByPredicate(IsOwnTexture))
		{
			return true;
		}

		// The list above needs compiled shaders. Until those exist, look at the texture parameters.
		TArray<FMaterialParameterInfo> Infos;
		TArray<FGuid> Ids;
		Mat->GetAllTextureParameterInfo(Infos, Ids);
		return Infos.ContainsByPredicate([Mat, &IsOwnTexture](const FMaterialParameterInfo& Info)
		{
			UTexture* Texture = nullptr;
			return Mat->GetTextureParameterValue(Info, Texture) && IsOwnTexture(Texture);
		});
	}

	struct FPbrTextureSet
	{
		UTexture2D* BaseColor = nullptr;
		UTexture2D* Normal = nullptr;
		UTexture2D* Roughness = nullptr;
		UTexture2D* Metallic = nullptr;
		UTexture2D* AmbientOcclusion = nullptr;

		int32 Count() const
		{
			return (BaseColor ? 1 : 0) + (Normal ? 1 : 0) + (Roughness ? 1 : 0) + (Metallic ? 1 : 0) + (AmbientOcclusion ? 1 : 0);
		}
	};

	void ClassifyTexture(UTexture2D* Tex, FPbrTextureSet& Set)
	{
		if (!IsValid(Tex)) return;
		const FString Low = Tex->GetName().ToLower();

		if (!Set.Normal && (Low.Contains(TEXT("normal")) || Low.Contains(TEXT("_nrm")) || Low.Contains(TEXT("_norm"))))
		{
			Set.Normal = Tex;
			if (Tex->CompressionSettings != TC_Normalmap)
			{
				Tex->CompressionSettings = TC_Normalmap;
				Tex->SRGB = false;
				Tex->UpdateResource();
				Tex->MarkPackageDirty();
			}
			return;
		}
		if (!Set.Roughness && (Low.Contains(TEXT("roughness")) || Low.Contains(TEXT("_rough"))))
		{
			Set.Roughness = Tex;
			if (Tex->SRGB)
			{
				Tex->SRGB = false;
				Tex->UpdateResource();
				Tex->MarkPackageDirty();
			}
			return;
		}
		if (!Set.Metallic && (Low.Contains(TEXT("metallic")) || Low.Contains(TEXT("_metal"))))
		{
			Set.Metallic = Tex;
			if (Tex->SRGB)
			{
				Tex->SRGB = false;
				Tex->UpdateResource();
				Tex->MarkPackageDirty();
			}
			return;
		}
		if (!Set.AmbientOcclusion && (Low.Contains(TEXT("_ao")) || Low.Contains(TEXT("occlusion")) || Low.Contains(TEXT("ambient"))))
		{
			Set.AmbientOcclusion = Tex;
			if (Tex->SRGB)
			{
				Tex->SRGB = false;
				Tex->UpdateResource();
				Tex->MarkPackageDirty();
			}
			return;
		}
		if (!Set.BaseColor && (Low.Contains(TEXT("albedo")) || Low.Contains(TEXT("basecolor")) || Low.Contains(TEXT("base_color")) || Low.Contains(TEXT("diffuse")) || Low.Contains(TEXT("color")) || Low.Contains(TEXT("pbr_texture"))))
		{
			Set.BaseColor = Tex;
		}
	}

	void ImportTexturesFromDirectory(const FString& TextureDir, const FString& DestAssetFolder, TArray<UTexture2D*>& OutTextures)
	{
		if (TextureDir.IsEmpty() || !FPaths::DirectoryExists(TextureDir))
		{
			return;
		}

		TArray<FString> FoundFiles;
		IFileManager::Get().FindFiles(FoundFiles, *FPaths::Combine(TextureDir, TEXT("*.*")), true, false);
		TArray<UAssetImportTask*> Tasks;

		const FString TexDest = DestAssetFolder + TEXT("/Textures");
		UEditorAssetLibrary::MakeDirectory(TexDest);

		for (const FString& RelFile : FoundFiles)
		{
			const FString Ext = FPaths::GetExtension(RelFile).ToLower();
			if (Ext != TEXT("png") && Ext != TEXT("jpg") && Ext != TEXT("jpeg") && Ext != TEXT("tga") && Ext != TEXT("exr"))
			{
				continue;
			}
			UAssetImportTask* Task = NewObject<UAssetImportTask>();
			Task->Filename = FPaths::Combine(TextureDir, RelFile);
			Task->DestinationPath = TexDest;
			Task->DestinationName = UInfHeartTripoToolset::SanitizeAssetName(FPaths::GetBaseFilename(RelFile), TEXT("T_Tripo"));
			Task->bAutomated = true;
			Task->bReplaceExisting = true;
			Task->bSave = true;
			Tasks.Add(Task);
		}

		if (Tasks.Num() > 0)
		{
			IAssetTools& AssetTools = FModuleManager::LoadModuleChecked<FAssetToolsModule>(TEXT("AssetTools")).Get();
			AssetTools.ImportAssetTasks(Tasks);
			for (UAssetImportTask* Task : Tasks)
			{
				for (const FString& Path : Task->ImportedObjectPaths)
				{
					if (UTexture2D* Tex = Cast<UTexture2D>(StaticLoadObject(UTexture2D::StaticClass(), nullptr, *Path)))
					{
						OutTextures.AddUnique(Tex);
					}
				}
			}
		}
	}

	TSharedRef<FJsonObject> AutoWirePbrMaterialIfNeeded(
		UStaticMesh* Mesh,
		const FString& AssetName,
		const FString& AssetFolder,
		const FString& TextureDir,
		const TArray<UTexture2D*>& ImportedTextures)
	{
		TSharedRef<FJsonObject> MatReport = MakeShared<FJsonObject>();
		if (!IsValid(Mesh))
		{
			MatReport->SetStringField(TEXT("status"), TEXT("no_mesh"));
			return MatReport;
		}

		// Collect any loose PBR textures from TextureDir + already-imported textures in AssetFolder
		TArray<UTexture2D*> AllTextures = ImportedTextures;
		ImportTexturesFromDirectory(TextureDir, AssetFolder, AllTextures);

		// Also scan AssetRegistry under AssetFolder for textures imported by Interchange/FBX
		IAssetRegistry& AssetRegistry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry")).Get();
		TArray<FAssetData> FolderAssets;
		AssetRegistry.GetAssetsByPath(FName(*AssetFolder), FolderAssets, true);
		for (const FAssetData& AD : FolderAssets)
		{
			if (AD.AssetClassPath == UTexture2D::StaticClass()->GetClassPathName())
			{
				if (UTexture2D* Tex = Cast<UTexture2D>(AD.GetAsset()))
				{
					AllTextures.AddUnique(Tex);
				}
			}
		}

		// Inspect existing material slots on the mesh
		const TArray<FStaticMaterial>& Slots = Mesh->GetStaticMaterials();
		bool bHasMissingOrUnwiredSlot = (Slots.Num() == 0);
		TArray<TSharedPtr<FJsonValue>> ExistingMatPaths;
		for (const FStaticMaterial& Slot : Slots)
		{
			if (!DoesMaterialHaveLinkedTextures(Slot.MaterialInterface))
			{
				bHasMissingOrUnwiredSlot = true;
			}
			else
			{
				ExistingMatPaths.Add(MakeShared<FJsonValueString>(Slot.MaterialInterface->GetPathName()));
			}
		}

		// If Interchange already wired PBR materials cleanly and no extra TextureDir files need linking, preserve them!
		if (!bHasMissingOrUnwiredSlot && TextureDir.IsEmpty())
		{
			MatReport->SetStringField(TEXT("status"), TEXT("already_wired_by_interchange"));
			MatReport->SetNumberField(TEXT("slot_count"), Slots.Num());
			MatReport->SetArrayField(TEXT("materials"), ExistingMatPaths);
			return MatReport;
		}

		FPbrTextureSet PbrSet;
		for (UTexture2D* Tex : AllTextures)
		{
			ClassifyTexture(Tex, PbrSet);
		}
		// Fallback: if there is a single unclassified texture, use it as BaseColor
		if (!PbrSet.BaseColor && AllTextures.Num() > 0)
		{
			for (UTexture2D* Tex : AllTextures)
			{
				if (Tex != PbrSet.Normal && Tex != PbrSet.Roughness && Tex != PbrSet.Metallic && Tex != PbrSet.AmbientOcclusion)
				{
					PbrSet.BaseColor = Tex;
					break;
				}
			}
		}

		if (PbrSet.Count() == 0)
		{
			MatReport->SetStringField(TEXT("status"), bHasMissingOrUnwiredSlot ? TEXT("no_pbr_textures_found") : TEXT("kept_imported_materials"));
			MatReport->SetNumberField(TEXT("slot_count"), Slots.Num());
			MatReport->SetArrayField(TEXT("materials"), ExistingMatPaths);
			return MatReport;
		}

		UMaterial* MasterMat = EnsureTripoPbrMasterMaterial();
		if (!MasterMat)
		{
			MatReport->SetStringField(TEXT("status"), TEXT("failed_creating_master_material"));
			return MatReport;
		}

		const FString MiName = FString::Printf(TEXT("MI_%s"), *AssetName);
		const FString MiObjPath = FString::Printf(TEXT("%s/%s.%s"), *AssetFolder, *MiName, *MiName);
		UMaterialInstanceConstant* MIC = Cast<UMaterialInstanceConstant>(StaticLoadObject(UMaterialInstanceConstant::StaticClass(), nullptr, *MiObjPath));
		if (!MIC)
		{
			IAssetTools& AssetTools = FModuleManager::LoadModuleChecked<FAssetToolsModule>(TEXT("AssetTools")).Get();
			UMaterialInstanceConstantFactoryNew* MiFactory = NewObject<UMaterialInstanceConstantFactoryNew>();
			MiFactory->InitialParent = MasterMat;
			MIC = Cast<UMaterialInstanceConstant>(
				AssetTools.CreateAsset(MiName, AssetFolder, UMaterialInstanceConstant::StaticClass(), MiFactory));
		}

		if (!MIC)
		{
			MatReport->SetStringField(TEXT("status"), TEXT("failed_creating_material_instance"));
			return MatReport;
		}

		if (MIC->Parent != MasterMat)
		{
			MIC->SetParentEditorOnly(MasterMat);
		}

		TArray<TSharedPtr<FJsonValue>> WiredChannels;
		if (PbrSet.BaseColor)
		{
			UMaterialEditingLibrary::SetMaterialInstanceTextureParameterValue(MIC, TEXT("BaseColor"), PbrSet.BaseColor);
			WiredChannels.Add(MakeShared<FJsonValueString>(TEXT("BaseColor")));
		}
		if (PbrSet.Normal)
		{
			UMaterialEditingLibrary::SetMaterialInstanceTextureParameterValue(MIC, TEXT("Normal"), PbrSet.Normal);
			WiredChannels.Add(MakeShared<FJsonValueString>(TEXT("Normal")));
		}
		if (PbrSet.Roughness)
		{
			UMaterialEditingLibrary::SetMaterialInstanceTextureParameterValue(MIC, TEXT("Roughness"), PbrSet.Roughness);
			WiredChannels.Add(MakeShared<FJsonValueString>(TEXT("Roughness")));
		}
		if (PbrSet.Metallic)
		{
			UMaterialEditingLibrary::SetMaterialInstanceTextureParameterValue(MIC, TEXT("Metallic"), PbrSet.Metallic);
			WiredChannels.Add(MakeShared<FJsonValueString>(TEXT("Metallic")));
		}
		if (PbrSet.AmbientOcclusion)
		{
			UMaterialEditingLibrary::SetMaterialInstanceTextureParameterValue(MIC, TEXT("AmbientOcclusion"), PbrSet.AmbientOcclusion);
			WiredChannels.Add(MakeShared<FJsonValueString>(TEXT("AmbientOcclusion")));
		}

		UMaterialEditingLibrary::UpdateMaterialInstance(MIC);
		MIC->MarkPackageDirty();
		UEditorAssetLibrary::SaveLoadedAsset(MIC, false);

		int32 SlotsAssigned = 0;
		if (Mesh->GetStaticMaterials().Num() == 0)
		{
			Mesh->AddMaterial(MIC);
			SlotsAssigned = 1;
		}
		else
		{
			for (int32 i = 0; i < Mesh->GetStaticMaterials().Num(); ++i)
			{
				if (!DoesMaterialHaveLinkedTextures(Mesh->GetMaterial(i)) || !TextureDir.IsEmpty())
				{
					Mesh->SetMaterial(i, MIC);
					++SlotsAssigned;
				}
			}
		}

		Mesh->MarkPackageDirty();

		MatReport->SetStringField(TEXT("status"), TEXT("auto_wired_pbr_instance"));
		MatReport->SetStringField(TEXT("master_material"), MasterMat->GetPathName());
		MatReport->SetStringField(TEXT("material_instance"), MIC->GetPathName());
		MatReport->SetArrayField(TEXT("wired_channels"), WiredChannels);
		MatReport->SetNumberField(TEXT("slots_assigned"), SlotsAssigned);
		return MatReport;
	}
}

FString UInfHeartTripoToolset::SanitizeAssetName(const FString& RawName, const FString& Fallback)
{
	FString Out;
	const FString Trimmed = RawName.TrimStartAndEnd();
	for (TCHAR Ch : Trimmed)
	{
		if (FChar::IsAlnum(Ch) || Ch == TEXT('_'))
		{
			Out.AppendChar(Ch);
		}
		else if (Ch == TEXT(' ') || Ch == TEXT('-') || Ch == TEXT('.'))
		{
			if (!Out.EndsWith(TEXT("_")) && !Out.IsEmpty())
			{
				Out.AppendChar(TEXT('_'));
			}
		}
	}
	while (Out.EndsWith(TEXT("_")))
	{
		Out.LeftChopInline(1);
	}
	if (Out.IsEmpty())
	{
		Out = Fallback;
	}
	if (FChar::IsDigit(Out[0]))
	{
		Out = TEXT("SM_") + Out;
	}
	if (Out.Len() > 48)
	{
		Out.LeftInline(48);
	}
	return Out;
}

FString UInfHeartTripoToolset::RunTripoWorkerCommand(
	const TArray<FString>& Args,
	const FString& StdinPayload,
	TFunction<void(const TSharedPtr<FJsonObject>&)> OnProgressEvent)
{
	const FString WorkerScript = FindTripoWorkerScript();
	if (WorkerScript.IsEmpty())
	{
		return MakeErrorJson(TEXT("SLOPYDEV Tripo worker script not found in plugin Content/Bridge/slopydev_tripo_worker.py."));
	}

	const FString PythonExe = FindPythonExe();
	FString ParamStr = QuoteArg(WorkerScript);
	for (const FString& A : Args)
	{
		ParamStr += TEXT(" ") + QuoteArg(A);
	}

	void* StdoutRead = nullptr;
	void* StdoutWrite = nullptr;
	if (!FPlatformProcess::CreatePipe(StdoutRead, StdoutWrite, false))
	{
		return MakeErrorJson(TEXT("Failed to create stdout pipe for Tripo worker."));
	}

	void* StdinRead = nullptr;
	void* StdinWrite = nullptr;
	const bool bUseStdin = !StdinPayload.IsEmpty();
	if (bUseStdin && !FPlatformProcess::CreatePipe(StdinRead, StdinWrite, true))
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		return MakeErrorJson(TEXT("Failed to create stdin pipe for Tripo worker."));
	}

	uint32 ProcId = 0;
	FProcHandle Proc = FPlatformProcess::CreateProc(
		*PythonExe,
		*ParamStr,
		false,
		true,
		true,
		&ProcId,
		0,
		*FPaths::ProjectDir(),
		StdoutWrite,
		StdinRead,
		StdoutWrite);

	if (!Proc.IsValid())
	{
		FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
		if (bUseStdin)
		{
			FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
		}
		return MakeErrorJson(FString::Printf(TEXT("Failed to spawn Python Tripo worker (%s)."), *PythonExe));
	}

	if (bUseStdin)
	{
		FTCHARToUTF8 Utf8(*StdinPayload);
		FPlatformProcess::WritePipe(StdinWrite, reinterpret_cast<const uint8*>(Utf8.Get()), Utf8.Length());
		// Close write end immediately so Python's sys.stdin.read() gets EOF
		FPlatformProcess::ClosePipe(nullptr, StdinWrite);
		StdinWrite = nullptr;
	}

	FString Buffer;
	FString LastJsonLine;
	FString AllOutput;

	auto DrainBuffer = [&](bool bFlushAll)
	{
		int32 NewlineIdx = INDEX_NONE;
		while (Buffer.FindChar(TEXT('\n'), NewlineIdx))
		{
			FString Line = Buffer.Left(NewlineIdx);
			Buffer.RightChopInline(NewlineIdx + 1);
			Line.TrimStartAndEndInline();
			if (Line.IsEmpty()) continue;
			AllOutput += Line + TEXT("\n");
			if (Line.StartsWith(TEXT("{")))
			{
				LastJsonLine = Line;
				if (OnProgressEvent)
				{
					TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Line);
					TSharedPtr<FJsonObject> EvObj;
					if (FJsonSerializer::Deserialize(Reader, EvObj) && EvObj.IsValid())
					{
						OnProgressEvent(EvObj);
					}
				}
			}
		}
		if (bFlushAll)
		{
			Buffer.TrimStartAndEndInline();
			if (!Buffer.IsEmpty())
			{
				AllOutput += Buffer;
				if (Buffer.StartsWith(TEXT("{")))
				{
					LastJsonLine = Buffer;
				}
				Buffer.Empty();
			}
		}
	};

	while (FPlatformProcess::IsProcRunning(Proc))
	{
		const FString Chunk = FPlatformProcess::ReadPipe(StdoutRead);
		if (!Chunk.IsEmpty())
		{
			Buffer += Chunk;
			DrainBuffer(false);
		}
		else
		{
			FPlatformProcess::Sleep(0.05f);
		}
	}

	// Drain remaining output after process exit
	for (int32 Pass = 0; Pass < 8; ++Pass)
	{
		const FString Chunk = FPlatformProcess::ReadPipe(StdoutRead);
		if (Chunk.IsEmpty()) break;
		Buffer += Chunk;
	}
	DrainBuffer(true);

	int32 ReturnCode = 0;
	FPlatformProcess::GetProcReturnCode(Proc, &ReturnCode);
	FPlatformProcess::CloseProc(Proc);
	FPlatformProcess::ClosePipe(StdoutRead, StdoutWrite);
	if (bUseStdin)
	{
		FPlatformProcess::ClosePipe(StdinRead, StdinWrite);
	}

	if (!LastJsonLine.IsEmpty())
	{
		return LastJsonLine;
	}

	return MakeErrorJson(FString::Printf(TEXT("Tripo worker exited (code %d) without JSON output: %s"), ReturnCode, *AllOutput.Left(400)));
}

FString UInfHeartTripoToolset::TripoGetAuthStatus()
{
	return RunTripoWorkerCommand({ TEXT("status") }, FString());
}

FString UInfHeartTripoToolset::SaveTripoApiKeySecure(const FString& ApiKey, const FString& Region)
{
	const FString CleanKey = ApiKey.TrimStartAndEnd();
	if (CleanKey.IsEmpty())
	{
		return MakeErrorJson(TEXT("API key cannot be empty."));
	}
	// Pass key strictly via stdin pipe (never CLI args, never logged!)
	TSharedRef<FJsonObject> InObj = MakeShared<FJsonObject>();
	InObj->SetStringField(TEXT("apiKey"), CleanKey);
	InObj->SetStringField(TEXT("region"), Region.IsEmpty() ? TEXT("ov") : Region);
	return RunTripoWorkerCommand({ TEXT("set-key") }, InfHeartHelpers::SerializeJsonObject(InObj));
}

FString UInfHeartTripoToolset::ClearTripoApiKeySecure()
{
	return RunTripoWorkerCommand({ TEXT("clear-key") }, FString());
}

FString UInfHeartTripoToolset::SwitchTripoCliProfile(const FString& ProfileName)
{
	return RunTripoWorkerCommand({ TEXT("switch-profile"), TEXT("--profile"), ProfileName.TrimStartAndEnd() }, FString());
}

bool UInfHeartTripoToolset::LaunchTripoLoginTerminal()
{
	const FString ScriptPath = FPaths::Combine(
		FPaths::ProjectSavedDir(), TEXT("InfHeartUnreal"), TEXT("slopydev_tripo_login.ps1"));
	IFileManager::Get().MakeDirectory(*FPaths::GetPath(ScriptPath), true);

	const FString ScriptBody = TEXT(
		"Write-Host '=== SLOPYDEV x Tripo 3D Official Browser OAuth Login ===' -ForegroundColor Cyan\r\n"
		"$tripo = Get-Command tripo -ErrorAction SilentlyContinue\r\n"
		"if (-not $tripo) {\r\n"
		"  Write-Host 'Installing official tripo-cli via npm...' -ForegroundColor Yellow\r\n"
		"  npm install -g tripo-cli\r\n"
		"  $tripo = Get-Command tripo -ErrorAction SilentlyContinue\r\n"
		"}\r\n"
		"if ($tripo) {\r\n"
		"  & $tripo.Source login\r\n"
		"  Write-Host 'Tripo sign-in finished! Return to SLOPYDEV in Unreal Engine and click Refresh.' -ForegroundColor Green\r\n"
		"} else {\r\n"
		"  Write-Host 'Could not locate npm/tripo-cli. You can paste a Tripo API key directly inside SLOPYDEV.' -ForegroundColor Red\r\n"
		"}\r\n");

	FFileHelper::SaveStringToFile(ScriptBody, *ScriptPath, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM);

	const FString FullScript = FPaths::ConvertRelativePathToFull(ScriptPath);
	const FString CmdExe = TEXT("C:\\Windows\\System32\\cmd.exe");
	const FString CmdArgs = FString::Printf(
		TEXT("/c start \"SLOPYDEV - Tripo 3D Login\" powershell.exe -NoExit -ExecutionPolicy Bypass -File \"%s\""),
		*FullScript);

	FProcHandle Handle = FPlatformProcess::CreateProc(
		*CmdExe, *CmdArgs, true, false, false, nullptr, 0, nullptr, nullptr);
	return Handle.IsValid();
}

TSharedRef<FJsonObject> UInfHeartTripoToolset::RunMeshCleanupAndLodsOnAsset(
	UStaticMesh* StaticMesh,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision)
{
	TSharedRef<FJsonObject> Report = MakeShared<FJsonObject>();
	if (!IsValid(StaticMesh))
	{
		Report->SetBoolField(TEXT("ok"), false);
		Report->SetStringField(TEXT("error"), TEXT("Invalid StaticMesh."));
		return Report;
	}

	UStaticMeshEditorSubsystem* SmSub = GEditor ? GEditor->GetEditorSubsystem<UStaticMeshEditorSubsystem>() : nullptr;
	const int32 TrisBefore = FMath::Max(GetStaticMeshLod0Triangles(StaticMesh), StaticMesh->GetNumNaniteTriangles());
	const int32 VertsBefore = SmSub ? SmSub->GetNumberVerts(StaticMesh, 0) : 0;
	const bool bFullLod0 = KeepFullLod0BesideNanite(StaticMesh);

	Report->SetStringField(TEXT("asset_path"), StaticMesh->GetPathName());
	Report->SetNumberField(TEXT("triangles_before"), TrisBefore);
	Report->SetNumberField(TEXT("vertices_before"), VertsBefore);

	bool bCleanupApplied = false;
	int32 NumFilledHoles = 0;
	int32 NumFailedHoles = 0;
	FString RetopoMode = TEXT("cleanup_only");

	if (bRunGeometryCleanup)
	{
		UDynamicMesh* DynMesh = NewObject<UDynamicMesh>(GetTransientPackage());
		FGeometryScriptCopyMeshFromAssetOptions FromOpts;
		FromOpts.bApplyBuildSettings = true;
		FromOpts.bRequestTangents = true;
		FromOpts.bIgnoreRemoveDegenerates = false;
		FromOpts.bUseBuildScale = true;

		FGeometryScriptMeshReadLOD ReadLOD;
		ReadLOD.LODType = EGeometryScriptLODType::SourceModel;
		ReadLOD.LODIndex = 0;

		EGeometryScriptOutcomePins ReadOutcome = EGeometryScriptOutcomePins::Failure;
		UGeometryScriptLibrary_StaticMeshFunctions::CopyMeshFromStaticMeshV2(
			StaticMesh, DynMesh, FromOpts, ReadLOD, ReadOutcome, true);

		if (ReadOutcome == EGeometryScriptOutcomePins::Success && DynMesh->GetTriangleCount() > 0)
		{
			// 1. Remove unused vertices & weld duplicate open edges
			UGeometryScriptLibrary_MeshRepairFunctions::RemoveUnusedVertices(DynMesh);

			FGeometryScriptWeldEdgesOptions WeldOpts;
			WeldOpts.Tolerance = 1e-4f;
			WeldOpts.bOnlyUniquePairs = true;
			UGeometryScriptLibrary_MeshRepairFunctions::WeldMeshEdges(DynMesh, WeldOpts);

			// 2. Repair / delete zero-area degenerate triangles
			FGeometryScriptDegenerateTriangleOptions DegenOpts;
			DegenOpts.Mode = EGeometryScriptRepairMeshMode::RepairOrDelete;
			DegenOpts.MinTriangleArea = 0.0001;
			DegenOpts.MinEdgeLength = 0.0001;
			UGeometryScriptLibrary_MeshRepairFunctions::RepairMeshDegenerateGeometry(DynMesh, DegenOpts);

			// 3. Remove microscopic floating junk islands (guard against tiny intentional props)
			if (DynMesh->GetTriangleCount() > 64)
			{
				FGeometryScriptRemoveSmallComponentOptions SmallOpts;
				SmallOpts.MinVolume = 0.0001f;
				SmallOpts.MinArea = 0.001f;
				SmallOpts.MinTriangleCount = 4;
				UGeometryScriptLibrary_MeshRepairFunctions::RemoveSmallComponents(DynMesh, SmallOpts);
			}

			// 4. Fill open holes cleanly
			FGeometryScriptFillHolesOptions FillOpts;
			FillOpts.FillMethod = EGeometryScriptFillHolesMethod::Automatic;
			FillOpts.bDeleteIsolatedTriangles = true;
			UGeometryScriptLibrary_MeshRepairFunctions::FillAllMeshHoles(DynMesh, FillOpts, NumFilledHoles, NumFailedHoles);

			// 5. Optional retopology / target triangle reduction
			if (TargetPolycount > 0)
			{
				if (bUniformRemesh)
				{
					FGeometryScriptRemeshOptions RemeshOpts;
					RemeshOpts.bDiscardAttributes = false;
					RemeshOpts.bReprojectToInputMesh = true;
					RemeshOpts.SmoothingRate = 0.2f;

					FGeometryScriptUniformRemeshOptions UniformOpts;
					UniformOpts.TargetType = EGeometryScriptUniformRemeshTargetType::TriangleCount;
					UniformOpts.TargetTriangleCount = FMath::Max(100, TargetPolycount);

					UGeometryScriptLibrary_RemeshingFunctions::ApplyUniformRemesh(DynMesh, RemeshOpts, UniformOpts);
					RetopoMode = TEXT("uniform_remesh");
				}
				else if (DynMesh->GetTriangleCount() > TargetPolycount)
				{
					FGeometryScriptSimplifyMeshOptions SimpOpts;
					SimpOpts.Method = EGeometryScriptRemoveMeshSimplificationType::AttributeAware;
					SimpOpts.bAllowSeamCollapse = false; // Preserve PBR UV seams!
					SimpOpts.bAllowSeamSmoothing = false;

					UGeometryScriptLibrary_MeshSimplifyFunctions::ApplySimplifyToTriangleCount(
						DynMesh, FMath::Max(100, TargetPolycount), SimpOpts);
					RetopoMode = TEXT("attribute_aware_simplify");
				}
			}

			// 6. Compact IDs & recompute crisp split normals (45-deg crease threshold)
			UGeometryScriptLibrary_MeshRepairFunctions::CompactMesh(DynMesh);

			FGeometryScriptSplitNormalsOptions SplitOpts;
			SplitOpts.bSplitByOpeningAngle = true;
			SplitOpts.OpeningAngleDeg = 45.0f;
			FGeometryScriptCalculateNormalsOptions CalcOpts;
			CalcOpts.bAngleWeighted = true;
			CalcOpts.bAreaWeighted = true;
			UGeometryScriptLibrary_MeshNormalsFunctions::ComputeSplitNormals(DynMesh, SplitOpts, CalcOpts);

			// 7. Write cleaned LOD0 back to the StaticMesh (preserving section materials & UVs)
			FGeometryScriptCopyMeshToAssetOptions ToOpts;
			ToOpts.bEnableRecomputeNormals = false;
			ToOpts.bEnableRecomputeTangents = true;
			ToOpts.bEnableRemoveDegenerates = true;

			FGeometryScriptMeshWriteLOD WriteLOD;
			WriteLOD.bWriteHiResSource = false;
			WriteLOD.LODIndex = 0;

			EGeometryScriptOutcomePins WriteOutcome = EGeometryScriptOutcomePins::Failure;
			UGeometryScriptLibrary_StaticMeshFunctions::CopyMeshToStaticMesh(
				DynMesh, StaticMesh, ToOpts, WriteLOD, WriteOutcome, true);

			bCleanupApplied = (WriteOutcome == EGeometryScriptOutcomePins::Success);
		}
	}

	// 8. Auto-generate Unreal StaticMesh LOD chain via UStaticMeshEditorSubsystem
	int32 LodCount = StaticMesh->GetNumLODs();
	TArray<TSharedPtr<FJsonValue>> LodTriArray;
	if (SmSub)
	{
		const TArray<float> Percents = ParseLodPercents(LodTrianglePercents);
		FStaticMeshReductionOptions ReductionOpts;
		ReductionOpts.bAutoComputeLODScreenSize = true;
		for (int32 i = 0; i < Percents.Num(); ++i)
		{
			FStaticMeshReductionSettings Entry;
			Entry.PercentTriangles = Percents[i];
			Entry.ScreenSize = FMath::Pow(0.5f, static_cast<float>(i));
			ReductionOpts.ReductionSettings.Add(Entry);
		}
		const int32 AppliedLods = SmSub->SetLods(StaticMesh, ReductionOpts);
		if (AppliedLods > 0)
		{
			LodCount = AppliedLods;
		}
		else
		{
			LodCount = SmSub->GetLodCount(StaticMesh);
		}
	}

	// 9. Generate clean convex collision hulls for physics & NavMesh
	bool bCollisionGenerated = false;
	int32 ConvexHullCount = 0;
	if (bGenerateCollision && SmSub)
	{
		bCollisionGenerated = SmSub->SetConvexDecompositionCollisions(StaticMesh, 8, 16, 100000);
		if (UBodySetup* BS = StaticMesh->GetBodySetup())
		{
			ConvexHullCount = BS->AggGeom.ConvexElems.Num();
		}
	}

	StaticMesh->MarkPackageDirty();
	UEditorAssetLibrary::SaveLoadedAsset(StaticMesh, false);

	const int32 TrisAfter = GetStaticMeshLod0Triangles(StaticMesh);
	const int32 VertsAfter = SmSub ? SmSub->GetNumberVerts(StaticMesh, 0) : 0;

	if (const FStaticMeshRenderData* RD = StaticMesh->GetRenderData())
	{
		for (int32 i = 0; i < RD->LODResources.Num(); ++i)
		{
			LodTriArray.Add(MakeShared<FJsonValueNumber>(RD->LODResources[i].GetNumTriangles()));
		}
	}

	Report->SetBoolField(TEXT("ok"), true);
	Report->SetBoolField(TEXT("nanite_enabled"), StaticMesh->IsNaniteEnabled());
	Report->SetBoolField(TEXT("full_detail_lod0"), bFullLod0 || !StaticMesh->IsNaniteEnabled());
	Report->SetBoolField(TEXT("geometry_cleanup_applied"), bCleanupApplied);
	Report->SetStringField(TEXT("retopology_mode"), RetopoMode);
	Report->SetNumberField(TEXT("holes_filled"), NumFilledHoles);
	Report->SetNumberField(TEXT("holes_failed"), NumFailedHoles);
	Report->SetNumberField(TEXT("triangles_after"), TrisAfter);
	Report->SetNumberField(TEXT("vertices_after"), VertsAfter);
	Report->SetNumberField(TEXT("lod_count"), LodCount);
	Report->SetArrayField(TEXT("lod_triangles"), LodTriArray);
	Report->SetBoolField(TEXT("collision_generated"), bCollisionGenerated);
	Report->SetNumberField(TEXT("convex_hulls"), ConvexHullCount);
	return Report;
}

FString UInfHeartTripoToolset::TripoImportAndProcessMesh(
	const FString& SourceFilePath,
	const FString& AssetName,
	const FString& DestinationFolder,
	const FString& TextureDir,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision)
{
	if (!FPaths::FileExists(SourceFilePath))
	{
		return MakeErrorJson(FString::Printf(TEXT("Source 3D file does not exist: %s"), *SourceFilePath));
	}

	const FString CleanAssetName = SanitizeAssetName(
		AssetName.IsEmpty() ? FPaths::GetBaseFilename(SourceFilePath) : AssetName,
		TEXT("TripoAsset"));

	FString RootFolder = DestinationFolder.TrimStartAndEnd();
	if (RootFolder.IsEmpty())
	{
		RootFolder = TEXT("/Game/GeneratedAssets/Tripo");
	}
	if (!RootFolder.StartsWith(TEXT("/Game")))
	{
		RootFolder = TEXT("/Game/") + RootFolder.TrimChar(TEXT('/'));
	}
	while (RootFolder.EndsWith(TEXT("/")))
	{
		RootFolder.LeftChopInline(1);
	}

	const FString AssetFolder = RootFolder + TEXT("/") + CleanAssetName;
	UEditorAssetLibrary::MakeDirectory(AssetFolder);

	// Suppress the automatic OnAssetPostImport hook while our explicit pipeline imports & cleans it once
	FScopedSuppressTripoAutoHook SuppressGuard;

	UAssetImportTask* ImportTask = NewObject<UAssetImportTask>();
	ImportTask->Filename = FPaths::ConvertRelativePathToFull(SourceFilePath);
	ImportTask->DestinationPath = AssetFolder;
	ImportTask->DestinationName = CleanAssetName;
	ImportTask->bAutomated = true;
	ImportTask->bReplaceExisting = true;
	ImportTask->bReplaceExistingSettings = true;
	ImportTask->bSave = true;

	IAssetTools& AssetTools = FModuleManager::LoadModuleChecked<FAssetToolsModule>(TEXT("AssetTools")).Get();
	AssetTools.ImportAssetTasks({ ImportTask });

	TArray<UStaticMesh*> ImportedMeshes;
	TArray<UTexture2D*> ImportedTextures;
	TArray<TSharedPtr<FJsonValue>> AllImportedPaths;

	for (const FString& Path : ImportTask->ImportedObjectPaths)
	{
		AllImportedPaths.Add(MakeShared<FJsonValueString>(Path));
		if (UObject* Obj = StaticLoadObject(UObject::StaticClass(), nullptr, *Path))
		{
			if (UStaticMesh* SM = Cast<UStaticMesh>(Obj))
			{
				ImportedMeshes.AddUnique(SM);
			}
			else if (UTexture2D* Tex = Cast<UTexture2D>(Obj))
			{
				ImportedTextures.AddUnique(Tex);
			}
		}
	}

	// Fallback: Interchange sometimes populates AssetRegistry in AssetFolder even when ImportedObjectPaths only lists top package
	if (ImportedMeshes.Num() == 0)
	{
		IAssetRegistry& AssetRegistry = FModuleManager::LoadModuleChecked<FAssetRegistryModule>(TEXT("AssetRegistry")).Get();
		TArray<FAssetData> Assets;
		AssetRegistry.GetAssetsByPath(FName(*AssetFolder), Assets, true);
		for (const FAssetData& AD : Assets)
		{
			if (AD.AssetClassPath == UStaticMesh::StaticClass()->GetClassPathName())
			{
				if (UStaticMesh* SM = Cast<UStaticMesh>(AD.GetAsset()))
				{
					ImportedMeshes.AddUnique(SM);
				}
			}
			else if (AD.AssetClassPath == UTexture2D::StaticClass()->GetClassPathName())
			{
				if (UTexture2D* Tex = Cast<UTexture2D>(AD.GetAsset()))
				{
					ImportedTextures.AddUnique(Tex);
				}
			}
		}
	}

	if (ImportedMeshes.Num() == 0)
	{
		return MakeErrorJson(FString::Printf(TEXT("UE 5.9 Interchange imported '%s' into %s, but no StaticMesh asset was produced."), *SourceFilePath, *AssetFolder));
	}

	UStaticMesh* PrimaryMesh = ImportedMeshes[0];

	TSharedRef<FJsonObject> PbrReport = MakeShared<FJsonObject>();
	if (bAutoWirePbr)
	{
		PbrReport = AutoWirePbrMaterialIfNeeded(PrimaryMesh, CleanAssetName, AssetFolder, TextureDir, ImportedTextures);
	}
	else
	{
		PbrReport->SetStringField(TEXT("status"), TEXT("skipped"));
	}

	TArray<TSharedPtr<FJsonValue>> MeshReports;
	for (UStaticMesh* Mesh : ImportedMeshes)
	{
		TSharedRef<FJsonObject> Rep = RunMeshCleanupAndLodsOnAsset(
			Mesh, bRunGeometryCleanup, TargetPolycount, bUniformRemesh, LodTrianglePercents, bGenerateCollision);
		MeshReports.Add(MakeShared<FJsonValueObject>(Rep));
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetStringField(TEXT("asset_name"), CleanAssetName);
	Root->SetStringField(TEXT("content_folder"), AssetFolder);
	Root->SetStringField(TEXT("static_mesh_path"), PrimaryMesh->GetPathName());
	Root->SetStringField(TEXT("source_file"), SourceFilePath);
	Root->SetObjectField(TEXT("pbr_wiring"), PbrReport);
	Root->SetArrayField(TEXT("meshes_processed"), MeshReports);
	Root->SetArrayField(TEXT("imported_objects"), AllImportedPaths);

	if (MeshReports.Num() > 0 && MeshReports[0]->Type == EJson::Object)
	{
		const TSharedPtr<FJsonObject>& FirstRep = MeshReports[0]->AsObject();
		Root->SetNumberField(TEXT("triangles_before"), FirstRep->GetNumberField(TEXT("triangles_before")));
		Root->SetNumberField(TEXT("triangles_after"), FirstRep->GetNumberField(TEXT("triangles_after")));
		Root->SetNumberField(TEXT("lod_count"), FirstRep->GetNumberField(TEXT("lod_count")));
		Root->SetNumberField(TEXT("convex_hulls"), FirstRep->GetNumberField(TEXT("convex_hulls")));
	}

	UE_LOG(LogInfHeartUnreal, Display, TEXT("SLOPYDEV Tripo import + cleanup + LODs complete: %s"), *PrimaryMesh->GetPathName());
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartTripoToolset::ProcessStaticMeshCleanupAndLods(
	const FString& StaticMeshAssetPath,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision)
{
	UStaticMesh* Mesh = Cast<UStaticMesh>(StaticLoadObject(UStaticMesh::StaticClass(), nullptr, *StaticMeshAssetPath));
	if (!IsValid(Mesh))
	{
		// Try appending .AssetName if user passed package path "/Game/Foo/Bar"
		const FString ShortName = FPaths::GetBaseFilename(StaticMeshAssetPath);
		const FString FullPath = StaticMeshAssetPath + TEXT(".") + ShortName;
		Mesh = Cast<UStaticMesh>(StaticLoadObject(UStaticMesh::StaticClass(), nullptr, *FullPath));
	}
	if (!IsValid(Mesh))
	{
		return MakeErrorJson(FString::Printf(TEXT("Could not load StaticMesh at '%s'."), *StaticMeshAssetPath));
	}

	TSharedRef<FJsonObject> Rep = RunMeshCleanupAndLodsOnAsset(
		Mesh, bRunGeometryCleanup, TargetPolycount, bUniformRemesh, LodTrianglePercents, bGenerateCollision);
	return InfHeartHelpers::SerializeJsonObject(Rep);
}

namespace
{
	struct FTripoImportOptions
	{
		FString AssetName;
		FString DestinationFolder;
		bool bAutoWirePbr = true;
		bool bRunGeometryCleanup = true;
		int32 TargetPolycount = 0;
		bool bUniformRemesh = false;
		FString LodTrianglePercents;
		bool bGenerateCollision = true;
	};

	struct FTripoJob
	{
		FString JobId;
		FString RequestKey;
		FString AssetName;
		FString TaskId;
		FString Status = TEXT("queued");
		FString Stage = TEXT("Starting Tripo 3D job...");
		FString Error;
		int32 Progress = 0;
		FString StartedAt;
		FString UpdatedAt;
		bool bFinished = false;
		bool bSucceeded = false;
		/** Full import report. Set once when the job finishes and never changed afterwards. */
		TSharedPtr<FJsonObject> Result;
	};

	constexpr int32 MaxRememberedTripoJobs = 24;
	FCriticalSection GTripoJobsMutex;
	TMap<FString, FTripoJob> GTripoJobs;
	TArray<FString> GTripoJobOrder;

	TSharedRef<FJsonObject> TripoJobToJson(const FTripoJob& Job)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetBoolField(TEXT("ok"), Job.bFinished ? Job.bSucceeded : true);
		Obj->SetStringField(TEXT("jobId"), Job.JobId);
		Obj->SetStringField(TEXT("provider"), TEXT("tripo_cloud"));
		Obj->SetStringField(TEXT("assetName"), Job.AssetName);
		Obj->SetStringField(TEXT("task_id"), Job.TaskId);
		Obj->SetStringField(TEXT("status"), Job.Status);
		Obj->SetStringField(TEXT("stage"), Job.Stage);
		Obj->SetNumberField(TEXT("progress"), Job.Progress);
		Obj->SetBoolField(TEXT("finished"), Job.bFinished);
		Obj->SetStringField(TEXT("started_at"), Job.StartedAt);
		Obj->SetStringField(TEXT("updated_at"), Job.UpdatedAt);
		if (!Job.Error.IsEmpty())
		{
			Obj->SetStringField(TEXT("error"), Job.Error);
			if (!Job.TaskId.IsEmpty())
			{
				Obj->SetStringField(TEXT("resume_hint"), TEXT("Credits may already be spent. Call TripoDownloadAndImportTask with this task_id instead of generating again."));
			}
		}
		if (Job.Result.IsValid())
		{
			Obj->SetObjectField(TEXT("result"), Job.Result);
		}
		return Obj;
	}

	void UpdateTripoJob(const FString& JobId, TFunctionRef<void(FTripoJob&)> Change)
	{
		FScopeLock Lock(&GTripoJobsMutex);
		if (FTripoJob* Job = GTripoJobs.Find(JobId))
		{
			Change(*Job);
			Job->UpdatedAt = FDateTime::UtcNow().ToIso8601();
		}
	}

	void FailTripoJob(const FString& JobId, const FString& Error, const TCHAR* ToolName)
	{
		UpdateTripoJob(JobId, [&Error](FTripoJob& Job)
		{
			Job.Status = TEXT("failed");
			Job.Stage = TEXT("Tripo 3D job failed");
			Job.Error = Error;
			Job.bFinished = true;
		});
		FSlopyDevErrorLogger::LogError(
			TEXT("tripo"), Error, TEXT("tripo"), TEXT(""), TEXT(""), JobId, ToolName);
	}

	TSharedPtr<FJsonObject> ParseTripoJson(const FString& Json)
	{
		TSharedPtr<FJsonObject> Obj;
		TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(Json);
		return FJsonSerializer::Deserialize(Reader, Obj) ? Obj : nullptr;
	}

	/** Returns the error to report, or an empty string when the result has "ok": true. */
	FString GetTripoError(const TSharedPtr<FJsonObject>& Obj, const FString& RawJson)
	{
		bool bOk = false;
		if (Obj.IsValid() && Obj->TryGetBoolField(TEXT("ok"), bOk) && bOk)
		{
			return FString();
		}
		FString Error;
		if (Obj.IsValid())
		{
			Obj->TryGetStringField(TEXT("error"), Error);
		}
		return Error.IsEmpty() ? FString::Printf(TEXT("Unexpected Tripo result: %s"), *RawJson.Left(300)) : Error;
	}

	void ImportTripoJobResult(const FString& JobId, const FTripoImportOptions& Options, const TSharedRef<FJsonObject>& WorkerObj)
	{
		check(IsInGameThread());
		FString ModelPath, TextureDir, PreviewPath;
		WorkerObj->TryGetStringField(TEXT("model_path"), ModelPath);
		WorkerObj->TryGetStringField(TEXT("texture_dir"), TextureDir);
		WorkerObj->TryGetStringField(TEXT("preview_path"), PreviewPath);

		const FString ImportJson = UInfHeartTripoToolset::TripoImportAndProcessMesh(
			ModelPath, Options.AssetName, Options.DestinationFolder, TextureDir,
			Options.bAutoWirePbr, Options.bRunGeometryCleanup, Options.TargetPolycount,
			Options.bUniformRemesh, Options.LodTrianglePercents, Options.bGenerateCollision);

		const TSharedPtr<FJsonObject> ImportObj = ParseTripoJson(ImportJson);
		const FString Error = GetTripoError(ImportObj, ImportJson);
		if (!Error.IsEmpty())
		{
			FailTripoJob(JobId, Error, TEXT("TripoImportAndProcessMesh"));
			return;
		}

		ImportObj->SetStringField(TEXT("preview_path"), PreviewPath);
		double BalanceAfter = 0.0;
		if (WorkerObj->TryGetNumberField(TEXT("balance_after"), BalanceAfter))
		{
			ImportObj->SetNumberField(TEXT("balance_after"), BalanceAfter);
		}
		UpdateTripoJob(JobId, [&ImportObj](FTripoJob& Job)
		{
			Job.Status = TEXT("done");
			Job.Stage = TEXT("Imported into Unreal");
			Job.Progress = 100;
			Job.Result = ImportObj;
			Job.bFinished = true;
			Job.bSucceeded = true;
		});
	}

	/** Runs on a background thread: waits for Tripo, then hands the import to the game thread. */
	void RunTripoJob(const FString& JobId, const TArray<FString>& WorkerArgs, const FTripoImportOptions& Options)
	{
		const FString WorkerJson = UInfHeartTripoToolset::RunTripoWorkerCommand(
			WorkerArgs, FString(),
			[&JobId](const TSharedPtr<FJsonObject>& Event)
			{
				FString EventName;
				if (!Event.IsValid() || !Event->TryGetStringField(TEXT("event"), EventName) || EventName != TEXT("progress"))
				{
					return;
				}
				UpdateTripoJob(JobId, [&Event](FTripoJob& Job)
				{
					FString TaskId;
					double Progress = 0.0;
					Event->TryGetStringField(TEXT("status"), Job.Status);
					Event->TryGetStringField(TEXT("stage"), Job.Stage);
					if (Event->TryGetStringField(TEXT("task_id"), TaskId) && !TaskId.IsEmpty())
					{
						Job.TaskId = TaskId;
					}
					if (Event->TryGetNumberField(TEXT("progress"), Progress))
					{
						Job.Progress = FMath::Clamp(static_cast<int32>(Progress), 0, 99);
					}
				});
			});

		const TSharedPtr<FJsonObject> WorkerObj = ParseTripoJson(WorkerJson);
		const FString Error = GetTripoError(WorkerObj, WorkerJson);
		UpdateTripoJob(JobId, [&WorkerObj, &Error](FTripoJob& Job)
		{
			FString TaskId;
			if (WorkerObj.IsValid() && WorkerObj->TryGetStringField(TEXT("task_id"), TaskId) && !TaskId.IsEmpty())
			{
				Job.TaskId = TaskId;
			}
			if (Error.IsEmpty())
			{
				Job.Status = TEXT("importing");
				Job.Stage = TEXT("Importing to Unreal, wiring PBR, cleaning geometry & generating LODs...");
				Job.Progress = 97;
			}
		});
		if (!Error.IsEmpty())
		{
			FailTripoJob(JobId, Error, TEXT("TripoGenerate"));
			return;
		}

		// ExecuteOnGameThread rather than AsyncTask: Interchange pumps the task graph during import
		// and asserts on recursion when it is started from a task (see InfHeartDirect3DToolset.cpp).
		ExecuteOnGameThread(UE_SOURCE_LOCATION, [JobId, Options, Result = WorkerObj.ToSharedRef()]()
		{
			ImportTripoJobResult(JobId, Options, Result);
		});
	}

	/** Forgets the oldest finished jobs. Running jobs are always kept. Caller must hold GTripoJobsMutex. */
	void TrimFinishedTripoJobs()
	{
		for (int32 i = 0; i < GTripoJobOrder.Num() && GTripoJobOrder.Num() > MaxRememberedTripoJobs;)
		{
			if (GTripoJobs.FindChecked(GTripoJobOrder[i]).bFinished)
			{
				GTripoJobs.Remove(GTripoJobOrder[i]);
				GTripoJobOrder.RemoveAt(i);
			}
			else
			{
				++i;
			}
		}
	}

	FString LaunchTripoJob(const TArray<FString>& WorkerArgs, const FTripoImportOptions& Options)
	{
		const FString RequestKey = FString::Join(WorkerArgs, TEXT("\n")) + TEXT("\n") + Options.DestinationFolder;
		FTripoJob NewJob;
		{
			FScopeLock Lock(&GTripoJobsMutex);
			for (const TPair<FString, FTripoJob>& Pair : GTripoJobs)
			{
				if (!Pair.Value.bFinished && Pair.Value.RequestKey == RequestKey)
				{
					TSharedRef<FJsonObject> Existing = TripoJobToJson(Pair.Value);
					Existing->SetStringField(TEXT("message"), TEXT("An identical Tripo job is already running, so no new job was started and no extra credits were spent. Poll TripoCheckJobStatus with this jobId."));
					return InfHeartHelpers::SerializeJsonObject(Existing);
				}
			}

			NewJob.JobId = TEXT("tripo_") + FGuid::NewGuid().ToString(EGuidFormats::Digits).Left(10);
			NewJob.RequestKey = RequestKey;
			NewJob.AssetName = Options.AssetName;
			NewJob.StartedAt = FDateTime::UtcNow().ToIso8601();
			NewJob.UpdatedAt = NewJob.StartedAt;
			GTripoJobs.Add(NewJob.JobId, NewJob);
			GTripoJobOrder.Add(NewJob.JobId);
			TrimFinishedTripoJobs();
		}

		Async(EAsyncExecution::Thread, [JobId = NewJob.JobId, WorkerArgs, Options]()
		{
			RunTripoJob(JobId, WorkerArgs, Options);
		});

		TSharedRef<FJsonObject> Ack = TripoJobToJson(NewJob);
		Ack->SetStringField(TEXT("message"), TEXT("Tripo job started in the background and Unreal stays responsive. Poll TripoCheckJobStatus with this jobId until finished is true; the mesh is imported automatically. Do not start it again."));
		return InfHeartHelpers::SerializeJsonObject(Ack);
	}
}

FString UInfHeartTripoToolset::TripoCheckJobStatus(const FString& JobId)
{
	const FString CleanJobId = JobId.TrimStartAndEnd();
	FScopeLock Lock(&GTripoJobsMutex);
	if (!CleanJobId.IsEmpty())
	{
		const FTripoJob* Job = GTripoJobs.Find(CleanJobId);
		return Job
			? InfHeartHelpers::SerializeJsonObject(TripoJobToJson(*Job))
			: MakeErrorJson(FString::Printf(TEXT("Unknown Tripo jobId '%s'. Jobs are forgotten when Unreal restarts; resume with TripoDownloadAndImportTask and the task_id."), *CleanJobId));
	}

	TArray<TSharedPtr<FJsonValue>> Jobs;
	for (int32 i = GTripoJobOrder.Num() - 1; i >= 0; --i)
	{
		Jobs.Add(MakeShared<FJsonValueObject>(TripoJobToJson(GTripoJobs.FindChecked(GTripoJobOrder[i]))));
	}
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetNumberField(TEXT("count"), Jobs.Num());
	Root->SetArrayField(TEXT("jobs"), Jobs);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartTripoToolset::TripoTextTo3D(
	const FString& Prompt,
	const FString& AssetName,
	const FString& ModelVersion,
	const FString& Style,
	bool bPbr,
	const FString& TextureQuality,
	const FString& GeometryQuality,
	int32 FaceLimit,
	bool bQuad,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& Format)
{
	if (const FString Blocked = UInfHeartDirect3DToolset::GetTripoBlockedError(); !Blocked.IsEmpty())
	{
		return Blocked;
	}
	if (Prompt.TrimStartAndEnd().IsEmpty())
	{
		return MakeErrorJson(TEXT("Prompt cannot be empty."));
	}

	const FString ResolvedName = SanitizeAssetName(
		AssetName.IsEmpty() ? Prompt.Left(36) : AssetName,
		TEXT("TripoMesh"));
	const FString TempOutDir = FPaths::ConvertRelativePathToFull(
		FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Tripo")));
	IFileManager::Get().MakeDirectory(*TempOutDir, true);

	TArray<FString> Args = {
		TEXT("text-to-3d"),
		TEXT("--prompt"), Prompt,
		TEXT("--asset-name"), ResolvedName,
		TEXT("--out-dir"), TempOutDir,
		TEXT("--model-version"), ModelVersion.IsEmpty() ? TEXT("P2-20260801") : ModelVersion,
		TEXT("--pbr"), bPbr ? TEXT("true") : TEXT("false"),
		TEXT("--texture"), TEXT("true"),
		TEXT("--texture-quality"), TextureQuality.IsEmpty() ? TEXT("standard") : TextureQuality,
		TEXT("--geometry-quality"), GeometryQuality.IsEmpty() ? TEXT("standard") : GeometryQuality,
		TEXT("--face-limit"), FString::FromInt(FMath::Max(0, FaceLimit)),
		TEXT("--quad"), bQuad ? TEXT("true") : TEXT("false"),
		TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
	};
	if (!Style.TrimStartAndEnd().IsEmpty())
	{
		Args.Add(TEXT("--style"));
		Args.Add(Style.TrimStartAndEnd());
	}

	return LaunchTripoJob(Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		TargetPolycount, bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}

FString UInfHeartTripoToolset::TripoImageTo3D(
	const FString& ImagePath,
	const FString& AssetName,
	const FString& ModelVersion,
	const FString& Style,
	bool bPbr,
	const FString& TextureQuality,
	const FString& GeometryQuality,
	int32 FaceLimit,
	bool bQuad,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& Format)
{
	if (const FString Blocked = UInfHeartDirect3DToolset::GetTripoBlockedError(); !Blocked.IsEmpty())
	{
		return Blocked;
	}
	if (!FPaths::FileExists(ImagePath))
	{
		return MakeErrorJson(FString::Printf(TEXT("Source image file does not exist: %s"), *ImagePath));
	}

	const FString ResolvedName = SanitizeAssetName(
		AssetName.IsEmpty() ? FPaths::GetBaseFilename(ImagePath) : AssetName,
		TEXT("TripoImageMesh"));
	const FString TempOutDir = FPaths::ConvertRelativePathToFull(
		FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Tripo")));
	IFileManager::Get().MakeDirectory(*TempOutDir, true);

	TArray<FString> Args = {
		TEXT("image-to-3d"),
		TEXT("--image"), FPaths::ConvertRelativePathToFull(ImagePath),
		TEXT("--asset-name"), ResolvedName,
		TEXT("--out-dir"), TempOutDir,
		TEXT("--model-version"), ModelVersion.IsEmpty() ? TEXT("P2-20260801") : ModelVersion,
		TEXT("--pbr"), bPbr ? TEXT("true") : TEXT("false"),
		TEXT("--texture"), TEXT("true"),
		TEXT("--texture-quality"), TextureQuality.IsEmpty() ? TEXT("standard") : TextureQuality,
		TEXT("--geometry-quality"), GeometryQuality.IsEmpty() ? TEXT("standard") : GeometryQuality,
		TEXT("--face-limit"), FString::FromInt(FMath::Max(0, FaceLimit)),
		TEXT("--quad"), bQuad ? TEXT("true") : TEXT("false"),
		TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
	};
	if (!Style.TrimStartAndEnd().IsEmpty())
	{
		Args.Add(TEXT("--style"));
		Args.Add(Style.TrimStartAndEnd());
	}

	return LaunchTripoJob(Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		TargetPolycount, bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}

FString UInfHeartTripoToolset::TripoDownloadAndImportTask(
	const FString& TaskId,
	const FString& AssetName,
	const FString& DestinationFolder,
	bool bAutoWirePbr,
	bool bRunGeometryCleanup,
	int32 TargetPolycount,
	bool bUniformRemesh,
	const FString& LodTrianglePercents,
	bool bGenerateCollision,
	const FString& Format)
{
	const FString CleanTaskId = TaskId.TrimStartAndEnd();
	if (CleanTaskId.IsEmpty())
	{
		return MakeErrorJson(TEXT("TaskId cannot be empty."));
	}

	const FString ResolvedName = SanitizeAssetName(
		AssetName.IsEmpty() ? FString::Printf(TEXT("Tripo_%s"), *CleanTaskId.Left(8)) : AssetName,
		TEXT("TripoTaskMesh"));
	const FString TempOutDir = FPaths::ConvertRelativePathToFull(
		FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("SlopyDev"), TEXT("Tripo")));
	IFileManager::Get().MakeDirectory(*TempOutDir, true);

	TArray<FString> Args = {
		TEXT("download-task"),
		TEXT("--task-id"), CleanTaskId,
		TEXT("--asset-name"), ResolvedName,
		TEXT("--out-dir"), TempOutDir,
		TEXT("--format"), Format.IsEmpty() ? TEXT("glb") : Format,
	};

	return LaunchTripoJob(Args, {
		ResolvedName, DestinationFolder, bAutoWirePbr, bRunGeometryCleanup,
		TargetPolycount, bUniformRemesh, LodTrianglePercents, bGenerateCollision });
}

void UInfHeartTripoToolset::RegisterAutoPostImportHook()
{
	if (GTripoPostImportDelegateHandle.IsValid() || !GEditor)
	{
		return;
	}
	if (UImportSubsystem* ImportSub = GEditor->GetEditorSubsystem<UImportSubsystem>())
	{
		GTripoPostImportDelegateHandle = ImportSub->OnAssetPostImport.AddLambda([](UFactory* /*InFactory*/, UObject* InCreatedObject)
		{
			if (GTripoSuppressAutoHookDepth > 0 || !IsValid(InCreatedObject))
			{
				return;
			}
			UStaticMesh* Mesh = Cast<UStaticMesh>(InCreatedObject);
			if (!Mesh)
			{
				return;
			}
			const FString ObjPath = Mesh->GetPathName();
			const bool bIsTripo = ObjPath.StartsWith(TripoAutoHookFolderPrefix);
			const bool bIsDirect3D = ObjPath.StartsWith(Direct3DAutoHookFolderPrefix);
			if (!bIsTripo && !bIsDirect3D)
			{
				return;
			}

			// Defer to next editor tick so Interchange/FBX finishes finalizing asset build & textures first
			TWeakObjectPtr<UStaticMesh> WeakMesh(Mesh);
			FTSTicker::GetCoreTicker().AddTicker(FTickerDelegate::CreateLambda([WeakMesh, bIsDirect3D](float) -> bool
			{
				if (UStaticMesh* LiveMesh = WeakMesh.Get())
				{
					// Direct3D sculpts often arrive at 2M-16M faces; auto-decimate high-poly sculpts to 25k tris while preserving UVs
					const int32 RawTris = GetStaticMeshLod0Triangles(LiveMesh);
					const int32 TargetBudget = (bIsDirect3D && RawTris > 50000) ? 25000 : 0;
					UE_LOG(LogInfHeartUnreal, Display, TEXT("SLOPYDEV Post-Import Hook auto-cleaning & building LODs for %s (rawTris=%d, budget=%d)"), *LiveMesh->GetPathName(), RawTris, TargetBudget);
					UInfHeartTripoToolset::RunMeshCleanupAndLodsOnAsset(
						LiveMesh, true, TargetBudget, false, TEXT("1.0,0.5,0.25,0.1"), true);
				}
				return false; // One-shot
			}), 0.25f);
		});
		UE_LOG(LogInfHeartUnreal, Display, TEXT("Registered SLOPYDEV automatic post-import cleanup & LOD hook for %s and %s"), TripoAutoHookFolderPrefix, Direct3DAutoHookFolderPrefix);
	}
}

void UInfHeartTripoToolset::UnregisterAutoPostImportHook()
{
	if (!GTripoPostImportDelegateHandle.IsValid())
	{
		return;
	}
	if (GEditor)
	{
		if (UImportSubsystem* ImportSub = GEditor->GetEditorSubsystem<UImportSubsystem>())
		{
			ImportSub->OnAssetPostImport.Remove(GTripoPostImportDelegateHandle);
		}
	}
	GTripoPostImportDelegateHandle.Reset();
}
