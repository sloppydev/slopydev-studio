#include "InfHeartCaptureToolset.h"
#include "InfHeartEditorHelpers.h"
#include "InfHeartLog.h"

#include "Editor.h"
#include "Engine/World.h"
#include "Engine/SceneCapture2D.h"
#include "Components/SceneCaptureComponent2D.h"
#include "Engine/TextureRenderTarget2D.h"
#include "TextureResource.h"
#include "LevelEditorViewport.h"
#include "ImageCore.h"
#include "ImageUtils.h"
#include "Misc/App.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "HAL/FileManager.h"
#include "RenderingThread.h"
#include "ToolsetRegistry/RaiseScriptError.h"

namespace
{
	FToolsetImage RenderOffscreenShot(
		UWorld* World,
		const FVector& Location,
		const FRotator& Rotation,
		float FOVDegrees,
		int32 Width,
		int32 Height,
		const FString& Label)
	{
		FToolsetImage Result;
		if (!World)
		{
			return Result;
		}
		if (!FApp::CanEverRender())
		{
			UE::ToolsetRegistry::RaiseScriptError(TEXT("Cannot capture images under -nullrhi / headless mode."));
			return Result;
		}

		const int32 W = FMath::Clamp(Width, 128, 1280);
		const int32 H = FMath::Clamp(Height, 128, 1280);

		UTextureRenderTarget2D* RT = NewObject<UTextureRenderTarget2D>(GetTransientPackage());
		RT->RenderTargetFormat = RTF_RGBA8;
		RT->ClearColor = FLinearColor::Black;
		RT->bAutoGenerateMips = false;
		RT->InitAutoFormat(W, H);
		RT->UpdateResourceImmediate(true);

		FActorSpawnParameters SpawnParams;
		SpawnParams.ObjectFlags |= RF_Transient;
		SpawnParams.SpawnCollisionHandlingOverride = ESpawnActorCollisionHandlingMethod::AlwaysSpawn;
		ASceneCapture2D* CaptureActor = World->SpawnActor<ASceneCapture2D>(Location, Rotation, SpawnParams);
		if (!CaptureActor)
		{
			return Result;
		}

		USceneCaptureComponent2D* Comp = CaptureActor->GetCaptureComponent2D();
		Comp->TextureTarget = RT;
		Comp->CaptureSource = ESceneCaptureSource::SCS_FinalColorLDR;
		Comp->FOVAngle = FMath::Clamp(FOVDegrees, 15.0f, 140.0f);
		Comp->bCaptureEveryFrame = false;
		Comp->bCaptureOnMovement = false;
		Comp->bAlwaysPersistRenderingState = true;
		Comp->ShowFlags.SetAtmosphere(true);
		Comp->ShowFlags.SetFog(true);
		Comp->ShowFlags.SetPostProcessing(true);

		// Two captures let Lumen/auto-exposure settle cleanly on the first transient shot
		Comp->CaptureScene();
		FlushRenderingCommands();
		Comp->CaptureScene();
		FlushRenderingCommands();

		TArray<FColor> Pixels;
		if (FTextureRenderTargetResource* RTRes = RT->GameThread_GetRenderTargetResource())
		{
			FReadSurfaceDataFlags ReadFlags(RCM_UNorm);
			ReadFlags.SetLinearToGamma(false);
			RTRes->ReadPixels(Pixels, ReadFlags);
		}

		CaptureActor->Destroy();

		if (Pixels.Num() == W * H)
		{
			for (FColor& P : Pixels)
			{
				P.A = 255;
			}

			// Save copy to Saved/InfHeartUnreal/Captures for user review / history
			const FString CaptureDir = FPaths::Combine(FPaths::ProjectSavedDir(), TEXT("InfHeartUnreal"), TEXT("Captures"));
			IFileManager::Get().MakeDirectory(*CaptureDir, true);
			const FString SafeLabel = Label.Replace(TEXT(" "), TEXT("_")).Replace(TEXT("/"), TEXT("_"));
			const FString FilePath = FPaths::Combine(
				CaptureDir,
				FString::Printf(TEXT("%s_%s.png"), *SafeLabel, *FDateTime::Now().ToString(TEXT("%Y%m%d_%H%M%S_%s"))));

			TArray64<uint8> PngData;
			FImageView View(Pixels.GetData(), W, H);
			if (FImageUtils::CompressImage(PngData, TEXT(".png"), View))
			{
				FFileHelper::SaveArrayToFile(PngData, *FilePath);
			}

			Result.SetFromImageView(View, true);
			Result.CameraPosition = Location;
			Result.CameraRotation = Rotation;
			Result.FOVDegrees = FOVDegrees;
			Result.Label = Label;
		}
		return Result;
	}
}

TArray<FToolsetImage> UInfHeartCaptureToolset::CaptureActorMultiAngle(
	const FString& ActorLabelOrPath,
	int32 Width,
	int32 Height,
	float DistanceMultiplier)
{
	TArray<FToolsetImage> Shots;
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return Shots;
	}

	AActor* Target = InfHeartHelpers::FindActorByLabelOrPath(World, ActorLabelOrPath);
	if (!Target)
	{
		UE::ToolsetRegistry::RaiseScriptError(FString::Printf(TEXT("Actor not found: %s"), *ActorLabelOrPath));
		return Shots;
	}

	const FBox Bounds = InfHeartHelpers::GetActorWorldBounds(Target);
	const FVector Center = Bounds.GetCenter();
	const float Radius = FMath::Max(40.0f, static_cast<float>(Bounds.GetExtent().Size()));
	const float Dist = Radius * FMath::Clamp(DistanceMultiplier, 1.1f, 10.0f);
	const float BaseYaw = Target->GetActorRotation().Yaw;

	struct FAngleSpec
	{
		const TCHAR* Name;
		float Pitch;
		float YawOffset;
	};

	const FAngleSpec Specs[] = {
		{ TEXT("front_3_4"), -20.0f, 145.0f },
		{ TEXT("back_3_4"),  -20.0f, -35.0f },
		{ TEXT("side"),      -10.0f,  90.0f },
		{ TEXT("top_down"),  -78.0f, 180.0f },
	};

	for (const FAngleSpec& Spec : Specs)
	{
		const FRotator Rot(Spec.Pitch, BaseYaw + Spec.YawOffset, 0.0f);
		const FVector Loc = Center - Rot.Vector() * Dist;
		const FString Label = FString::Printf(TEXT("%s_%s"), *Target->GetActorLabel(), Spec.Name);
		FToolsetImage Shot = RenderOffscreenShot(World, Loc, Rot, 55.0f, Width, Height, Label);
		if (!Shot.Data.IsEmpty())
		{
			Shots.Add(MoveTemp(Shot));
		}
	}

	return Shots;
}

FToolsetImage UInfHeartCaptureToolset::CaptureOffscreenPOV(
	FVector Location,
	FRotator Rotation,
	float FOVDegrees,
	int32 Width,
	int32 Height,
	const FString& Label)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return FToolsetImage{};
	}
	return RenderOffscreenShot(World, Location, Rotation, FOVDegrees, Width, Height, Label);
}

FToolsetImage UInfHeartCaptureToolset::CaptureActiveViewportClean(int32 Width, int32 Height, const FString& Label)
{
	UWorld* World = InfHeartHelpers::GetEditorWorld();
	if (!World)
	{
		UE::ToolsetRegistry::RaiseScriptError(TEXT("No active Editor World available."));
		return FToolsetImage{};
	}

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
		return FToolsetImage{};
	}

	return RenderOffscreenShot(
		World,
		VP->GetViewLocation(),
		VP->GetViewRotation(),
		VP->ViewFOV,
		Width,
		Height,
		Label);
}
