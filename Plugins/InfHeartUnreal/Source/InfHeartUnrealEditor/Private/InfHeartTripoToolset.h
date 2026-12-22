#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartTripoToolset.generated.h"

class UStaticMesh;
class FJsonObject;

/**
 * SLOPYDEV Tripo 3D Integration Toolset & Automated Post-Import Mesh Pipeline.
 *
 * Exposes Tripo V3 authentication verification, text-to-3D and image-to-3D generation with
 * async job polling, direct UE 5.9 Interchange import into /Game/GeneratedAssets/Tripo/<AssetName>,
 * automatic PBR MaterialInstanceConstant wiring, Geometry Script topology cleanup/retopology,
 * and Unreal StaticMesh auto-LOD + convex collision generation.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartTripoToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Verifies active Tripo 3D credentials (Windows DPAPI saved key, tripo-cli profile, or TRIPO_API_KEY)
	 * against Tripo's live balance endpoint and returns masked key, active profile, region, and credit balance.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartTripo")
	static FString TripoGetAuthStatus();

	/**
	 * Starts a background Tripo V3 job that generates a 3D asset from a text prompt and returns a jobId
	 * immediately. Poll TripoCheckJobStatus(jobId) until finished; never call this again to check progress.
	 * When Tripo finishes, the job downloads the GLB/FBX + PBR assets, imports into /Game/GeneratedAssets/Tripo/<AssetName>,
	 * auto-wires PBR textures if missing, runs Geometry Script mesh cleanup/retopology,
	 * and auto-generates Unreal StaticMesh LODs + convex collision.
	 *
	 * @param Prompt Detailed text description of the 3D object to generate.
	 * @param AssetName Optional clean asset name (auto-derived from Prompt if blank).
	 * @param ModelVersion Tripo model version ("P2-20260801", "v3.5-20261108", "v3.1-20260211", "v3.0-20250812").
	 * @param Style Optional style preset (e.g. "", "object:clay", "person:person2cartoon", "gold", "ancient_bronze").
	 * @param bPbr Generate PBR materials (Albedo/Normal/Roughness/Metallic). Default true.
	 * @param TextureQuality "standard" or "detailed".
	 * @param GeometryQuality "standard" or "detailed".
	 * @param FaceLimit Optional Tripo cloud face limit (0 = auto).
	 * @param bQuad Request quad-dominant topology from Tripo (false = triangles).
	 * @param DestinationFolder Content Browser root folder (default "/Game/GeneratedAssets/Tripo").
	 * @param bAutoWirePbr Auto-create/bind MaterialInstanceConstant PBR textures if not linked on import.
	 * @param bRunGeometryCleanup Run Geometry Script repair (weld, degenerate cleanup, hole fill, normals) post-import.
	 * @param TargetPolycount Optional Unreal post-import triangle budget (0 = keep cleaned topology; >0 = attribute-aware simplify or remesh).
	 * @param bUniformRemesh If true and TargetPolycount > 0, apply Geometry Script uniform remeshing instead of UV-preserving simplification.
	 * @param LodTrianglePercents Comma-separated StaticMesh LOD ratios (default "1.0,0.5,0.25,0.1").
	 * @param bGenerateCollision Generate convex decomposition collision hulls automatically.
	 * @param Format Download format ("glb" recommended for UE 5.9 Interchange PBR, or "fbx").
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartTripo")
	static FString TripoTextTo3D(
		const FString& Prompt,
		const FString& AssetName = TEXT(""),
		const FString& ModelVersion = TEXT("P2-20260801"),
		const FString& Style = TEXT(""),
		bool bPbr = true,
		const FString& TextureQuality = TEXT("standard"),
		const FString& GeometryQuality = TEXT("standard"),
		int32 FaceLimit = 0,
		bool bQuad = false,
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Tripo"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = 0,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& Format = TEXT("glb"));

	/**
	 * Starts a background Tripo V3 job that generates a 3D asset from a local reference image
	 * (.png/.jpg/.webp) and returns a jobId immediately. Poll TripoCheckJobStatus(jobId) until finished.
	 * The job then downloads, imports into Unreal Engine, auto-wires PBR textures,
	 * runs Geometry Script cleanup, and builds StaticMesh LODs + collision.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartTripo")
	static FString TripoImageTo3D(
		const FString& ImagePath,
		const FString& AssetName = TEXT(""),
		const FString& ModelVersion = TEXT("P2-20260801"),
		const FString& Style = TEXT(""),
		bool bPbr = true,
		const FString& TextureQuality = TEXT("standard"),
		const FString& GeometryQuality = TEXT("standard"),
		int32 FaceLimit = 0,
		bool bQuad = false,
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Tripo"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = 0,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& Format = TEXT("glb"));

	/**
	 * Starts a background job that downloads an existing Tripo task ID (spends 0 new credits) and runs the
	 * full Unreal import, PBR material auto-wiring, Geometry Script cleanup, and auto-LOD pipeline.
	 * Returns a jobId immediately; poll TripoCheckJobStatus(jobId) until finished.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartTripo")
	static FString TripoDownloadAndImportTask(
		const FString& TaskId,
		const FString& AssetName = TEXT(""),
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Tripo"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = 0,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& Format = TEXT("glb"));

	/**
	 * Returns progress, the Tripo task_id, and the final import report for one background Tripo job.
	 * Leave JobId blank to list all recent jobs, newest first. Never waits.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartTripo")
	static FString TripoCheckJobStatus(const FString& JobId = TEXT(""));

	/**
	 * Imports a local GLB/FBX/OBJ model directly into /Game/GeneratedAssets/Tripo/<AssetName>,
	 * auto-wires PBR MaterialInstanceConstant textures if unlinked, runs Geometry Script mesh
	 * cleanup/retopology, and auto-generates Unreal StaticMesh LODs + convex collision.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartTripo")
	static FString TripoImportAndProcessMesh(
		const FString& SourceFilePath,
		const FString& AssetName = TEXT(""),
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Tripo"),
		const FString& TextureDir = TEXT(""),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = 0,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true);

	/**
	 * Runs Geometry Script cleanup/retopology and StaticMesh auto-LOD + collision generation
	 * on any existing StaticMesh asset in the Content Browser (e.g. "/Game/GeneratedAssets/Tripo/Chair/Chair").
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartTripo")
	static FString ProcessStaticMeshCleanupAndLods(
		const FString& StaticMeshAssetPath,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = 0,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true);

	// -------------------------------------------------------------------------
	// Internal C++ Helpers used by Cockpit Bridge & Module Post-Import Hook
	// -------------------------------------------------------------------------

	static FString RunTripoWorkerCommand(
		const TArray<FString>& Args,
		const FString& StdinPayload,
		TFunction<void(const TSharedPtr<FJsonObject>&)> OnProgressEvent = nullptr);

	static FString SaveTripoApiKeySecure(const FString& ApiKey, const FString& Region = TEXT("ov"));
	static FString ClearTripoApiKeySecure();
	static FString SwitchTripoCliProfile(const FString& ProfileName);
	static bool LaunchTripoLoginTerminal();

	static TSharedRef<FJsonObject> RunMeshCleanupAndLodsOnAsset(
		UStaticMesh* StaticMesh,
		bool bRunGeometryCleanup,
		int32 TargetPolycount,
		bool bUniformRemesh,
		const FString& LodTrianglePercents,
		bool bGenerateCollision);

	static FString SanitizeAssetName(const FString& RawName, const FString& Fallback = TEXT("TripoAsset"));

	static void RegisterAutoPostImportHook();
	static void UnregisterAutoPostImportHook();
};
