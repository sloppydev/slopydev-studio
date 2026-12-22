#include "InfHeartBatchEditToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/Blueprint.h"
#include "Engine/StaticMesh.h"
#include "Engine/StaticMeshActor.h"
#include "Components/StaticMeshComponent.h"
#include "Components/LightComponent.h"
#include "Components/PointLightComponent.h"
#include "Components/SpotLightComponent.h"
#include "Materials/MaterialInterface.h"
#include "ScopedTransaction.h"
#include "CollisionQueryParams.h"
#include "Misc/SecureHash.h"
#include "ToolsetRegistry/RaiseScriptError.h"

namespace
{
	bool ParseOpsArray(const FString& JsonStr, TArray<TSharedPtr<FJsonValue>>& OutOps, FString& OutError)
	{
		TSharedRef<TJsonReader<>> Reader = TJsonReaderFactory<>::Create(JsonStr);
		TSharedPtr<FJsonValue> RootVal;
		if (!FJsonSerializer::Deserialize(Reader, RootVal) || !RootVal.IsValid())
		{
			OutError = TEXT("Failed to parse OperationsJson.");
			return false;
		}
		if (RootVal->Type == EJson::Array)
		{
			OutOps = RootVal->AsArray();
		}
		else if (RootVal->Type == EJson::Object && RootVal->AsObject()->HasTypedField<EJson::Array>(TEXT("ops")))
		{
			OutOps = RootVal->AsObject()->GetArrayField(TEXT("ops"));
		}
		else
		{
			OutError = TEXT("OperationsJson must be a JSON array or {\"ops\":[...]}.");
			return false;
		}
		if (OutOps.Num() == 0 || OutOps.Num() > 64)
		{
			OutError = FString::Printf(TEXT("Operation count must be 1..64 (got %d)."), OutOps.Num());
			return false;
		}
		return true;
	}

	FString ComputeStateFingerprint(UWorld* World, const TArray<TSharedPtr<FJsonValue>>& Ops)
	{
		FString Canonical = World ? World->GetPathName() : TEXT("no_world");
		TSet<FString> ActorKeys;

		for (const TSharedPtr<FJsonValue>& Val : Ops)
		{
			TSharedPtr<FJsonObject> Obj = Val->AsObject();
			if (!Obj.IsValid()) continue;
			FString S;
			if (Obj->TryGetStringField(TEXT("actor"), S)) ActorKeys.Add(S);
			if (Obj->TryGetStringField(TEXT("parent"), S)) ActorKeys.Add(S);
			if (Obj->TryGetStringField(TEXT("target"), S)) ActorKeys.Add(S);
			if (Obj->TryGetStringField(TEXT("reference"), S)) ActorKeys.Add(S);
			if (Obj->HasTypedField<EJson::Array>(TEXT("actors")))
			{
				for (const TSharedPtr<FJsonValue>& AV : Obj->GetArrayField(TEXT("actors")))
				{
					ActorKeys.Add(AV->AsString());
				}
			}
		}

		TArray<FString> SortedKeys = ActorKeys.Array();
		SortedKeys.Sort();
		for (const FString& Key : SortedKeys)
		{
			Canonical += TEXT("|") + Key + TEXT("=");
			if (AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, Key))
			{
				const FVector L = A->GetActorLocation();
				const FRotator R = A->GetActorRotation();
				const FVector S = A->GetActorScale3D();
				Canonical += FString::Printf(TEXT("%s:%.2f,%.2f,%.2f:%.2f,%.2f,%.2f:%.2f,%.2f,%.2f:%s"),
					*A->GetPathName(), L.X, L.Y, L.Z, R.Pitch, R.Yaw, R.Roll, S.X, S.Y, S.Z, *A->GetFolderPath().ToString());
			}
			else
			{
				Canonical += TEXT("MISSING");
			}
		}

		FTCHARToUTF8 Utf8(*Canonical);
		FSHAHash Hash;
		FSHA1::HashBuffer(Utf8.Get(), Utf8.Length(), Hash.Hash);
		return Hash.ToString();
	}

	int32 AxisStringToIndex(const FString& Axis)
	{
		if (Axis.Equals(TEXT("y"), ESearchCase::IgnoreCase)) return 1;
		if (Axis.Equals(TEXT("z"), ESearchCase::IgnoreCase)) return 2;
		return 0;
	}
}

FString UInfHeartBatchEditToolset::PreviewBatchSceneChanges(const FString& OperationsJson)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	TArray<TSharedPtr<FJsonValue>> Ops;
	FString ParseErr;
	if (!ParseOpsArray(OperationsJson, Ops, ParseErr))
	{
		UE::ToolsetRegistry::RaiseScriptError(ParseErr);
		return TEXT("{}");
	}

	const FString Fingerprint = ComputeStateFingerprint(World, Ops);
	TArray<TSharedPtr<FJsonValue>> Validations;
	int32 ErrorCount = 0;

	for (int32 i = 0; i < Ops.Num(); ++i)
	{
		TSharedPtr<FJsonObject> OpObj = Ops[i]->AsObject();
		TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
		Entry->SetNumberField(TEXT("index"), i);
		if (!OpObj.IsValid())
		{
			Entry->SetBoolField(TEXT("valid"), false);
			Entry->SetStringField(TEXT("error"), TEXT("Operation is not a JSON object."));
			++ErrorCount;
			Validations.Add(MakeShared<FJsonValueObject>(Entry));
			continue;
		}

		FString OpType;
		OpObj->TryGetStringField(TEXT("op"), OpType);
		Entry->SetStringField(TEXT("op"), OpType);

		bool bValid = true;
		FString Msg = TEXT("Ready");

		if (OpType == TEXT("spawn_asset"))
		{
			FString AssetPath;
			OpObj->TryGetStringField(TEXT("asset_path"), AssetPath);
			if (AssetPath.IsEmpty())
			{
				bValid = false;
				Msg = TEXT("Missing asset_path.");
			}
			else if (!StaticLoadObject(UObject::StaticClass(), nullptr, *AssetPath))
			{
				bValid = false;
				Msg = FString::Printf(TEXT("Asset/Class not found: %s"), *AssetPath);
			}
		}
		else if (OpType == TEXT("align_actors") || OpType == TEXT("distribute_actors"))
		{
			if (!OpObj->HasTypedField<EJson::Array>(TEXT("actors")))
			{
				bValid = false;
				Msg = TEXT("Missing 'actors' array.");
			}
			else
			{
				int32 Missing = 0;
				for (const TSharedPtr<FJsonValue>& V : OpObj->GetArrayField(TEXT("actors")))
				{
					if (!InfHeartHelpers::FindActorByLabelOrPath(World, V->AsString())) ++Missing;
				}
				if (Missing > 0)
				{
					bValid = false;
					Msg = FString::Printf(TEXT("%d actor(s) in list not found."), Missing);
				}
			}
		}
		else
		{
			FString ActorIdent;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target)
			{
				bValid = false;
				Msg = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			}
			else
			{
				Entry->SetStringField(TEXT("resolved_actor"), Target->GetActorLabel());
			}
		}

		Entry->SetBoolField(TEXT("valid"), bValid);
		Entry->SetStringField(TEXT("detail"), Msg);
		if (!bValid) ++ErrorCount;
		Validations.Add(MakeShared<FJsonValueObject>(Entry));
	}

	TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
	Out->SetBoolField(TEXT("can_apply"), ErrorCount == 0);
	Out->SetNumberField(TEXT("op_count"), Ops.Num());
	Out->SetNumberField(TEXT("error_count"), ErrorCount);
	Out->SetStringField(TEXT("fingerprint"), Fingerprint);
	Out->SetArrayField(TEXT("validations"), Validations);
	return InfHeartHelpers::SerializeJsonObject(Out);
}

FString UInfHeartBatchEditToolset::ApplyBatchSceneChanges(
	const FString& OperationsJson,
	const FString& ExpectedFingerprint,
	const FString& TransactionLabel)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	TArray<TSharedPtr<FJsonValue>> Ops;
	FString ParseErr;
	if (!ParseOpsArray(OperationsJson, Ops, ParseErr))
	{
		UE::ToolsetRegistry::RaiseScriptError(ParseErr);
		return TEXT("{}");
	}

	const FString CurrentFingerprint = ComputeStateFingerprint(World, Ops);
	if (!ExpectedFingerprint.IsEmpty() && !ExpectedFingerprint.Equals(CurrentFingerprint, ESearchCase::IgnoreCase))
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(
			TEXT("Stale scene state detected! Expected fingerprint %s, live state is %s. Re-run PreviewBatchSceneChanges."),
			*ExpectedFingerprint, *CurrentFingerprint));
		return TEXT("{}");
	}

	FScopedTransaction Transaction(FText::FromString(
		TransactionLabel.IsEmpty() ? TEXT("InfHeartOS Batch Scene Changes") : TransactionLabel));

	int32 AppliedCount = 0;
	int32 FailedCount = 0;
	TArray<TSharedPtr<FJsonValue>> Results;

	for (int32 i = 0; i < Ops.Num(); ++i)
	{
		TSharedPtr<FJsonObject> OpObj = Ops[i]->AsObject();
		TSharedRef<FJsonObject> Res = MakeShared<FJsonObject>();
		Res->SetNumberField(TEXT("index"), i);

		if (!OpObj.IsValid())
		{
			Res->SetBoolField(TEXT("ok"), false);
			Res->SetStringField(TEXT("detail"), TEXT("Invalid JSON op entry."));
			++FailedCount;
			Results.Add(MakeShared<FJsonValueObject>(Res));
			continue;
		}

		FString OpType;
		OpObj->TryGetStringField(TEXT("op"), OpType);
		Res->SetStringField(TEXT("op"), OpType);

		bool bOk = false;
		FString Detail;

		if (OpType == TEXT("transform"))
		{
			FString ActorIdent;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target)
			{
				Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			}
			else
			{
				Target->Modify();
				bool bDelta = false;
				OpObj->TryGetBoolField(TEXT("delta"), bDelta);

				FVector Loc = Target->GetActorLocation();
				FRotator Rot = Target->GetActorRotation();
				FVector Scale = Target->GetActorScale3D();

				FVector V;
				FRotator R;
				if (OpObj->HasTypedField<EJson::Object>(TEXT("location")) && InfHeartHelpers::JsonToVector(OpObj->GetObjectField(TEXT("location")), V))
				{
					Loc = bDelta ? (Loc + V) : V;
				}
				if (OpObj->HasTypedField<EJson::Object>(TEXT("rotation")) && InfHeartHelpers::JsonToRotator(OpObj->GetObjectField(TEXT("rotation")), R))
				{
					Rot = bDelta ? (Rot + R) : R;
				}
				if (OpObj->HasTypedField<EJson::Object>(TEXT("scale")) && InfHeartHelpers::JsonToVector(OpObj->GetObjectField(TEXT("scale")), V))
				{
					Scale = bDelta ? (Scale * V) : V;
				}

				Target->SetActorLocationAndRotation(Loc, Rot);
				Target->SetActorScale3D(Scale);
				Target->PostEditMove(true);
				bOk = true;
				Detail = FString::Printf(TEXT("Transformed '%s'."), *Target->GetActorLabel());
			}
		}
		else if (OpType == TEXT("snap_to_ground"))
		{
			FString ActorIdent;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target)
			{
				Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			}
			else
			{
				bool bAlignNormal = false;
				double ZOffset = 0.0;
				OpObj->TryGetBoolField(TEXT("align_normal"), bAlignNormal);
				OpObj->TryGetNumberField(TEXT("z_offset_cm"), ZOffset);

				const FBox Bounds = InfHeartHelpers::GetActorWorldBounds(Target);
				const FVector Center = Bounds.GetCenter();
				const double PivotToBottom = Target->GetActorLocation().Z - Bounds.Min.Z;

				FCollisionQueryParams Params(SCENE_QUERY_STAT(InfHeartSnapToGround), true);
				Params.AddIgnoredActor(Target);
				FHitResult Hit;
				const FVector Start(Center.X, Center.Y, Bounds.Max.Z + 100.0);
				const FVector End(Center.X, Center.Y, Bounds.Min.Z - 5000.0);

				if (World->LineTraceSingleByChannel(Hit, Start, End, ECC_Visibility, Params))
				{
					Target->Modify();
					FVector NewLoc = Target->GetActorLocation();
					NewLoc.Z = Hit.ImpactPoint.Z + PivotToBottom + ZOffset;
					Target->SetActorLocation(NewLoc);

					if (bAlignNormal)
					{
						const FVector Up = Hit.ImpactNormal.GetSafeNormal();
						const FVector Fwd = FVector::VectorPlaneProject(Target->GetActorForwardVector(), Up).GetSafeNormal();
						if (!Fwd.IsNearlyZero())
						{
							const FMatrix RotMat = FRotationMatrix::MakeFromXZ(Fwd, Up);
							Target->SetActorRotation(RotMat.Rotator());
						}
					}
					Target->PostEditMove(true);
					bOk = true;
					Detail = FString::Printf(TEXT("Snapped '%s' onto '%s' at Z=%.1f."),
						*Target->GetActorLabel(),
						Hit.GetActor() ? *Hit.GetActor()->GetActorLabel() : TEXT("Surface"),
						NewLoc.Z);
				}
				else
				{
					Detail = TEXT("No ground surface hit within 50m below actor.");
				}
			}
		}
		else if (OpType == TEXT("align_actors"))
		{
			TArray<AActor*> Actors;
			if (OpObj->HasTypedField<EJson::Array>(TEXT("actors")))
			{
				for (const TSharedPtr<FJsonValue>& V : OpObj->GetArrayField(TEXT("actors")))
				{
					if (AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, V->AsString()))
					{
						Actors.Add(A);
					}
				}
			}
			if (Actors.Num() < 2)
			{
				Detail = TEXT("align_actors requires at least 2 valid actors.");
			}
			else
			{
				FString AxisStr = TEXT("x"), ModeStr = TEXT("center"), RefName;
				OpObj->TryGetStringField(TEXT("axis"), AxisStr);
				OpObj->TryGetStringField(TEXT("mode"), ModeStr);
				OpObj->TryGetStringField(TEXT("reference"), RefName);
				const int32 Ax = AxisStringToIndex(AxisStr);

				AActor* RefActor = RefName.IsEmpty() ? Actors[0] : InfHeartHelpers::FindActorByLabelOrPath(World, RefName);
				if (!RefActor) RefActor = Actors[0];
				const FBox RefB = InfHeartHelpers::GetActorWorldBounds(RefActor);

				double TargetVal = RefB.GetCenter()[Ax];
				if (ModeStr.Equals(TEXT("min"), ESearchCase::IgnoreCase)) TargetVal = RefB.Min[Ax];
				else if (ModeStr.Equals(TEXT("max"), ESearchCase::IgnoreCase)) TargetVal = RefB.Max[Ax];

				for (AActor* A : Actors)
				{
					if (A == RefActor) continue;
					const FBox B = InfHeartHelpers::GetActorWorldBounds(A);
					double CurVal = B.GetCenter()[Ax];
					if (ModeStr.Equals(TEXT("min"), ESearchCase::IgnoreCase)) CurVal = B.Min[Ax];
					else if (ModeStr.Equals(TEXT("max"), ESearchCase::IgnoreCase)) CurVal = B.Max[Ax];

					FVector NewLoc = A->GetActorLocation();
					NewLoc[Ax] += (TargetVal - CurVal);
					A->Modify();
					A->SetActorLocation(NewLoc);
					A->PostEditMove(true);
				}
				bOk = true;
				Detail = FString::Printf(TEXT("Aligned %d actors on %s (%s)."), Actors.Num(), *AxisStr, *ModeStr);
			}
		}
		else if (OpType == TEXT("distribute_actors"))
		{
			TArray<AActor*> Actors;
			if (OpObj->HasTypedField<EJson::Array>(TEXT("actors")))
			{
				for (const TSharedPtr<FJsonValue>& V : OpObj->GetArrayField(TEXT("actors")))
				{
					if (AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, V->AsString()))
					{
						Actors.Add(A);
					}
				}
			}
			if (Actors.Num() < 3)
			{
				Detail = TEXT("distribute_actors requires at least 3 valid actors.");
			}
			else
			{
				FString AxisStr = TEXT("x");
				OpObj->TryGetStringField(TEXT("axis"), AxisStr);
				const int32 Ax = AxisStringToIndex(AxisStr);

				Actors.Sort([Ax](const AActor& A, const AActor& B)
				{
					return A.GetActorLocation()[Ax] < B.GetActorLocation()[Ax];
				});

				const double StartV = Actors[0]->GetActorLocation()[Ax];
				const double EndV = Actors.Last()->GetActorLocation()[Ax];
				const double Step = (EndV - StartV) / static_cast<double>(Actors.Num() - 1);

				for (int32 k = 1; k < Actors.Num() - 1; ++k)
				{
					FVector Loc = Actors[k]->GetActorLocation();
					Loc[Ax] = StartV + Step * k;
					Actors[k]->Modify();
					Actors[k]->SetActorLocation(Loc);
					Actors[k]->PostEditMove(true);
				}
				bOk = true;
				Detail = FString::Printf(TEXT("Evenly distributed %d actors along %s."), Actors.Num(), *AxisStr);
			}
		}
		else if (OpType == TEXT("match_size"))
		{
			FString ActorIdent, TargetIdent, Axes = TEXT("xyz");
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("target"), TargetIdent);
			OpObj->TryGetStringField(TEXT("axes"), Axes);
			AActor* A = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			AActor* T = InfHeartHelpers::FindActorByLabelOrPath(World, TargetIdent);
			if (!A || !T)
			{
				Detail = TEXT("match_size actor or target not found.");
			}
			else
			{
				const FVector SizeA = InfHeartHelpers::GetActorWorldBounds(A).GetSize();
				const FVector SizeT = InfHeartHelpers::GetActorWorldBounds(T).GetSize();
				FVector Scale = A->GetActorScale3D();
				if (Axes.Contains(TEXT("x"), ESearchCase::IgnoreCase) && SizeA.X > KINDA_SMALL_NUMBER) Scale.X *= (SizeT.X / SizeA.X);
				if (Axes.Contains(TEXT("y"), ESearchCase::IgnoreCase) && SizeA.Y > KINDA_SMALL_NUMBER) Scale.Y *= (SizeT.Y / SizeA.Y);
				if (Axes.Contains(TEXT("z"), ESearchCase::IgnoreCase) && SizeA.Z > KINDA_SMALL_NUMBER) Scale.Z *= (SizeT.Z / SizeA.Z);
				A->Modify();
				A->SetActorScale3D(Scale);
				A->PostEditMove(true);
				bOk = true;
				Detail = FString::Printf(TEXT("Matched '%s' size to '%s' on '%s'."), *A->GetActorLabel(), *T->GetActorLabel(), *Axes);
			}
		}
		else if (OpType == TEXT("spawn_asset"))
		{
			FString AssetPath, Label, Folder;
			OpObj->TryGetStringField(TEXT("asset_path"), AssetPath);
			OpObj->TryGetStringField(TEXT("label"), Label);
			OpObj->TryGetStringField(TEXT("folder"), Folder);
			FVector Loc = FVector::ZeroVector;
			FRotator Rot = FRotator::ZeroRotator;
			FVector Scale = FVector::OneVector;
			if (OpObj->HasTypedField<EJson::Object>(TEXT("location"))) InfHeartHelpers::JsonToVector(OpObj->GetObjectField(TEXT("location")), Loc);
			if (OpObj->HasTypedField<EJson::Object>(TEXT("rotation"))) InfHeartHelpers::JsonToRotator(OpObj->GetObjectField(TEXT("rotation")), Rot);
			if (OpObj->HasTypedField<EJson::Object>(TEXT("scale"))) InfHeartHelpers::JsonToVector(OpObj->GetObjectField(TEXT("scale")), Scale);

			UObject* Asset = StaticLoadObject(UObject::StaticClass(), nullptr, *AssetPath);
			AActor* Spawned = nullptr;
			if (UStaticMesh* Mesh = Cast<UStaticMesh>(Asset))
			{
				FActorSpawnParameters SP;
				SP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
				AStaticMeshActor* SMA = World->SpawnActor<AStaticMeshActor>(Loc, Rot, SP);
				if (SMA && SMA->GetStaticMeshComponent())
				{
					SMA->GetStaticMeshComponent()->SetStaticMesh(Mesh);
					SMA->SetActorScale3D(Scale);
					Spawned = SMA;
				}
			}
			else if (UBlueprint* BP = Cast<UBlueprint>(Asset))
			{
				if (BP->GeneratedClass && BP->GeneratedClass->IsChildOf(AActor::StaticClass()))
				{
					FActorSpawnParameters SP;
					SP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
					Spawned = World->SpawnActor<AActor>(BP->GeneratedClass, Loc, Rot, SP);
					if (Spawned) Spawned->SetActorScale3D(Scale);
				}
			}
			else if (UClass* Cls = Cast<UClass>(Asset))
			{
				if (Cls->IsChildOf(AActor::StaticClass()))
				{
					FActorSpawnParameters SP;
					SP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
					Spawned = World->SpawnActor<AActor>(Cls, Loc, Rot, SP);
					if (Spawned) Spawned->SetActorScale3D(Scale);
				}
			}

			if (Spawned)
			{
				if (!Label.IsEmpty()) Spawned->SetActorLabel(Label);
				if (!Folder.IsEmpty()) Spawned->SetFolderPath(FName(*Folder));
				bOk = true;
				Res->SetStringField(TEXT("spawned_actor"), Spawned->GetActorLabel());
				Detail = FString::Printf(TEXT("Spawned '%s' from %s."), *Spawned->GetActorLabel(), *AssetPath);
			}
			else
			{
				Detail = FString::Printf(TEXT("Could not spawn actor from '%s'."), *AssetPath);
			}
		}
		else if (OpType == TEXT("duplicate_grid"))
		{
			FString ActorIdent, Prefix;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("label_prefix"), Prefix);
			AActor* Src = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Src)
			{
				Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			}
			else
			{
				double CX = 1, CY = 1, CZ = 1;
				OpObj->TryGetNumberField(TEXT("count_x"), CX);
				OpObj->TryGetNumberField(TEXT("count_y"), CY);
				OpObj->TryGetNumberField(TEXT("count_z"), CZ);
				const int32 NX = FMath::Clamp(static_cast<int32>(CX), 1, 20);
				const int32 NY = FMath::Clamp(static_cast<int32>(CY), 1, 20);
				const int32 NZ = FMath::Clamp(static_cast<int32>(CZ), 1, 10);
				FVector Spacing(200.0, 200.0, 200.0);
				if (OpObj->HasTypedField<EJson::Object>(TEXT("spacing"))) InfHeartHelpers::JsonToVector(OpObj->GetObjectField(TEXT("spacing")), Spacing);

				const FVector BaseLoc = Src->GetActorLocation();
				const FRotator BaseRot = Src->GetActorRotation();
				const FVector BaseScale = Src->GetActorScale3D();
				int32 Created = 0;

				for (int32 ix = 0; ix < NX; ++ix)
				{
					for (int32 iy = 0; iy < NY; ++iy)
					{
						for (int32 iz = 0; iz < NZ; ++iz)
						{
							if (ix == 0 && iy == 0 && iz == 0) continue;
							if (Created >= 100) break;
							FActorSpawnParameters SP;
							SP.Template = Src;
							SP.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
							const FVector Loc = BaseLoc + FVector(ix * Spacing.X, iy * Spacing.Y, iz * Spacing.Z);
							if (AActor* Dup = World->SpawnActor<AActor>(Src->GetClass(), Loc, BaseRot, SP))
							{
								Dup->SetActorScale3D(BaseScale);
								Dup->SetFolderPath(Src->GetFolderPath());
								const FString BaseName = Prefix.IsEmpty() ? Src->GetActorLabel() : Prefix;
								Dup->SetActorLabel(FString::Printf(TEXT("%s_%d_%d_%d"), *BaseName, ix, iy, iz));
								++Created;
							}
						}
					}
				}
				bOk = true;
				Res->SetNumberField(TEXT("created_count"), Created);
				Detail = FString::Printf(TEXT("Created %d grid duplicate(s) of '%s'."), Created, *Src->GetActorLabel());
			}
		}
		else if (OpType == TEXT("delete"))
		{
			FString ActorIdent;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target)
			{
				Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			}
			else
			{
				const FString Lbl = Target->GetActorLabel();
				World->EditorDestroyActor(Target, true);
				bOk = true;
				Detail = FString::Printf(TEXT("Deleted '%s'."), *Lbl);
			}
		}
		else if (OpType == TEXT("set_folder"))
		{
			FString ActorIdent, Folder;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("folder"), Folder);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target) Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			else
			{
				Target->Modify();
				Target->SetFolderPath(FName(*Folder));
				bOk = true;
				Detail = FString::Printf(TEXT("Moved '%s' to folder '%s'."), *Target->GetActorLabel(), *Folder);
			}
		}
		else if (OpType == TEXT("add_tag") || OpType == TEXT("remove_tag"))
		{
			FString ActorIdent, Tag;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("tag"), Tag);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target) Detail = FString::Printf(TEXT("Actor not found: %s"), *ActorIdent);
			else
			{
				Target->Modify();
				if (OpType == TEXT("add_tag")) Target->Tags.AddUnique(FName(*Tag));
				else Target->Tags.Remove(FName(*Tag));
				bOk = true;
				Detail = FString::Printf(TEXT("Updated tag '%s' on '%s'."), *Tag, *Target->GetActorLabel());
			}
		}
		else if (OpType == TEXT("set_mobility"))
		{
			FString ActorIdent, MobStr;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("mobility"), MobStr);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target || !Target->GetRootComponent()) Detail = TEXT("Actor or RootComponent not found.");
			else
			{
				EComponentMobility::Type Mob = EComponentMobility::Static;
				if (MobStr.Equals(TEXT("Movable"), ESearchCase::IgnoreCase)) Mob = EComponentMobility::Movable;
				else if (MobStr.Equals(TEXT("Stationary"), ESearchCase::IgnoreCase)) Mob = EComponentMobility::Stationary;
				Target->GetRootComponent()->Modify();
				Target->GetRootComponent()->SetMobility(Mob);
				bOk = true;
				Detail = FString::Printf(TEXT("Set mobility=%s on '%s'."), *MobStr, *Target->GetActorLabel());
			}
		}
		else if (OpType == TEXT("set_material"))
		{
			FString ActorIdent, MatPath;
			double SlotIdx = 0;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetStringField(TEXT("material_path"), MatPath);
			OpObj->TryGetNumberField(TEXT("slot_index"), SlotIdx);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			UMaterialInterface* Mat = LoadObject<UMaterialInterface>(nullptr, *MatPath);
			if (!Target || !Mat)
			{
				Detail = TEXT("Actor or Material not found.");
			}
			else if (UMeshComponent* MC = Target->FindComponentByClass<UMeshComponent>())
			{
				MC->Modify();
				MC->SetMaterial(static_cast<int32>(SlotIdx), Mat);
				bOk = true;
				Detail = FString::Printf(TEXT("Assigned material '%s' to slot %d on '%s'."), *Mat->GetName(), static_cast<int32>(SlotIdx), *Target->GetActorLabel());
			}
			else
			{
				Detail = TEXT("Actor has no MeshComponent.");
			}
		}
		else if (OpType == TEXT("set_light"))
		{
			FString ActorIdent, ColorHex;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			ULightComponent* Light = Target ? Target->FindComponentByClass<ULightComponent>() : nullptr;
			if (!Light)
			{
				Detail = TEXT("Actor or LightComponent not found.");
			}
			else
			{
				Light->Modify();
				double Num = 0.0;
				bool BoolV = false;
				if (OpObj->TryGetNumberField(TEXT("intensity"), Num)) Light->SetIntensity(static_cast<float>(Num));
				if (OpObj->TryGetStringField(TEXT("color_hex"), ColorHex)) Light->SetLightColor(FColor::FromHex(ColorHex).ReinterpretAsLinear());
				if (OpObj->TryGetNumberField(TEXT("temperature"), Num))
				{
					Light->bUseTemperature = true;
					Light->SetTemperature(static_cast<float>(Num));
				}
				if (OpObj->TryGetBoolField(TEXT("cast_shadows"), BoolV)) Light->SetCastShadows(BoolV);
				if (UPointLightComponent* PL = Cast<UPointLightComponent>(Light))
				{
					if (OpObj->TryGetNumberField(TEXT("attenuation_radius"), Num)) PL->SetAttenuationRadius(static_cast<float>(Num));
				}
				Light->MarkRenderStateDirty();
				bOk = true;
				Detail = FString::Printf(TEXT("Updated light '%s'."), *Target->GetActorLabel());
			}
		}
		else if (OpType == TEXT("attach"))
		{
			FString ChildIdent, ParentIdent;
			OpObj->TryGetStringField(TEXT("actor"), ChildIdent);
			OpObj->TryGetStringField(TEXT("parent"), ParentIdent);
			AActor* Child = InfHeartHelpers::FindActorByLabelOrPath(World, ChildIdent);
			AActor* Parent = InfHeartHelpers::FindActorByLabelOrPath(World, ParentIdent);
			if (!Child || !Parent) Detail = TEXT("Child or Parent actor not found.");
			else
			{
				Child->Modify();
				Child->AttachToActor(Parent, FAttachmentTransformRules::KeepWorldTransform);
				bOk = true;
				Detail = FString::Printf(TEXT("Attached '%s' to '%s'."), *Child->GetActorLabel(), *Parent->GetActorLabel());
			}
		}
		else if (OpType == TEXT("detach"))
		{
			FString ChildIdent;
			OpObj->TryGetStringField(TEXT("actor"), ChildIdent);
			AActor* Child = InfHeartHelpers::FindActorByLabelOrPath(World, ChildIdent);
			if (!Child) Detail = TEXT("Actor not found.");
			else
			{
				Child->Modify();
				Child->DetachFromActor(FDetachmentTransformRules::KeepWorldTransform);
				bOk = true;
				Detail = FString::Printf(TEXT("Detached '%s'."), *Child->GetActorLabel());
			}
		}
		else if (OpType == TEXT("set_visibility"))
		{
			FString ActorIdent;
			bool bHidden = false;
			OpObj->TryGetStringField(TEXT("actor"), ActorIdent);
			OpObj->TryGetBoolField(TEXT("hidden"), bHidden);
			AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorIdent);
			if (!Target) Detail = TEXT("Actor not found.");
			else
			{
				Target->Modify();
				Target->SetIsTemporarilyHiddenInEditor(bHidden);
				Target->SetActorHiddenInGame(bHidden);
				bOk = true;
				Detail = FString::Printf(TEXT("Set hidden=%s on '%s'."), bHidden ? TEXT("true") : TEXT("false"), *Target->GetActorLabel());
			}
		}
		else
		{
			Detail = FString::Printf(TEXT("Unsupported op '%s'."), *OpType);
		}

		Res->SetBoolField(TEXT("ok"), bOk);
		Res->SetStringField(TEXT("detail"), Detail);
		if (bOk) ++AppliedCount; else ++FailedCount;
		Results.Add(MakeShared<FJsonValueObject>(Res));
	}

	if (GEditor)
	{
		GEditor->RedrawLevelEditingViewports(true);
	}

	TSharedRef<FJsonObject> Out = MakeShared<FJsonObject>();
	Out->SetBoolField(TEXT("all_ok"), FailedCount == 0);
	Out->SetNumberField(TEXT("applied_count"), AppliedCount);
	Out->SetNumberField(TEXT("failed_count"), FailedCount);
	Out->SetStringField(TEXT("new_fingerprint"), ComputeStateFingerprint(World, Ops));
	Out->SetArrayField(TEXT("results"), Results);
	return InfHeartHelpers::SerializeJsonObject(Out);
}
