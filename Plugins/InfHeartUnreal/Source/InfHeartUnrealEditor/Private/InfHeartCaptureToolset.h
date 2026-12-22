#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "ToolsetRegistry/ToolsetImage.h"
#include "InfHeartCaptureToolset.generated.h"

/**
 * Non-destructive visual inspection camera rig for Unreal Engine 5.9.
 * Uses transient offscreen USceneCaptureComponent2D renders so the agent can visually verify
 * actors and environments from multiple angles WITHOUT hijacking or moving the user's viewport camera.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartCaptureToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Captures 4 clean offscreen angles around an actor (Front 3/4, Back 3/4, Side, Top-Down)
	 * using a transient USceneCaptureComponent2D without ever touching the user's editor viewport camera.
	 * Saves PNGs to Saved/InfHeartUnreal/Captures/ and returns inline images directly to Gemini vision.
	 * @param ActorLabelOrPath Actor label, name, or path to photograph.
	 * @param Width Output width in pixels (256-1280, default 640).
	 * @param Height Output height in pixels (256-1280, default 480).
	 * @param DistanceMultiplier Camera distance multiplier from bounding sphere (default 2.5).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartCapture")
	static TArray<FToolsetImage> CaptureActorMultiAngle(
		const FString& ActorLabelOrPath,
		int32 Width = 640,
		int32 Height = 480,
		float DistanceMultiplier = 2.5f);

	/**
	 * Renders any exact world POV offscreen without touching the user's editor viewport camera.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartCapture")
	static FToolsetImage CaptureOffscreenPOV(
		FVector Location,
		FRotator Rotation,
		float FOVDegrees = 75.0f,
		int32 Width = 800,
		int32 Height = 450,
		const FString& Label = TEXT("offscreen_pov"));

	/**
	 * Captures the user's current active Level Editor viewport POV cleanly via offscreen render
	 * at the exact viewport camera transform, returning an inline image with pose metadata.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartCapture")
	static FToolsetImage CaptureActiveViewportClean(
		int32 Width = 960,
		int32 Height = 540,
		const FString& Label = TEXT("active_viewport"));
};
