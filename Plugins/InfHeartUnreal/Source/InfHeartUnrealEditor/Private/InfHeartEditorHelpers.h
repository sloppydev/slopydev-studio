#pragma once

#include "CoreMinimal.h"
#include "Editor.h"
#include "Engine/World.h"
#include "EngineUtils.h"
#include "GameFramework/Actor.h"
#include "Dom/JsonObject.h"
#include "Serialization/JsonWriter.h"
#include "Serialization/JsonSerializer.h"
#include "Components/StaticMeshComponent.h"
#include "Components/SkeletalMeshComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/SkeletalMesh.h"
#include "Materials/MaterialInterface.h"

namespace InfHeartHelpers
{
	inline UWorld* GetEditorWorld()
	{
		if (!GEditor)
		{
			return nullptr;
		}
		return GEditor->GetEditorWorldContext().World();
	}

	inline AActor* FindActorByLabelOrPath(UWorld* World, const FString& Identifier)
	{
		if (!World || Identifier.IsEmpty())
		{
			return nullptr;
		}

		// Exact match on ActorLabel, GetName(), or GetPathName() first
		AActor* CaseInsensitiveMatch = nullptr;
		for (TActorIterator<AActor> It(World); It; ++It)
		{
			AActor* Actor = *It;
			if (!IsValid(Actor))
			{
				continue;
			}
			const FString Label = Actor->GetActorLabel();
			const FString Name = Actor->GetName();
			const FString Path = Actor->GetPathName();

			if (Label.Equals(Identifier, ESearchCase::CaseSensitive) ||
				Name.Equals(Identifier, ESearchCase::CaseSensitive) ||
				Path.Equals(Identifier, ESearchCase::CaseSensitive))
			{
				return Actor;
			}
			if (!CaseInsensitiveMatch &&
				(Label.Equals(Identifier, ESearchCase::IgnoreCase) ||
				 Name.Equals(Identifier, ESearchCase::IgnoreCase) ||
				 Path.Equals(Identifier, ESearchCase::IgnoreCase)))
			{
				CaseInsensitiveMatch = Actor;
			}
		}
		return CaseInsensitiveMatch;
	}

	inline TSharedRef<FJsonObject> VectorToJson(const FVector& V)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetNumberField(TEXT("x"), V.X);
		Obj->SetNumberField(TEXT("y"), V.Y);
		Obj->SetNumberField(TEXT("z"), V.Z);
		return Obj;
	}

	inline TSharedRef<FJsonObject> RotatorToJson(const FRotator& R)
	{
		TSharedRef<FJsonObject> Obj = MakeShared<FJsonObject>();
		Obj->SetNumberField(TEXT("pitch"), R.Pitch);
		Obj->SetNumberField(TEXT("yaw"), R.Yaw);
		Obj->SetNumberField(TEXT("roll"), R.Roll);
		return Obj;
	}

	inline bool JsonToVector(const TSharedPtr<FJsonObject>& Obj, FVector& OutVec)
	{
		if (!Obj.IsValid())
		{
			return false;
		}
		double X = 0.0, Y = 0.0, Z = 0.0;
		const bool bHasX = Obj->TryGetNumberField(TEXT("x"), X);
		const bool bHasY = Obj->TryGetNumberField(TEXT("y"), Y);
		const bool bHasZ = Obj->TryGetNumberField(TEXT("z"), Z);
		if (!bHasX && !bHasY && !bHasZ)
		{
			return false;
		}
		OutVec = FVector(X, Y, Z);
		return true;
	}

	inline bool JsonToRotator(const TSharedPtr<FJsonObject>& Obj, FRotator& OutRot)
	{
		if (!Obj.IsValid())
		{
			return false;
		}
		double Pitch = 0.0, Yaw = 0.0, Roll = 0.0;
		const bool bP = Obj->TryGetNumberField(TEXT("pitch"), Pitch);
		const bool bY = Obj->TryGetNumberField(TEXT("yaw"), Yaw);
		const bool bR = Obj->TryGetNumberField(TEXT("roll"), Roll);
		if (!bP && !bY && !bR)
		{
			return false;
		}
		OutRot = FRotator(Pitch, Yaw, Roll);
		return true;
	}

	inline FString SerializeJsonObject(const TSharedRef<FJsonObject>& Obj, bool bPretty = false)
	{
		FString Output;
		if (bPretty)
		{
			TSharedRef<TJsonWriter<TCHAR, TPrettyJsonPrintPolicy<TCHAR>>> Writer =
				TJsonWriterFactory<TCHAR, TPrettyJsonPrintPolicy<TCHAR>>::Create(&Output);
			FJsonSerializer::Serialize(Obj, Writer);
		}
		else
		{
			TSharedRef<TJsonWriter<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>> Writer =
				TJsonWriterFactory<TCHAR, TCondensedJsonPrintPolicy<TCHAR>>::Create(&Output);
			FJsonSerializer::Serialize(Obj, Writer);
		}
		return Output;
	}

	inline FBox GetActorWorldBounds(const AActor* Actor)
	{
		if (!IsValid(Actor))
		{
			return FBox(ForceInit);
		}
		FBox Bounds = Actor->GetComponentsBoundingBox(true, false);
		if (!Bounds.IsValid)
		{
			const FVector Loc = Actor->GetActorLocation();
			Bounds = FBox(Loc - FVector(25.0), Loc + FVector(25.0));
		}
		return Bounds;
	}

	inline TSharedRef<FJsonObject> BuildActorSummaryJson(AActor* Actor)
	{
		TSharedRef<FJsonObject> Entry = MakeShared<FJsonObject>();
		if (!IsValid(Actor))
		{
			return Entry;
		}
		Entry->SetStringField(TEXT("label"), Actor->GetActorLabel());
		Entry->SetStringField(TEXT("name"), Actor->GetName());
		Entry->SetStringField(TEXT("class"), Actor->GetClass()->GetName());
		Entry->SetStringField(TEXT("folder"), Actor->GetFolderPath().ToString());
		Entry->SetObjectField(TEXT("location"), VectorToJson(Actor->GetActorLocation()));
		Entry->SetObjectField(TEXT("rotation"), RotatorToJson(Actor->GetActorRotation()));
		Entry->SetObjectField(TEXT("scale"), VectorToJson(Actor->GetActorScale3D()));

		const FBox Bounds = GetActorWorldBounds(Actor);
		TSharedRef<FJsonObject> BoundsObj = MakeShared<FJsonObject>();
		BoundsObj->SetObjectField(TEXT("min"), VectorToJson(Bounds.Min));
		BoundsObj->SetObjectField(TEXT("max"), VectorToJson(Bounds.Max));
		BoundsObj->SetObjectField(TEXT("size"), VectorToJson(Bounds.GetSize()));
		Entry->SetObjectField(TEXT("bounds"), BoundsObj);

		TArray<TSharedPtr<FJsonValue>> TagsArr;
		for (const FName& Tag : Actor->Tags)
		{
			TagsArr.Add(MakeShared<FJsonValueString>(Tag.ToString()));
		}
		if (TagsArr.Num() > 0)
		{
			Entry->SetArrayField(TEXT("tags"), TagsArr);
		}

		if (const UStaticMeshComponent* SMC = Actor->FindComponentByClass<UStaticMeshComponent>())
		{
			if (const UStaticMesh* Mesh = SMC->GetStaticMesh())
			{
				Entry->SetStringField(TEXT("static_mesh"), Mesh->GetPathName());
			}
			TArray<TSharedPtr<FJsonValue>> Mats;
			for (int32 i = 0; i < SMC->GetNumMaterials(); ++i)
			{
				if (UMaterialInterface* Mat = SMC->GetMaterial(i))
				{
					Mats.Add(MakeShared<FJsonValueString>(Mat->GetPathName()));
				}
			}
			if (Mats.Num() > 0)
			{
				Entry->SetArrayField(TEXT("materials"), Mats);
			}
		}
		return Entry;
	}
}
