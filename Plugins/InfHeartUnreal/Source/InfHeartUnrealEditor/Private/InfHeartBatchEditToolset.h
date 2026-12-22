#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartBatchEditToolset.generated.h"

/**
 * InfHeartOS Atomic Batch Scene Editor with Dry-Run Preview, Stale-State Fingerprint Guard,
 * Single-Undo FScopedTransaction execution, Ground-Snapping, Alignment, Distribution, and Grid Instancing.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartBatchEditToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Dry-run validates 1-64 scene operations and computes a cryptographic stale-state fingerprint
	 * of all referenced actors so ApplyBatchSceneChanges can verify the level has not changed underneath.
	 * Pass OperationsJson as {"ops":[...]} or a raw JSON array [...].
	 * Supported op types:
	 *   - {"op":"transform", "actor":"Label", "location":{x,y,z}, "rotation":{pitch,yaw,roll}, "scale":{x,y,z}, "delta":false}
	 *   - {"op":"snap_to_ground", "actor":"Label", "align_normal":false, "z_offset_cm":0.0}
	 *   - {"op":"align_actors", "actors":["A","B"], "axis":"x|y|z", "mode":"min|center|max", "reference":"A"}
	 *   - {"op":"distribute_actors", "actors":["A","B","C"], "axis":"x|y|z"}
	 *   - {"op":"match_size", "actor":"Label", "target":"TargetLabel", "axes":"xyz"}
	 *   - {"op":"spawn_asset", "asset_path":"/Engine/BasicShapes/Cube.Cube", "label":"Wall_01", "location":{...}, "rotation":{...}, "scale":{...}, "folder":"Layout"}
	 *   - {"op":"duplicate_grid", "actor":"Label", "count_x":3, "count_y":2, "count_z":1, "spacing":{x,y,z}, "label_prefix":"Pillar"}
	 *   - {"op":"delete", "actor":"Label"}
	 *   - {"op":"set_folder", "actor":"Label", "folder":"Environment/Props"}
	 *   - {"op":"add_tag", "actor":"Label", "tag":"Hero"} / {"op":"remove_tag", "actor":"Label", "tag":"Hero"}
	 *   - {"op":"set_mobility", "actor":"Label", "mobility":"Static|Stationary|Movable"}
	 *   - {"op":"set_material", "actor":"Label", "material_path":"/Game/...", "slot_index":0}
	 *   - {"op":"set_light", "actor":"Label", "intensity":5000, "color_hex":"#FFE4B5", "temperature":5500, "attenuation_radius":1200, "cast_shadows":true}
	 *   - {"op":"attach", "actor":"Child", "parent":"Parent"} / {"op":"detach", "actor":"Child"}
	 *   - {"op":"set_visibility", "actor":"Label", "hidden":false}
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartBatchEdit")
	static FString PreviewBatchSceneChanges(const FString& OperationsJson);

	/**
	 * Executes 1-64 scene operations inside ONE single atomic FScopedTransaction (1 Ctrl+Z Undo step).
	 * Optionally validates ExpectedFingerprint returned by PreviewBatchSceneChanges to prevent stale mutations.
	 * @param OperationsJson JSON {"ops":[...]} or raw array [...].
	 * @param ExpectedFingerprint Optional fingerprint from PreviewBatchSceneChanges (empty skips stale check).
	 * @param TransactionLabel Human-readable Undo history label (default "InfHeartOS Batch Scene Changes").
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartBatchEdit")
	static FString ApplyBatchSceneChanges(
		const FString& OperationsJson,
		const FString& ExpectedFingerprint = TEXT(""),
		const FString& TransactionLabel = TEXT("InfHeartOS Batch Scene Changes"));
};
