#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartFoliageToolset.generated.h"

/**
 * Fills UE 5.9's missing Foliage scripting gap (UFoliageEditorSubsystem exposes 0 UFUNCTIONs).
 * Provides undoable, terrain-raycasted foliage scattering, inspection, and box-erasure directly
 * on AInstancedFoliageActor.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartFoliageToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Lists all Foliage Types and instance counts currently placed in the active level.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartFoliage")
	static FString ListFoliageTypes();

	/**
	 * Scatters instanced foliage of a StaticMesh across a world-space box by raycasting onto terrain/world geometry.
	 * Respects max slope, optional surface-normal alignment, seeded random yaw/scale, and wraps in 1 Undo transaction.
	 * @param StaticMeshPath Object path of the UStaticMesh (e.g. "/Game/Foliage/SM_Bush.SM_Bush").
	 * @param Center World-space center of the scatter volume (cm).
	 * @param Extent Half-extents of the scatter box (X, Y, Z in cm).
	 * @param Count Target number of foliage instances to attempt placing (1-5000).
	 * @param MinScale Minimum uniform scale (default 0.8).
	 * @param MaxScale Maximum uniform scale (default 1.3).
	 * @param MaxSlopeDegrees Maximum allowed terrain slope in degrees (0-90, default 40).
	 * @param bAlignToNormal Align foliage Z axis to surface hit normal (default true).
	 * @param RandomSeed Deterministic RNG seed (default 1337).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartFoliage")
	static FString ScatterFoliageInBounds(
		const FString& StaticMeshPath,
		FVector Center,
		FVector Extent,
		int32 Count = 100,
		float MinScale = 0.8f,
		float MaxScale = 1.3f,
		float MaxSlopeDegrees = 40.0f,
		bool bAlignToNormal = true,
		int32 RandomSeed = 1337);

	/**
	 * Removes foliage instances inside the specified world-space box (optionally filtered by mesh name substring).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartFoliage")
	static FString EraseFoliageInBounds(
		FVector Center,
		FVector Extent,
		const FString& MeshNameFilter = TEXT(""));
};
