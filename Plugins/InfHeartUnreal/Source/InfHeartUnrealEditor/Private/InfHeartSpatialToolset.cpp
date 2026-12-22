#include "InfHeartSpatialToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartDiagnosticsCapture.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/Blueprint.h"
#include "Engine/Selection.h"
#include "Engine/Light.h"
#include "EngineUtils.h"
#include "LevelEditorViewport.h"
#include "CollisionQueryParams.h"
#include "Engine/OverlapResult.h"
#include "Components/PrimitiveComponent.h"
#include "Components/StaticMeshComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "PhysicsEngine/BodySetup.h"
#include "GameFramework/PlayerStart.h"
#include "GameFramework/Pawn.h"
#include "GameFramework/WorldSettings.h"
#include "UObject/UObjectIterator.h"
#include "Misc/EngineVersion.h"
#include "Misc/App.h"
#include "ToolsetRegistry/RaiseScriptError.h"

FString UInfHeartSpatialToolset::GetSceneSnapshot()
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("engine_version"), FEngineVersion::Current().ToString());
	Root->SetStringField(TEXT("project_name"), FApp::GetProjectName());
	Root->SetStringField(TEXT("map_name"), World->GetMapName());
	Root->SetStringField(TEXT("world_path"), World->GetPathName());
	Root->SetBoolField(TEXT("pie_running"), GEditor && GEditor->PlayWorld != nullptr);

	int32 TotalActors = 0;
	int32 LightCount = 0;
	TMap<FString, int32> ClassCounts;
	TSet<FString> Folders;

	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Actor = *It;
		if (!IsValid(Actor))
		{
			continue;
		}
		++TotalActors;
		const FString ClassName = Actor->GetClass()->GetName();
		ClassCounts.FindOrAdd(ClassName)++;
		if (Actor->IsA<ALight>())
		{
			++LightCount;
		}
		const FName Folder = Actor->GetFolderPath();
		if (!Folder.IsNone())
		{
			Folders.Add(Folder.ToString());
		}
	}

	Root->SetNumberField(TEXT("actor_count"), TotalActors);
	Root->SetNumberField(TEXT("light_count"), LightCount);

	// Top 12 actor classes by count
	ClassCounts.ValueSort([](int32 A, int32 B) { return A > B; });
	TSharedRef<FJsonObject> TopClasses = MakeShared<FJsonObject>();
	int32 ShownClasses = 0;
	for (const TPair<FString, int32>& Pair : ClassCounts)
	{
		if (ShownClasses++ >= 12) break;
		TopClasses->SetNumberField(Pair.Key, Pair.Value);
	}
	Root->SetObjectField(TEXT("top_classes"), TopClasses);

	// Outliner folders (up to 30)
	TArray<FString> SortedFolders = Folders.Array();
	SortedFolders.Sort();
	TArray<TSharedPtr<FJsonValue>> FolderArr;
	for (int32 i = 0; i < FMath::Min(30, SortedFolders.Num()); ++i)
	{
		FolderArr.Add(MakeShared<FJsonValueString>(SortedFolders[i]));
	}
	Root->SetArrayField(TEXT("folders"), FolderArr);

	// Selected actors (up to 20)
	TArray<TSharedPtr<FJsonValue>> SelectedArr;
	if (GEditor && GEditor->GetSelectedActors())
	{
		for (FSelectionIterator It(*GEditor->GetSelectedActors()); It && SelectedArr.Num() < 20; ++It)
		{
			if (AActor* Selected = Cast<AActor>(*It))
			{
				SelectedArr.Add(MakeShared<FJsonValueObject>(InfHeartHelpers::BuildActorSummaryJson(Selected)));
			}
		}
	}
	Root->SetArrayField(TEXT("selected_actors"), SelectedArr);

	// Active viewport camera
	if (GCurrentLevelEditingViewportClient)
	{
		TSharedRef<FJsonObject> CamObj = MakeShared<FJsonObject>();
		CamObj->SetObjectField(TEXT("location"), InfHeartHelpers::VectorToJson(GCurrentLevelEditingViewportClient->GetViewLocation()));
		CamObj->SetObjectField(TEXT("rotation"), InfHeartHelpers::RotatorToJson(GCurrentLevelEditingViewportClient->GetViewRotation()));
		CamObj->SetNumberField(TEXT("fov"), GCurrentLevelEditingViewportClient->ViewFOV);
		Root->SetObjectField(TEXT("active_camera"), CamObj);
	}

	// Diagnostics summary
	int32 ErrCount = 0, WarnCount = 0;
	FInfHeartDiagnosticsCapture::Get().GetCounts(ErrCount, WarnCount);
	TSharedRef<FJsonObject> DiagObj = MakeShared<FJsonObject>();
	DiagObj->SetNumberField(TEXT("log_errors"), ErrCount);
	DiagObj->SetNumberField(TEXT("log_warnings"), WarnCount);
	Root->SetObjectField(TEXT("diagnostics"), DiagObj);

	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartSpatialToolset::ScanSceneSemantic(
	const FString& Query,
	const FString& ClassFilter,
	const FString& FolderFilter,
	const FString& TagFilter,
	bool bSelectedOnly,
	int32 MaxResults)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	const int32 ClampedMax = FMath::Clamp(MaxResults, 1, 200);
	TSet<AActor*> SelectedSet;
	if (bSelectedOnly && GEditor && GEditor->GetSelectedActors())
	{
		for (FSelectionIterator It(*GEditor->GetSelectedActors()); It; ++It)
		{
			if (AActor* Sel = Cast<AActor>(*It))
			{
				SelectedSet.Add(Sel);
			}
		}
	}

	struct FScoredActor
	{
		AActor* Actor = nullptr;
		int32 Score = 0;
		FString MatchReason;
	};

	TArray<FScoredActor> Matches;
	int32 TotalScanned = 0;

	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Actor = *It;
		if (!IsValid(Actor))
		{
			continue;
		}
		if (bSelectedOnly && !SelectedSet.Contains(Actor))
		{
			continue;
		}
		++TotalScanned;

		const FString Label = Actor->GetActorLabel();
		const FString Name = Actor->GetName();
		const FString ClassName = Actor->GetClass()->GetName();
		const FString Folder = Actor->GetFolderPath().ToString();

		if (!ClassFilter.IsEmpty() && !ClassName.Contains(ClassFilter, ESearchCase::IgnoreCase))
		{
			continue;
		}
		if (!FolderFilter.IsEmpty() && !Folder.Contains(FolderFilter, ESearchCase::IgnoreCase))
		{
			continue;
		}
		if (!TagFilter.IsEmpty() && !Actor->ActorHasTag(FName(*TagFilter)))
		{
			continue;
		}

		int32 Score = 0;
		FString Reason;

		if (Query.IsEmpty())
		{
			Score = 10;
			Reason = TEXT("filter_match");
		}
		else
		{
			if (Label.Equals(Query, ESearchCase::IgnoreCase))
			{
				Score += 100;
				Reason = TEXT("exact_label");
			}
			else if (Label.Contains(Query, ESearchCase::IgnoreCase))
			{
				Score += 60;
				Reason = TEXT("label");
			}
			if (Name.Contains(Query, ESearchCase::IgnoreCase))
			{
				Score += 40;
				if (Reason.IsEmpty()) Reason = TEXT("name");
			}
			if (ClassName.Contains(Query, ESearchCase::IgnoreCase))
			{
				Score += 35;
				if (Reason.IsEmpty()) Reason = TEXT("class");
			}
			if (Folder.Contains(Query, ESearchCase::IgnoreCase))
			{
				Score += 25;
				if (Reason.IsEmpty()) Reason = TEXT("folder");
			}
			for (const FName& Tag : Actor->Tags)
			{
				if (Tag.ToString().Contains(Query, ESearchCase::IgnoreCase))
				{
					Score += 45;
					if (Reason.IsEmpty()) Reason = TEXT("tag");
					break;
				}
			}

			// Inspect components, meshes, materials
			TInlineComponentArray<UActorComponent*> Components;
			Actor->GetComponents(Components);
			for (UActorComponent* Comp : Components)
			{
				if (!IsValid(Comp)) continue;
				if (Comp->GetName().Contains(Query, ESearchCase::IgnoreCase) ||
					Comp->GetClass()->GetName().Contains(Query, ESearchCase::IgnoreCase))
				{
					Score += 20;
					if (Reason.IsEmpty()) Reason = TEXT("component");
				}
				if (UStaticMeshComponent* SMC = Cast<UStaticMeshComponent>(Comp))
				{
					if (SMC->GetStaticMesh() && SMC->GetStaticMesh()->GetPathName().Contains(Query, ESearchCase::IgnoreCase))
					{
						Score += 30;
						if (Reason.IsEmpty()) Reason = TEXT("static_mesh");
					}
					for (int32 m = 0; m < SMC->GetNumMaterials(); ++m)
					{
						if (UMaterialInterface* Mat = SMC->GetMaterial(m))
						{
							if (Mat->GetPathName().Contains(Query, ESearchCase::IgnoreCase))
							{
								Score += 25;
								if (Reason.IsEmpty()) Reason = TEXT("material");
								break;
							}
						}
					}
				}
				else if (USkeletalMeshComponent* SkMC = Cast<USkeletalMeshComponent>(Comp))
				{
					if (SkMC->GetSkeletalMeshAsset() && SkMC->GetSkeletalMeshAsset()->GetPathName().Contains(Query, ESearchCase::IgnoreCase))
					{
						Score += 30;
						if (Reason.IsEmpty()) Reason = TEXT("skeletal_mesh");
					}
				}
			}
		}

		if (Score > 0)
		{
			Matches.Add({ Actor, Score, Reason });
		}
	}

	Matches.Sort([](const FScoredActor& A, const FScoredActor& B)
	{
		if (A.Score != B.Score) return A.Score > B.Score;
		return A.Actor->GetActorLabel() < B.Actor->GetActorLabel();
	});

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetNumberField(TEXT("scanned_actors"), TotalScanned);
	Root->SetNumberField(TEXT("total_matches"), Matches.Num());

	TArray<TSharedPtr<FJsonValue>> ResultsArr;
	const int32 OutCount = FMath::Min(ClampedMax, Matches.Num());
	for (int32 i = 0; i < OutCount; ++i)
	{
		TSharedRef<FJsonObject> Entry = InfHeartHelpers::BuildActorSummaryJson(Matches[i].Actor);
		Entry->SetNumberField(TEXT("score"), Matches[i].Score);
		Entry->SetStringField(TEXT("match_reason"), Matches[i].MatchReason);
		ResultsArr.Add(MakeShared<FJsonValueObject>(Entry));
	}
	Root->SetArrayField(TEXT("matches"), ResultsArr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartSpatialToolset::GetActorRelations(const FString& ActorLabelOrPath, int32 Depth)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorLabelOrPath);
	if (!Target)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Actor not found: %s"), *ActorLabelOrPath));
		return TEXT("{}");
	}

	const int32 ClampedDepth = FMath::Clamp(Depth, 1, 3);
	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetObjectField(TEXT("actor"), InfHeartHelpers::BuildActorSummaryJson(Target));

	// Blueprint source if BP-generated
	if (UBlueprint* BP = Cast<UBlueprint>(Target->GetClass()->ClassGeneratedBy))
	{
		Root->SetStringField(TEXT("blueprint_asset"), BP->GetPathName());
	}

	// Parent chain
	TArray<TSharedPtr<FJsonValue>> ParentChain;
	AActor* CurParent = Target->GetAttachParentActor();
	int32 Step = 0;
	while (IsValid(CurParent) && Step++ < ClampedDepth)
	{
		ParentChain.Add(MakeShared<FJsonValueString>(CurParent->GetActorLabel()));
		CurParent = CurParent->GetAttachParentActor();
	}
	Root->SetArrayField(TEXT("parent_chain"), ParentChain);

	// Attached children (BFS up to Depth)
	TArray<TSharedPtr<FJsonValue>> ChildrenArr;
	TArray<TPair<AActor*, int32>> Queue;
	Queue.Add({ Target, 0 });
	TSet<AActor*> Visited;
	Visited.Add(Target);
	while (Queue.Num() > 0 && ChildrenArr.Num() < 80)
	{
		auto Current = Queue[0];
		Queue.RemoveAt(0);
		if (Current.Value >= ClampedDepth) continue;

		TArray<AActor*> DirectChildren;
		Current.Key->GetAttachedActors(DirectChildren);
		for (AActor* Child : DirectChildren)
		{
			if (!IsValid(Child) || Visited.Contains(Child)) continue;
			Visited.Add(Child);
			TSharedRef<FJsonObject> CObj = MakeShared<FJsonObject>();
			CObj->SetStringField(TEXT("label"), Child->GetActorLabel());
			CObj->SetStringField(TEXT("class"), Child->GetClass()->GetName());
			CObj->SetNumberField(TEXT("depth"), Current.Value + 1);
			ChildrenArr.Add(MakeShared<FJsonValueObject>(CObj));
			Queue.Add({ Child, Current.Value + 1 });
		}
	}
	Root->SetArrayField(TEXT("attached_children"), ChildrenArr);

	// Components & assets
	TArray<TSharedPtr<FJsonValue>> CompArr;
	TSet<FString> ReferencedAssets;
	TInlineComponentArray<UActorComponent*> Components;
	Target->GetComponents(Components);
	for (UActorComponent* Comp : Components)
	{
		if (!IsValid(Comp)) continue;
		TSharedRef<FJsonObject> CObj = MakeShared<FJsonObject>();
		CObj->SetStringField(TEXT("name"), Comp->GetName());
		CObj->SetStringField(TEXT("class"), Comp->GetClass()->GetName());
		if (UStaticMeshComponent* SMC = Cast<UStaticMeshComponent>(Comp))
		{
			if (SMC->GetStaticMesh())
			{
				const FString Path = SMC->GetStaticMesh()->GetPathName();
				CObj->SetStringField(TEXT("static_mesh"), Path);
				ReferencedAssets.Add(Path);
			}
			for (int32 i = 0; i < SMC->GetNumMaterials(); ++i)
			{
				if (UMaterialInterface* Mat = SMC->GetMaterial(i))
				{
					ReferencedAssets.Add(Mat->GetPathName());
				}
			}
		}
		else if (USkeletalMeshComponent* SkMC = Cast<USkeletalMeshComponent>(Comp))
		{
			if (SkMC->GetSkeletalMeshAsset())
			{
				const FString Path = SkMC->GetSkeletalMeshAsset()->GetPathName();
				CObj->SetStringField(TEXT("skeletal_mesh"), Path);
				ReferencedAssets.Add(Path);
			}
		}
		CompArr.Add(MakeShared<FJsonValueObject>(CObj));
	}
	Root->SetArrayField(TEXT("components"), CompArr);

	TArray<TSharedPtr<FJsonValue>> AssetsArr;
	for (const FString& Asset : ReferencedAssets)
	{
		AssetsArr.Add(MakeShared<FJsonValueString>(Asset));
	}
	Root->SetArrayField(TEXT("referenced_assets"), AssetsArr);

	// Same-folder siblings (up to 20)
	TArray<TSharedPtr<FJsonValue>> SiblingsArr;
	const FName Folder = Target->GetFolderPath();
	if (!Folder.IsNone())
	{
		for (TActorIterator<AActor> It(World); It && SiblingsArr.Num() < 20; ++It)
		{
			AActor* Other = *It;
			if (IsValid(Other) && Other != Target && Other->GetFolderPath() == Folder)
			{
				SiblingsArr.Add(MakeShared<FJsonValueString>(Other->GetActorLabel()));
			}
		}
	}
	Root->SetArrayField(TEXT("same_folder_siblings"), SiblingsArr);

	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartSpatialToolset::NavigateToActor(
	const FString& ActorLabelOrPath,
	float DistanceMultiplier,
	float PitchDegrees,
	float YawOffsetDegrees,
	bool bSelectActor)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorLabelOrPath);
	if (!Target)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Actor not found: %s"), *ActorLabelOrPath));
		return TEXT("{}");
	}

	if (bSelectActor && GEditor)
	{
		GEditor->SelectNone(false, true, false);
		GEditor->SelectActor(Target, true, true, true);
	}

	const FBox Bounds = InfHeartHelpers::GetActorWorldBounds(Target);
	const FVector Center = Bounds.GetCenter();
	const float Radius = FMath::Max(50.0f, static_cast<float>(Bounds.GetExtent().Size()));
	const float Dist = Radius * FMath::Clamp(DistanceMultiplier, 0.8f, 12.0f);

	const float ActorYaw = Target->GetActorRotation().Yaw;
	const float OrbitYaw = ActorYaw + YawOffsetDegrees;
	const FRotator CamRot(FMath::Clamp(PitchDegrees, -85.0f, 85.0f), OrbitYaw, 0.0f);
	const FVector CamLoc = Center - CamRot.Vector() * Dist;

	FLevelEditorViewportClient* VP = GCurrentLevelEditingViewportClient;
	if (!VP && GEditor)
	{
		for (FLevelEditorViewportClient* Client : GEditor->GetLevelViewportClients())
		{
			if (Client && Client->IsPerspective())
			{
				VP = Client;
				break;
			}
		}
	}

	if (VP)
	{
		VP->SetViewLocation(CamLoc);
		VP->SetViewRotation(CamRot);
		VP->Invalidate();
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetStringField(TEXT("actor"), Target->GetActorLabel());
	Root->SetBoolField(TEXT("viewport_moved"), VP != nullptr);
	Root->SetObjectField(TEXT("camera_location"), InfHeartHelpers::VectorToJson(CamLoc));
	Root->SetObjectField(TEXT("camera_rotation"), InfHeartHelpers::RotatorToJson(CamRot));
	Root->SetObjectField(TEXT("target_center"), InfHeartHelpers::VectorToJson(Center));
	Root->SetNumberField(TEXT("framing_distance_cm"), Dist);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartSpatialToolset::SetViewportCameraPose(FVector Location, FRotator Rotation, float FOVDegrees)
{
	FLevelEditorViewportClient* VP = GCurrentLevelEditingViewportClient;
	if (!VP && GEditor)
	{
		for (FLevelEditorViewportClient* Client : GEditor->GetLevelViewportClients())
		{
			if (Client && Client->IsPerspective())
			{
				VP = Client;
				break;
			}
		}
	}

	if (!VP)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active perspective Level Editor viewport found."));
		return TEXT("{}");
	}

	VP->SetViewLocation(Location);
	VP->SetViewRotation(Rotation);
	VP->ViewFOV = FMath::Clamp(FOVDegrees, 10.0f, 150.0f);
	VP->Invalidate();

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetObjectField(TEXT("location"), InfHeartHelpers::VectorToJson(Location));
	Root->SetObjectField(TEXT("rotation"), InfHeartHelpers::RotatorToJson(Rotation));
	Root->SetNumberField(TEXT("fov"), VP->ViewFOV);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartSpatialToolset::VerifySceneContract(const FString& ContractJson)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	// Parse either {"checks":[...]} or raw [...]
	TArray<TSharedPtr<FJsonValue>> Checks;
	TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(ContractJson);
	TSharedPtr<FJsonValue> ParsedVal;
	if (!FJsonSerializer::Deserialize(Reader, ParsedVal) || !ParsedVal.IsValid())
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("Invalid ContractJson: failed to parse JSON."));
		return TEXT("{}");
	}

	if (ParsedVal->Type == EJson::Array)
	{
		Checks = ParsedVal->AsArray();
	}
	else if (ParsedVal->Type == EJson::Object && ParsedVal->AsObject()->HasTypedField<EJson::Array>(TEXT("checks")))
	{
		Checks = ParsedVal->AsObject()->GetArrayField(TEXT("checks"));
	}
	else
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("ContractJson must be a JSON array or an object with a 'checks' array."));
		return TEXT("{}");
	}

	int32 PassedCount = 0;
	int32 FailedCount = 0;
	TArray<TSharedPtr<FJsonValue>> ResultsArr;

	for (int32 Idx = 0; Idx < FMath::Min(64, Checks.Num()); ++Idx)
	{
		TSharedPtr<FJsonObject> CheckObj = Checks[Idx]->AsObject();
		TSharedRef<FJsonObject> ResObj = MakeShared<FJsonObject>();
		ResObj->SetNumberField(TEXT("index"), Idx);

		if (!CheckObj.IsValid())
		{
			ResObj->SetBoolField(TEXT("passed"), false);
			ResObj->SetStringField(TEXT("detail"), TEXT("Check entry is not a JSON object."));
			++FailedCount;
			ResultsArr.Add(MakeShared<FJsonValueObject>(ResObj));
			continue;
		}

		FString Type;
		CheckObj->TryGetStringField(TEXT("type"), Type);
		ResObj->SetStringField(TEXT("type"), Type);

		FString ActorIdent;
		CheckObj->TryGetStringField(TEXT("actor"), ActorIdent);
		if (!ActorIdent.IsEmpty())
		{
			ResObj->SetStringField(TEXT("actor"), ActorIdent);
		}

		bool bPassed = false;
		FString Detail;

		if (Type == TEXT("actor_exists"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			bPassed = (A != nullptr);
			Detail = bPassed ? FString::Printf(TEXT("Found %s (%s)"), *A->GetActorLabel(), *A->GetClass()->GetName())
			                 : FString::Printf(TEXT("Actor '%s' not found."), *ActorIdent);
		}
		else if (Type == TEXT("actor_count"))
		{
			FString ClassF, FolderF;
			CheckObj->TryGetStringField(TEXT("class"), ClassF);
			CheckObj->TryGetStringField(TEXT("folder"), FolderF);
			int32 Count = 0;
			for (TActorIterator<AActor> It(World); It; ++It)
			{
				if (!IsValid(*It)) continue;
				if (!ClassF.IsEmpty() && !It->GetClass()->GetName().Contains(ClassF, ESearchCase::IgnoreCase)) continue;
				if (!FolderF.IsEmpty() && !It->GetFolderPath().ToString().Contains(FolderF, ESearchCase::IgnoreCase)) continue;
				++Count;
			}
			double MinC = 0, MaxC = 1e9;
			CheckObj->TryGetNumberField(TEXT("min"), MinC);
			CheckObj->TryGetNumberField(TEXT("max"), MaxC);
			bPassed = (Count >= static_cast<int32>(MinC) && Count <= static_cast<int32>(MaxC));
			ResObj->SetNumberField(TEXT("actual_count"), Count);
			Detail = FString::Printf(TEXT("Count=%d (expected [%d, %d])"), Count, static_cast<int32>(MinC), static_cast<int32>(MaxC));
		}
		else if (Type == TEXT("actor_transform"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				double TolCm = 5.0;
				CheckObj->TryGetNumberField(TEXT("tolerance_cm"), TolCm);
				FVector ExpectedLoc;
				if (CheckObj->HasTypedField<EJson::Object>(TEXT("location")) &&
					InfHeartHelpers::JsonToVector(CheckObj->GetObjectField(TEXT("location")), ExpectedLoc))
				{
					const double Dist = FVector::Dist(A->GetActorLocation(), ExpectedLoc);
					bPassed = (Dist <= TolCm);
					ResObj->SetNumberField(TEXT("distance_error_cm"), Dist);
					Detail = FString::Printf(TEXT("Location delta %.2f cm (tol %.2f cm)"), Dist, TolCm);
				}
				else
				{
					Detail = TEXT("Missing 'location' {x,y,z} in actor_transform check.");
				}
			}
		}
		else if (Type == TEXT("actor_bounds_size"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				const FVector Size = InfHeartHelpers::GetActorWorldBounds(A).GetSize();
				ResObj->SetObjectField(TEXT("actual_size"), InfHeartHelpers::VectorToJson(Size));
				bPassed = true;
				FVector MinSize, MaxSize;
				if (CheckObj->HasTypedField<EJson::Object>(TEXT("min_size")) &&
					InfHeartHelpers::JsonToVector(CheckObj->GetObjectField(TEXT("min_size")), MinSize))
				{
					if (Size.X < MinSize.X || Size.Y < MinSize.Y || Size.Z < MinSize.Z) bPassed = false;
				}
				if (CheckObj->HasTypedField<EJson::Object>(TEXT("max_size")) &&
					InfHeartHelpers::JsonToVector(CheckObj->GetObjectField(TEXT("max_size")), MaxSize))
				{
					if (Size.X > MaxSize.X || Size.Y > MaxSize.Y || Size.Z > MaxSize.Z) bPassed = false;
				}
				Detail = FString::Printf(TEXT("Bounds size (%.1f, %.1f, %.1f) cm"), Size.X, Size.Y, Size.Z);
			}
		}
		else if (Type == TEXT("ground_contact"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				double MaxGap = 3.0;
				double MaxPen = 5.0;
				CheckObj->TryGetNumberField(TEXT("max_gap_cm"), MaxGap);
				CheckObj->TryGetNumberField(TEXT("max_penetration_cm"), MaxPen);

				const FBox Bounds = InfHeartHelpers::GetActorWorldBounds(A);
				const FVector Center = Bounds.GetCenter();
				const double BottomZ = Bounds.Min.Z;
				const double TopZ = Bounds.Max.Z;

				FCollisionQueryParams Params(SCENE_QUERY_STAT(InfHeartGroundContact), true);
				Params.AddIgnoredActor(A);

				// Trace from top-to-bottom + below to detect BOTH floating and sinking!
				const FVector TraceStart(Center.X, Center.Y, TopZ + 50.0);
				const FVector TraceEnd(Center.X, Center.Y, BottomZ - 2000.0);

				TArray<FHitResult> Hits;
				World->LineTraceMultiByChannel(Hits, TraceStart, TraceEnd, ECC_Visibility, Params);

				bool bFoundSurface = false;
				double BestSignedDelta = 0.0; // positive = floating above ground, negative = sunk below ground
				FString HitActorName;

				for (const FHitResult& Hit : Hits)
				{
					if (!Hit.GetActor() || Hit.GetActor() == A) continue;
					// Ignore ceilings above the actor's midpoint
					if (Hit.ImpactPoint.Z > Center.Z) continue;
					const double SignedDelta = BottomZ - Hit.ImpactPoint.Z;
					if (!bFoundSurface || FMath::Abs(SignedDelta) < FMath::Abs(BestSignedDelta))
					{
						bFoundSurface = true;
						BestSignedDelta = SignedDelta;
						HitActorName = Hit.GetActor()->GetActorLabel();
					}
				}

				if (!bFoundSurface)
				{
					bPassed = false;
					Detail = TEXT("No ground surface hit within 20m below actor (actor is over void).");
				}
				else
				{
					ResObj->SetStringField(TEXT("ground_actor"), HitActorName);
					ResObj->SetNumberField(TEXT("signed_delta_cm"), BestSignedDelta);
					if (BestSignedDelta > MaxGap)
					{
						bPassed = false;
						Detail = FString::Printf(TEXT("FLOATING %.2f cm above '%s' (max allowed %.2f cm)."), BestSignedDelta, *HitActorName, MaxGap);
					}
					else if (BestSignedDelta < -MaxPen)
					{
						bPassed = false;
						Detail = FString::Printf(TEXT("SUNK %.2f cm into '%s' (max allowed %.2f cm)."), -BestSignedDelta, *HitActorName, MaxPen);
					}
					else
					{
						bPassed = true;
						Detail = FString::Printf(TEXT("Grounded on '%s' (delta %.2f cm)."), *HitActorName, BestSignedDelta);
					}
				}
			}
		}
		else if (Type == TEXT("no_overlap"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				TSet<FString> IgnoreSet;
				if (CheckObj->HasTypedField<EJson::Array>(TEXT("ignore_actors")))
				{
					for (const TSharedPtr<FJsonValue>& Val : CheckObj->GetArrayField(TEXT("ignore_actors")))
					{
						IgnoreSet.Add(Val->AsString());
					}
				}

				// Shrink bounds slightly (2cm margin) so touching surfaces don't false-positive as interpenetration
				const FBox RawBounds = InfHeartHelpers::GetActorWorldBounds(A);
				const FVector ShrunkExtent = (RawBounds.GetExtent() - FVector(2.0)).ComponentMax(FVector(1.0));
				FCollisionQueryParams Params(SCENE_QUERY_STAT(InfHeartNoOverlap), false);
				Params.AddIgnoredActor(A);

				TArray<FOverlapResult> Overlaps;
				World->OverlapMultiByChannel(
					Overlaps,
					RawBounds.GetCenter(),
					FQuat::Identity,
					ECC_WorldStatic,
					FCollisionShape::MakeBox(ShrunkExtent),
					Params);

				TSet<FString> HitNames;
				for (const FOverlapResult& Ov : Overlaps)
				{
					AActor* Other = Ov.GetActor();
					if (!IsValid(Other) || Other == A || Other->IsAttachedTo(A) || A->IsAttachedTo(Other)) continue;
					const FString OtherLabel = Other->GetActorLabel();
					if (IgnoreSet.Contains(OtherLabel) || IgnoreSet.Contains(Other->GetName())) continue;
					HitNames.Add(OtherLabel);
				}

				bPassed = (HitNames.Num() == 0);
				TArray<TSharedPtr<FJsonValue>> HitArr;
				for (const FString& N : HitNames) HitArr.Add(MakeShared<FJsonValueString>(N));
				ResObj->SetArrayField(TEXT("overlapping_actors"), HitArr);
				Detail = bPassed ? TEXT("No interpenetrating world geometry detected.")
				                 : FString::Printf(TEXT("Overlaps %d actor(s)."), HitNames.Num());
			}
		}
		else if (Type == TEXT("material_assigned"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			FString MatQuery;
			CheckObj->TryGetStringField(TEXT("material_contains"), MatQuery);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				TInlineComponentArray<UMeshComponent*> MeshComps;
				A->GetComponents(MeshComps);
				FString MatchedMat;
				for (UMeshComponent* MC : MeshComps)
				{
					for (int32 i = 0; i < MC->GetNumMaterials(); ++i)
					{
						if (UMaterialInterface* Mat = MC->GetMaterial(i))
						{
							if (MatQuery.IsEmpty() || Mat->GetPathName().Contains(MatQuery, ESearchCase::IgnoreCase))
							{
								bPassed = true;
								MatchedMat = Mat->GetPathName();
								break;
							}
						}
					}
					if (bPassed) break;
				}
				Detail = bPassed ? FString::Printf(TEXT("Material matched: %s"), *MatchedMat)
				                 : FString::Printf(TEXT("No material matching '%s' assigned."), *MatQuery);
			}
		}
		else if (Type == TEXT("component_present"))
		{
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			FString CompClass;
			CheckObj->TryGetStringField(TEXT("component_class"), CompClass);
			if (!A)
			{
				Detail = TEXT("Actor not found.");
			}
			else
			{
				TInlineComponentArray<UActorComponent*> Comps;
				A->GetComponents(Comps);
				for (UActorComponent* C : Comps)
				{
					if (IsValid(C) && C->GetClass()->GetName().Contains(CompClass, ESearchCase::IgnoreCase))
					{
						bPassed = true;
						Detail = FString::Printf(TEXT("Found component %s (%s)"), *C->GetName(), *C->GetClass()->GetName());
						break;
					}
				}
				if (!bPassed) Detail = FString::Printf(TEXT("No component matching '%s' found."), *CompClass);
			}
		}
		else if (Type == TEXT("blueprint_compiled"))
		{
			FString BPPath;
			CheckObj->TryGetStringField(TEXT("blueprint_path"), BPPath);
			UBlueprint* BP = LoadObject<UBlueprint>(nullptr, *BPPath);
			if (!BP)
			{
				Detail = FString::Printf(TEXT("Blueprint not found at '%s'."), *BPPath);
			}
			else
			{
				bPassed = (BP->Status == BS_UpToDate || BP->Status == BS_UpToDateWithWarnings);
				Detail = FString::Printf(TEXT("Blueprint status=%d (UpToDate=%d, Error=%d)"),
					static_cast<int32>(BP->Status), static_cast<int32>(BS_UpToDate), static_cast<int32>(BS_Error));
			}
		}
		else if (Type == TEXT("no_recent_log_errors"))
		{
			FString CatF;
			CheckObj->TryGetStringField(TEXT("category"), CatF);
			TArray<FInfHeartLogEntry> Errs = FInfHeartDiagnosticsCapture::Get().GetRecentEntries(TEXT("Error"), CatF, 10);
			bPassed = (Errs.Num() == 0);
			ResObj->SetNumberField(TEXT("error_count"), Errs.Num());
			Detail = bPassed ? TEXT("Zero recent log errors.")
			                 : FString::Printf(TEXT("%d recent error(s); latest: %s"), Errs.Num(), *Errs.Last().Message);
		}
		else
		{
			Detail = FString::Printf(TEXT("Unknown check type '%s'."), *Type);
		}

		ResObj->SetBoolField(TEXT("passed"), bPassed);
		ResObj->SetStringField(TEXT("detail"), Detail);
		if (bPassed) ++PassedCount; else ++FailedCount;
		ResultsArr.Add(MakeShared<FJsonValueObject>(ResObj));
	}

	TSharedRef<FJsonObject> OutRoot = MakeShared<FJsonObject>();
	OutRoot->SetBoolField(TEXT("all_passed"), FailedCount == 0 && PassedCount > 0);
	OutRoot->SetNumberField(TEXT("passed_count"), PassedCount);
	OutRoot->SetNumberField(TEXT("failed_count"), FailedCount);
	OutRoot->SetArrayField(TEXT("results"), ResultsArr);
	return InfHeartHelpers::SerializeJsonObject(OutRoot);
}

FString UInfHeartSpatialToolset::AuditLevelCollisionsAndPlayability(
	bool bCheckFloatingActors,
	float FloatThresholdCm,
	float SinkThresholdCm,
	int32 MaxActorsToScan)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	const int32 ScanCap = FMath::Clamp(MaxActorsToScan, 20, 2000);
	TArray<TSharedPtr<FJsonValue>> IssuesArr;
	TMap<FString, int32> CountsByType;
	int32 ScannedActors = 0;
	int32 PlayerStartCount = 0;
	int32 NavMeshBoundsCount = 0;
	int32 PawnCount = 0;

	auto AddIssue = [&IssuesArr, &CountsByType](
		const FString& Severity,
		const FString& Type,
		const FString& ActorLabel,
		const FString& Detail,
		const FString& FixHint)
	{
		CountsByType.FindOrAdd(Type)++;
		if (IssuesArr.Num() >= 120)
		{
			return;
		}
		TSharedRef<FJsonObject> Item = MakeShared<FJsonObject>();
		Item->SetStringField(TEXT("severity"), Severity);
		Item->SetStringField(TEXT("type"), Type);
		if (!ActorLabel.IsEmpty()) Item->SetStringField(TEXT("actor"), ActorLabel);
		Item->SetStringField(TEXT("detail"), Detail);
		if (!FixHint.IsEmpty()) Item->SetStringField(TEXT("fix_hint"), FixHint);
		IssuesArr.Add(MakeShared<FJsonValueObject>(Item));
	};

	auto IsNonSolidUtilityActor = [](const AActor* Actor) -> bool
	{
		const FString Cls = Actor->GetClass()->GetName().ToLower();
		const FString Lbl = Actor->GetActorLabel().ToLower();
		return Cls.Contains(TEXT("sky")) || Cls.Contains(TEXT("fog")) || Cls.Contains(TEXT("cloud"))
			|| Cls.Contains(TEXT("light")) || Cls.Contains(TEXT("camera")) || Cls.Contains(TEXT("volume"))
			|| Cls.Contains(TEXT("trigger")) || Cls.Contains(TEXT("decal")) || Cls.Contains(TEXT("niagara"))
			|| Cls.Contains(TEXT("particle")) || Cls.Contains(TEXT("sound")) || Cls.Contains(TEXT("audio"))
			|| Cls.Contains(TEXT("foliage")) || Cls.Contains(TEXT("worldsettings")) || Cls.Contains(TEXT("brush"))
			|| Lbl.Contains(TEXT("skysphere")) || Lbl.Contains(TEXT("sky_sphere")) || Lbl.Contains(TEXT("backdrop"));
	};

	for (TActorIterator<AActor> It(World); It; ++It)
	{
		AActor* Actor = *It;
		if (!IsValid(Actor)) continue;

		if (Actor->IsA<APlayerStart>())
		{
			++PlayerStartCount;
			const FVector StartLoc = Actor->GetActorLocation();
			FCollisionQueryParams QParams(SCENE_QUERY_STAT(SlopyDevPlayerStart), false, Actor);

			// 1. Check if PlayerStart capsule overlaps blocking geometry (spawn trap!)
			const FCollisionShape Capsule = FCollisionShape::MakeCapsule(34.0f, 88.0f);
			if (World->OverlapAnyTestByChannel(StartLoc, FQuat::Identity, ECC_Pawn, Capsule, QParams))
			{
				AddIssue(TEXT("error"), TEXT("blocked_player_start"), Actor->GetActorLabel(),
					FString::Printf(TEXT("PlayerStart at (%.0f, %.0f, %.0f) overlaps blocking geometry — player will get stuck or fail to spawn."), StartLoc.X, StartLoc.Y, StartLoc.Z),
					TEXT("Raise PlayerStart above floor clearance (+95 cm Z) and clear overlapping geometry."));
			}

			// 2. Check if there is solid floor underneath PlayerStart (void fall trap!)
			FHitResult GroundHit;
			const bool bHitGround = World->LineTraceSingleByChannel(
				GroundHit, StartLoc + FVector(0, 0, 50.0f), StartLoc - FVector(0, 0, 1500.0f), ECC_Visibility, QParams);
			if (!bHitGround)
			{
				AddIssue(TEXT("error"), TEXT("floating_player_start"), Actor->GetActorLabel(),
					TEXT("No solid floor detected within 15m below PlayerStart — player will fall into the void on Play."),
					TEXT("Place a colliding floor/ground surface beneath PlayerStart or move PlayerStart onto walkable ground."));
			}
			continue;
		}

		if (Actor->GetClass()->GetName().Contains(TEXT("NavMeshBoundsVolume")))
		{
			++NavMeshBoundsCount;
			continue;
		}
		if (Actor->IsA<APawn>())
		{
			++PawnCount;
		}

		if (ScannedActors >= ScanCap || IsNonSolidUtilityActor(Actor))
		{
			continue;
		}

		TInlineComponentArray<UStaticMeshComponent*> MeshComps;
		Actor->GetComponents(MeshComps);
		if (MeshComps.Num() == 0)
		{
			continue;
		}
		++ScannedActors;

		const FString Label = Actor->GetActorLabel();
		const FVector Scale = Actor->GetActorScale3D();
		if (Scale.X < 0.0f || Scale.Y < 0.0f || Scale.Z < 0.0f)
		{
			AddIssue(TEXT("warning"), TEXT("negative_collision_scale"), Label,
				FString::Printf(TEXT("Negative actor scale (%.2f, %.2f, %.2f) can invert or break Chaos collision normals."), Scale.X, Scale.Y, Scale.Z),
				TEXT("Keep scale positive and mirror via rotation or mesh asset instead."));
		}

		bool bAnyCollidingMesh = false;
		for (UStaticMeshComponent* SMC : MeshComps)
		{
			if (!IsValid(SMC) || !SMC->IsVisible()) continue;
			UStaticMesh* SM = SMC->GetStaticMesh();
			if (!SM) continue;

			const FVector CompExtent = SMC->Bounds.BoxExtent;
			const float MaxExt = CompExtent.GetMax();
			const ECollisionEnabled::Type CollMode = SMC->GetCollisionEnabled();

			// Missing material check
			const int32 NumMats = SMC->GetNumMaterials();
			for (int32 m = 0; m < NumMats; ++m)
			{
				if (SMC->GetMaterial(m) == nullptr)
				{
					AddIssue(TEXT("warning"), TEXT("missing_material"), Label,
						FString::Printf(TEXT("Component '%s' slot %d has a null material (renders checkerboard)."), *SMC->GetName(), m),
						TEXT("Assign a valid Material or MaterialInstance to the slot."));
					break;
				}
			}

			// Check for solid-sized props/floors accidentally set to NoCollision
			if (CollMode == ECollisionEnabled::NoCollision)
			{
				if (MaxExt >= 35.0f)
				{
					AddIssue(TEXT("warning"), TEXT("disabled_collision"), Label,
						FString::Printf(TEXT("Large visible StaticMesh '%s' (extent %.0fx%.0fx%.0f cm) is set to NoCollision."),
							*SM->GetName(), CompExtent.X * 2.0f, CompExtent.Y * 2.0f, CompExtent.Z * 2.0f),
						TEXT("Set CollisionProfileName='BlockAll' or CollisionEnabled='QueryAndPhysics' if players should collide with it."));
				}
				continue;
			}

			bAnyCollidingMesh = true;
			UBodySetup* BS = SM->GetBodySetup();
			const bool bUseComplexAsSimple = (BS && BS->CollisionTraceFlag == CTF_UseComplexAsSimple);
			const int32 SimplePrims = BS ? BS->AggGeom.GetElementCount() : 0;
			if (!BS || (SimplePrims == 0 && !bUseComplexAsSimple))
			{
				AddIssue(TEXT("error"), TEXT("missing_mesh_collision"), Label,
					FString::Printf(TEXT("StaticMesh asset '%s' has 0 simple collision shapes and is not ComplexAsSimple — players/physics pass right through it!"),
						*SM->GetPathName()),
					TEXT("Run ProcessStaticMeshCleanupAndLods(..., bGenerateCollision=true) or generate convex/box collision on the StaticMesh asset."));
			}
		}

		// Floating / sunk grounding audit for placed props (skip large floors/walls/ground planes)
		if (bCheckFloatingActors && bAnyCollidingMesh && !Actor->GetAttachParentActor())
		{
			FVector Origin, Extent;
			Actor->GetActorBounds(true, Origin, Extent);
			const FString LowLbl = Label.ToLower();
			const bool bLooksLikeFloorOrTerrain = LowLbl.Contains(TEXT("floor")) || LowLbl.Contains(TEXT("ground"))
				|| LowLbl.Contains(TEXT("terrain")) || LowLbl.Contains(TEXT("wall")) || LowLbl.Contains(TEXT("ceiling"))
				|| LowLbl.Contains(TEXT("road")) || LowLbl.Contains(TEXT("platform")) || LowLbl.Contains(TEXT("base"))
				|| (Extent.X > 400.0f && Extent.Y > 400.0f);

			if (!bLooksLikeFloorOrTerrain && Extent.Z > 4.0f && Extent.Z < 500.0f)
			{
				const float BottomZ = Origin.Z - Extent.Z;
				FCollisionQueryParams GParams(SCENE_QUERY_STAT(SlopyDevGroundAudit), false, Actor);
				FHitResult Hit;
				const FVector TraceStart(Origin.X, Origin.Y, Origin.Z + Extent.Z * 0.25f);
				const FVector TraceEnd(Origin.X, Origin.Y, BottomZ - 600.0f);
				if (World->LineTraceSingleByChannel(Hit, TraceStart, TraceEnd, ECC_Visibility, GParams))
				{
					const float Gap = BottomZ - Hit.ImpactPoint.Z;
					if (Gap > FloatThresholdCm)
					{
						AddIssue(TEXT("warning"), TEXT("floating_actor"), Label,
							FString::Printf(TEXT("Floating %.1f cm above '%s'."), Gap, Hit.GetActor() ? *Hit.GetActor()->GetActorLabel() : TEXT("surface")),
							TEXT("Snap actor to ground via InfHeartBatchEditToolset (op='snap_to_ground')."));
					}
					else if (Gap < -SinkThresholdCm)
					{
						AddIssue(TEXT("warning"), TEXT("sunk_actor"), Label,
							FString::Printf(TEXT("Sunk %.1f cm into '%s'."), -Gap, Hit.GetActor() ? *Hit.GetActor()->GetActorLabel() : TEXT("surface")),
							TEXT("Snap actor bottom to ground via InfHeartBatchEditToolset (op='snap_to_ground')."));
					}
				}
			}
		}
	}

	if (PlayerStartCount == 0)
	{
		AddIssue(TEXT("error"), TEXT("missing_player_start"), TEXT(""),
			TEXT("No APlayerStart actor found in level — PIE will spawn at origin (0,0,0) which may be inside geometry or in the void."),
			TEXT("Spawn a PlayerStart actor on walkable ground at least +95 cm above the floor surface."));
	}

	if (PawnCount > 0 && NavMeshBoundsCount == 0)
	{
		AddIssue(TEXT("warning"), TEXT("missing_navmesh_bounds"), TEXT(""),
			FString::Printf(TEXT("Found %d Pawn/Character actor(s) in level but 0 NavMeshBoundsVolume — AI MoveTo/pathfinding will not work."), PawnCount),
			TEXT("Add a NavMeshBoundsVolume covering the playable area and rebuild navigation."));
	}

	// Blueprint compile error check
	int32 BpErrors = 0;
	for (TObjectIterator<UBlueprint> It; It; ++It)
	{
		UBlueprint* BP = *It;
		if (!IsValid(BP) || !BP->GetOutermost()->GetName().StartsWith(TEXT("/Game/"))) continue;
		if (BP->Status == BS_Error)
		{
			++BpErrors;
			AddIssue(TEXT("error"), TEXT("blueprint_compile_error"), BP->GetName(),
				FString::Printf(TEXT("Blueprint '%s' has compile errors (Status=BS_Error)."), *BP->GetPathName()),
				TEXT("Inspect Blueprint via BlueprintDslToolset and fix compile errors before PIE."));
		}
	}

	// Recent runtime Output Log error count (excluding Fab boot noise)
	const TArray<FInfHeartLogEntry> RecentErrs = FInfHeartDiagnosticsCapture::Get().GetRecentEntries(TEXT("Error"), TEXT(""), 20);
	int32 RealLogErrors = 0;
	for (const FInfHeartLogEntry& E : RecentErrs)
	{
		if (E.Category.Contains(TEXT("Fab"), ESearchCase::IgnoreCase) || E.Message.Contains(TEXT("EOS_InvalidAuth")))
		{
			continue;
		}
		++RealLogErrors;
	}
	if (RealLogErrors > 0)
	{
		AddIssue(TEXT("error"), TEXT("runtime_log_errors"), TEXT(""),
			FString::Printf(TEXT("%d non-Fab runtime/editor error(s) in Output Log."), RealLogErrors),
			TEXT("Call GetRecentLogs('Error') and resolve runtime/Accessed None errors."));
	}

	int32 ErrorCount = 0, WarningCount = 0;
	for (const TSharedPtr<FJsonValue>& V : IssuesArr)
	{
		FString Sev;
		if (V->AsObject()->TryGetStringField(TEXT("severity"), Sev) && Sev == TEXT("error")) ++ErrorCount;
		else ++WarningCount;
	}

	TSharedRef<FJsonObject> CountsObj = MakeShared<FJsonObject>();
	for (const auto& Pair : CountsByType)
	{
		CountsObj->SetNumberField(Pair.Key, Pair.Value);
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetBoolField(TEXT("playable_clean"), ErrorCount == 0 && WarningCount == 0);
	Root->SetBoolField(TEXT("zero_blocking_errors"), ErrorCount == 0);
	Root->SetStringField(TEXT("map_name"), World->GetMapName());
	Root->SetNumberField(TEXT("scanned_mesh_actors"), ScannedActors);
	Root->SetNumberField(TEXT("player_starts"), PlayerStartCount);
	Root->SetNumberField(TEXT("navmesh_volumes"), NavMeshBoundsCount);
	Root->SetNumberField(TEXT("error_count"), ErrorCount);
	Root->SetNumberField(TEXT("warning_count"), WarningCount);
	Root->SetObjectField(TEXT("issue_counts"), CountsObj);
	Root->SetArrayField(TEXT("issues"), IssuesArr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}
