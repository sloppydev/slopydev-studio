#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartEnhancedInputToolset.generated.h"

/**
 * Fills UE 5.9's Enhanced Input asset authoring gap.
 * Creates and configures UInputAction and UInputMappingContext assets with full modifier
 * (Negate, SwizzleAxis, DeadZone) and trigger (Pressed, Down, Released, Hold, Tap) support.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartEnhancedInputToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Creates and saves a UInputAction asset.
	 * @param PackagePath Content directory path (e.g. "/Game/Input/Actions").
	 * @param AssetName Asset name (e.g. "IA_Move").
	 * @param ValueType One of "Boolean", "Axis1D", "Axis2D", "Axis3D".
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartEnhancedInput")
	static FString CreateInputAction(
		const FString& PackagePath,
		const FString& AssetName,
		const FString& ValueType = TEXT("Boolean"));

	/**
	 * Creates and saves a UInputMappingContext asset.
	 * @param PackagePath Content directory path (e.g. "/Game/Input").
	 * @param AssetName Asset name (e.g. "IMC_Default").
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartEnhancedInput")
	static FString CreateInputMappingContext(
		const FString& PackagePath,
		const FString& AssetName);

	/**
	 * Maps a key to an InputAction inside a UInputMappingContext with optional modifiers and trigger, then saves.
	 * @param MappingContextPath Asset path of the UInputMappingContext (e.g. "/Game/Input/IMC_Default.IMC_Default").
	 * @param InputActionPath Asset path of the UInputAction (e.g. "/Game/Input/Actions/IA_Move.IA_Move").
	 * @param KeyName Unreal FKey name (e.g. "W", "A", "S", "D", "SpaceBar", "LeftMouseButton", "Mouse2D", "Gamepad_Left2D").
	 * @param bNegate Add UInputModifierNegate (e.g. for S / A / Down).
	 * @param bSwizzleYXZ Add UInputModifierSwizzleAxis (YXZ order, e.g. for W/S forward axis on Axis2D).
	 * @param DeadZoneLower If > 0, adds UInputModifierDeadZone with this lower threshold (e.g. 0.2 for analog stick).
	 * @param TriggerType Optional trigger: "", "Pressed", "Down", "Released", "Hold", "Tap".
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartEnhancedInput")
	static FString AddInputKeyMapping(
		const FString& MappingContextPath,
		const FString& InputActionPath,
		const FString& KeyName,
		bool bNegate = false,
		bool bSwizzleYXZ = false,
		float DeadZoneLower = 0.0f,
		const FString& TriggerType = TEXT(""));

	/**
	 * Inspects a UInputMappingContext and returns JSON detailing every action, key, modifier, and trigger.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartEnhancedInput")
	static FString InspectInputMappingContext(const FString& MappingContextPath);
};
