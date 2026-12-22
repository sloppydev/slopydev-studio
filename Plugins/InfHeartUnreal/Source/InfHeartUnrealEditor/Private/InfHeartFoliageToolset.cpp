#include "InfHeartFoliageToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/StaticMesh.h"
#include "InstancedFoliageActor.h"
#include "InstancedFoliage.h"
#include "FoliageType_InstancedStaticMesh.h"
#include "CollisionQueryParams.h"
#include "Math/RandomStream.h"
#include "ScopedTransaction.h"
#include "ToolsetRegistry/RaiseScriptError.h"

FString UInfHeartFoliageToolset::ListFoliageTypes()
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	TArray<TSharedPtr<FJsonValue>> TypesArr;
	int32 TotalInstances = 0;

	for (TActorIterator<AInstancedFoliageActor> It(World); It; ++It)
	{
		AInstancedFoliageActor* IFA = *It;
		if (!IsValid(IFA)) continue;

		IFA->ForEachFoliageInfo([&](UFoliageType* FoliageType, FFoliageInfo& Info)
		{
			TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
			Obj->SetStringField(TEXT("foliage_type"), FoliageType ? FoliageType->GetPathName() : TEXT("None"));
			if (UFoliageType_InstancedStaticMesh* MeshType = Cast<UFoliageType_InstancedStaticMesh>(FoliageType))
			{
				if (MeshType->GetStaticMesh())
				{
					Obj->SetStringField(TEXT("static_mesh"), MeshType->GetStaticMesh()->GetPathName());
				}
			}
			Obj->SetNumberField(TEXT("instance_count"), Info.Instances.Num());
			TotalInstances += Info.Instances.Num();
			TypesArr.Add(MakeShared<FJsonValueObject>(Obj));
			return true;
		});
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetNumberField(TEXT("total_instances"), TotalInstances);
	Root->SetArrayField(TEXT("foliage_types"), TypesArr);
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartFoliageToolset::ScatterFoliageInBounds(
	const FString& StaticMeshPath,
	FVector Center,
	FVector Extent,
	int32 Count,
	float MinScale,
	float MaxScale,
	float MaxSlopeDegrees,
	bool bAlignToNormal,
	int32 RandomSeed)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	UStaticMesh* Mesh = LoadObject<UStaticMesh>(nullptr, *StaticMeshPath);
	if (!Mesh)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("StaticMesh not found: %s"), *StaticMeshPath));
		return TEXT("{}");
	}

	const int32 TargetCount = FMath::Clamp(Count, 1, 5000);
	const float LoScale = FMath::Max(0.05f, FMath::Min(MinScale, MaxScale));
	const float HiScale = FMath::Max(LoScale, MaxScale);
	const float MinCosSlope = FMath::Cos(FMath::DegreesToRadians(FMath::Clamp(MaxSlopeDegrees, 0.0f, 89.5f)));

	FScopedTransaction Transaction(FText::FromString(TEXT("InfHeartOS Scatter Foliage")));

	AInstancedFoliageActor* IFA = AInstancedFoliageActor::GetInstancedFoliageActorForCurrentLevel(World, true);
	if (!IFA)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("Could not obtain or create AInstancedFoliageActor for current level."));
		return TEXT("{}");
	}

	IFA->Modify();
	UFoliageType* FoliageType = nullptr;
	FFoliageInfo* MeshInfo = nullptr;
	FoliageType = IFA->GetLocalFoliageTypeForSource(Mesh, &MeshInfo);
	if (!FoliageType || !MeshInfo)
	{
		MeshInfo = IFA->AddMesh(Mesh, &FoliageType);
	}

	if (!FoliageType || !MeshInfo)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("Failed to register StaticMesh with InstancedFoliageActor."));
		return TEXT("{}");
	}

	FRandomStream Rng(RandomSeed);
	FCollisionQueryParams TraceParams(SCENE_QUERY_STAT(InfHeartFoliageScatter), true);
	TArray<FFoliageInstance> PlacedInstances;
	PlacedInstances.Reserve(TargetCount);

	const int32 MaxAttempts = TargetCount * 4;
	const FVector AbsExtent = Extent.GetAbs();

	for (int32 Attempt = 0; Attempt < MaxAttempts && PlacedInstances.Num() < TargetCount; ++Attempt)
	{
		const double X = Center.X + Rng.FRandRange(-AbsExtent.X, AbsExtent.X);
		const double Y = Center.Y + Rng.FRandRange(-AbsExtent.Y, AbsExtent.Y);
		const FVector Start(X, Y, Center.Z + AbsExtent.Z + 100.0);
		const FVector End(X, Y, Center.Z - AbsExtent.Z - 200.0);

		FHitResult Hit;
		if (!World->LineTraceSingleByChannel(Hit, Start, End, ECC_WorldStatic, TraceParams))
		{
			continue;
		}
		if (Hit.ImpactPoint.Z < Center.Z - AbsExtent.Z || Hit.ImpactPoint.Z > Center.Z + AbsExtent.Z)
		{
			continue;
		}

		const FVector Normal = Hit.ImpactNormal.GetSafeNormal();
		if (FVector::DotProduct(Normal, FVector::UpVector) < MinCosSlope)
		{
			continue;
		}

		const float Yaw = Rng.FRandRange(0.0f, 360.0f);
		FQuat Rot = FRotator(0.0f, Yaw, 0.0f).Quaternion();
		if (bAlignToNormal)
		{
			const FQuat AlignQ = FQuat::FindBetweenNormals(FVector::UpVector, Normal);
			Rot = AlignQ * Rot;
		}

		const float S = Rng.FRandRange(LoScale, HiScale);
		FFoliageInstance Inst;
		Inst.Location = Hit.ImpactPoint;
		Inst.Rotation = Rot.Rotator();
		Inst.PreAlignRotation = FRotator(0.0f, Yaw, 0.0f);
		Inst.DrawScale3D = FVector3f(S, S, S);
		Inst.BaseComponent = Hit.GetComponent();
		PlacedInstances.Add(MoveTemp(Inst));
	}

	if (PlacedInstances.Num() > 0)
	{
		TArray<const FFoliageInstance*> InstPtrs;
		InstPtrs.Reserve(PlacedInstances.Num());
		for (const FFoliageInstance& Inst : PlacedInstances)
		{
			InstPtrs.Add(&Inst);
		}
		MeshInfo->AddInstances(FoliageType, InstPtrs);
	}

	if (GEditor)
	{
		GEditor->RedrawLevelEditingViewports(true);
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetStringField(TEXT("static_mesh"), Mesh->GetPathName());
	Root->SetNumberField(TEXT("requested"), TargetCount);
	Root->SetNumberField(TEXT("placed"), PlacedInstances.Num());
	return InfHeartHelpers::SerializeJsonObject(Root);
}

FString UInfHeartFoliageToolset::EraseFoliageInBounds(
	FVector Center,
	FVector Extent,
	const FString& MeshNameFilter)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return TEXT("{}");
	}

	const FVector AbsExtent = Extent.GetAbs();
	const FBox EraseBox(Center - AbsExtent, Center + AbsExtent);
	int32 TotalRemoved = 0;

	FScopedTransaction Transaction(FText::FromString(TEXT("InfHeartOS Erase Foliage")));

	for (TActorIterator<AInstancedFoliageActor> It(World); It; ++It)
	{
		AInstancedFoliageActor* IFA = *It;
		if (!IsValid(IFA)) continue;
		IFA->Modify();

		IFA->ForEachFoliageInfo([&](UFoliageType* FoliageType, FFoliageInfo& Info)
		{
			if (!MeshNameFilter.IsEmpty())
			{
				FString NameStr = FoliageType ? FoliageType->GetPathName() : FString();
				if (UFoliageType_InstancedStaticMesh* MeshType = Cast<UFoliageType_InstancedStaticMesh>(FoliageType))
				{
					if (MeshType->GetStaticMesh()) NameStr += TEXT(" ") + MeshType->GetStaticMesh()->GetPathName();
				}
				if (!NameStr.Contains(MeshNameFilter, ESearchCase::IgnoreCase))
				{
					return true;
				}
			}

			TArray<int32> IndicesToRemove;
			for (int32 idx = 0; idx < Info.Instances.Num(); ++idx)
			{
				if (EraseBox.IsInside(Info.Instances[idx].Location))
				{
					IndicesToRemove.Add(idx);
				}
			}
			if (IndicesToRemove.Num() > 0)
			{
				Info.RemoveInstances(IndicesToRemove, true);
				TotalRemoved += IndicesToRemove.Num();
			}
			return true;
		});
	}

	if (GEditor)
	{
		GEditor->RedrawLevelEditingViewports(true);
	}

	TSharedRef<FJsonObject> Root = MakeShared<FJsonObject>();
	Root->SetBoolField(TEXT("ok"), true);
	Root->SetNumberField(TEXT("removed_count"), TotalRemoved);
	return InfHeartHelpers::SerializeJsonObject(Root);
}
