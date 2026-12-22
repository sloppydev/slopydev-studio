#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartSpatialToolset.generated.h"

/**
 * InfHeartOS Spatial Intelligence, Semantic Scanner, Viewport Navigator, and Physics-Backed Scene Contract Verifier.
 * Ported and supercharged from InfHeartOS semantic_tools, inspect_tools, navigate_tools, and verification_tools
 * with real UE 5.9 raycast ground-contact, collision overlap, and Blueprint compile verification.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartSpatialToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Returns a compact run-start scene snapshot: UE version, project/map name, total actor count,
	 * class distribution, outliner folders, currently selected actors with bounds, active viewport camera pose,
	 * PIE state, and live Output Log error/warning counts.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartSpatial")
	static FString GetSceneSnapshot();

	/**
	 * Performs semantic search across all actors in the current editor world.
	 * Matches query against actor label, internal name, class name, folder path, tags, component names,
	 * static/skeletal mesh asset paths, and assigned material paths.
	 * @param Query Case-insensitive substring query (empty returns all matching filters).
	 * @param ClassFilter Optional actor class name substring (e.g. "StaticMeshActor", "Light", "BP_").
	 * @param FolderFilter Optional World Outliner folder substring (e.g. "Environment/Props").
	 * @param TagFilter Optional exact actor tag filter.
	 * @param bSelectedOnly If true, searches only currently selected actors.
	 * @param MaxResults Maximum number of matching actors to return (1-200, default 40).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartSpatial")
	static FString ScanSceneSemantic(
		const FString& Query = TEXT(""),
		const FString& ClassFilter = TEXT(""),
		const FString& FolderFilter = TEXT(""),
		const FString& TagFilter = TEXT(""),
		bool bSelectedOnly = false,
		int32 MaxResults = 40);

	/**
	 * Returns the relation subgraph around an actor: parent, attached children, components,
	 * referenced static/skeletal meshes, materials, Blueprint asset, and same-folder neighbors.
	 * @param ActorLabelOrPath Actor label, name, or full object path.
	 * @param Depth Traversal depth for attach hierarchy (1-3, default 2).
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartSpatial")
	static FString GetActorRelations(const FString& ActorLabelOrPath, int32 Depth = 2);

	/**
	 * Smoothly frames an actor in the active Level Editor viewport at a clean viewing angle without altering actor state.
	 * @param ActorLabelOrPath Actor label, name, or path to focus on.
	 * @param DistanceMultiplier Framing distance multiplier based on actor bounding sphere (default 2.4).
	 * @param PitchDegrees Camera pitch in degrees (negative looks downward, default -22).
	 * @param YawOffsetDegrees Yaw angle around the actor in degrees relative to actor forward (default 145 for 3/4 front).
	 * @param bSelectActor If true, also selects the actor in the editor.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartSpatial")
	static FString NavigateToActor(
		const FString& ActorLabelOrPath,
		float DistanceMultiplier = 2.4f,
		float PitchDegrees = -22.0f,
		float YawOffsetDegrees = 145.0f,
		bool bSelectActor = true);

	/**
	 * Moves the active Level Editor viewport camera to an exact world location, rotation, and optional FOV.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartSpatial")
	static FString SetViewportCameraPose(
		FVector Location,
		FRotator Rotation,
		float FOVDegrees = 90.0f);

	/**
	 * Evaluates a JSON array of deterministic spatial, physics, material, and compile verification criteria.
	 * NEVER guesses or self-confirms — evaluates live engine physics traces and UObject state.
	 * Supported check types inside JSON array `checks` (or top-level JSON array):
	 *   - {"type":"actor_exists", "actor":"Label"}
	 *   - {"type":"actor_count", "class":"StaticMeshActor", "folder":"...", "min":1, "max":100}
	 *   - {"type":"actor_transform", "actor":"Label", "location":{"x":0,"y":0,"z":0}, "tolerance_cm":5.0}
	 *   - {"type":"actor_bounds_size", "actor":"Label", "min_size":{"x":10,"y":10,"z":10}, "max_size":{"x":500,"y":500,"z":500}}
	 *   - {"type":"ground_contact", "actor":"Label", "max_gap_cm":3.0, "max_penetration_cm":5.0}
	 *   - {"type":"no_overlap", "actor":"Label", "ignore_actors":["Floor"]}
	 *   - {"type":"material_assigned", "actor":"Label", "material_contains":"M_Metal"}
	 *   - {"type":"component_present", "actor":"Label", "component_class":"PointLightComponent"}
	 *   - {"type":"blueprint_compiled", "blueprint_path":"/Game/BP_Hero"}
	 *   - {"type":"no_recent_log_errors", "category":""}
	 * @param ContractJson JSON string with {"checks":[...]} or raw JSON array [...].
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartSpatial")
	static FString VerifySceneContract(const FString& ContractJson);

	/**
	 * Deterministic whole-level collision, physics, spawn-safety, and playability bug audit.
	 * Scans the active Editor World in milliseconds and flags:
	 *   - StaticMeshes missing simple/complex collision hulls (players walk through walls/floors)
	 *   - Visible solid/floor StaticMesh actors accidentally set to NoCollision
	 *   - Negative or extreme non-uniform actor scales that invert/break Chaos collision hulls
	 *   - Missing PlayerStart, PlayerStart overlapping solid geometry, or PlayerStart with no floor below
	 *   - Floating or sunk actors via live downward physics line traces
	 *   - AI Pawns/Characters placed without a NavMeshBoundsVolume
	 *   - Missing/null material slots on visible meshes, Blueprint compile errors, and recent log errors
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartSpatial")
	static FString AuditLevelCollisionsAndPlayability(
		bool bCheckFloatingActors = true,
		float FloatThresholdCm = 12.0f,
		float SinkThresholdCm = 15.0f,
		int32 MaxActorsToScan = 400);
};
