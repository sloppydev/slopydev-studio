#pragma once

#include "CoreMinimal.h"
#include "ToolsetRegistry/ToolsetDefinition.h"
#include "InfHeartDirect3DToolset.generated.h"

class FJsonObject;

/**
 * SLOPYDEV Local Direct3D-V3 1.1 (ComfyUI) 3D generation: free, on the user's own GPU. If the user switched it on,
 * jobs run on a rented Google Colab machine (RTX PRO 6000 Blackwell) instead, with this PC as the fallback.
 *
 * A job has two passes in ComfyUI (default http://127.0.0.1:8188): SCULPT makes a high-detail mesh from one front
 * picture or a 4-view sheet, then FINISH turns it into a game mesh with UVs, colour, occlusion/roughness/metallic
 * and normal maps. The result is imported into /Game/GeneratedAssets/Direct3D/<AssetName> with LODs and collision.
 * Jobs run in the background: Unreal and MCP agents are never blocked.
 */
UCLASS(BlueprintType, MinimalAPI)
class UInfHeartDirect3DToolset : public UToolsetDefinition
{
	GENERATED_BODY()

public:
	/**
	 * Checks local ComfyUI: reachable, GPU, nodes, and which generators have their model files installed
	 * (availableGenerators, readyForSingleView, readyForMultiView, canTexture, missingModels).
	 * alwaysUseDirect3D is true when the user switched on "Smart free 3D": reuse project assets, build simple or
	 * exact-size shapes yourself, use Direct3D for organic, detailed or picture-based models, never paid services.
	 * colab.inPipeline is true when the user has jobs run on Google Colab. If colab.ready is also true, ComfyUI on
	 * this PC does not need to be running.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartDirect3D")
	static FString Direct3DHealthCheck(const FString& ComfyUiUrl = TEXT(""));

	/**
	 * Saves local Direct3D settings (%LOCALAPPDATA%/SlopyDev/direct3d_config.json) and returns a new health report.
	 * Blank values, and -1 for the polycount, keep what is saved.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartDirect3D")
	static FString Direct3DConfigure(
		const FString& ComfyUiUrl = TEXT(""),
		const FString& WorkflowDir = TEXT(""),
		const FString& DefaultVramProfile = TEXT(""),
		const FString& DefaultBaseGenerator = TEXT(""),
		int32 DefaultTargetPolycount = -1);

	/**
	 * Starts a background job that turns one picture into a textured StaticMesh. Returns a jobId at once.
	 * The picture must show the whole object straight from the front on a plain background: its colours are
	 * projected onto the mesh, so a three-quarter view puts them in the wrong place.
	 *
	 * @param ImagePath Front picture (.png/.jpg/.webp).
	 * @param AssetName Unreal asset name (from the file name if empty).
	 * @param BaseGenerator Rough mesh generator. Leave empty; see availableGenerators in Direct3DHealthCheck.
	 * @param VramProfile Empty = saved default. "full_quality_bf16" (1536 detail) or "low_8gb" (1024 detail, faster).
	 * @param ClayRefinerImagePath Optional grey-clay version of the same picture, same size and framing.
	 * @param bAutoGrayscaleRefiner Make a grey version automatically when no clay picture is given.
	 * @param bWatertightRemesh Close holes in the sculpt.
	 * @param DestinationFolder Content Browser folder.
	 * @param bAutoWirePbr Connect textures to a material if the import did not.
	 * @param bRunGeometryCleanup Clean up and simplify in Unreal. Skipped for textured meshes, which are already finished.
	 * @param TargetPolycount Triangles of the finished mesh. -1 = saved default (25000), 0 = as many as Unreal imports safely (150000).
	 * @param bUniformRemesh Even remeshing in Unreal instead. Removes UVs, so the mesh gets no textures.
	 * @param LodTrianglePercents LOD sizes, comma-separated.
	 * @param bGenerateCollision Make convex collision.
	 * @param IcmRunId Optional ICM run folder ID (e.g. "brass-lantern"), to log progress into runs/<id>/STATUS.md.
	 * @param Seed -1 keeps the workflow's seeds. Any other number gives a different variation.
	 * @param bTexture Bake colour and normal maps. False returns a plain mesh.
	 * @param RunOn Leave empty: the user's Colab checkbox decides. "local" forces this PC. "colab" spends the user's
	 *        Colab compute units, so pass it only when the user asked for Colab.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartDirect3D")
	static FString Direct3DSingleView(
		const FString& ImagePath,
		const FString& AssetName = TEXT(""),
		const FString& BaseGenerator = TEXT(""),
		const FString& VramProfile = TEXT(""),
		const FString& ClayRefinerImagePath = TEXT(""),
		bool bAutoGrayscaleRefiner = true,
		bool bWatertightRemesh = true,
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Direct3D"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = -1,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& IcmRunId = TEXT(""),
		int32 Seed = -1,
		bool bTexture = true,
		const FString& RunOn = TEXT(""));

	/**
	 * Starts a background job from four views (best for characters). Pass EITHER one sheet with the views in the
	 * order Front|Left|Back|Right, plain background between them, OR four separate pictures, which are joined.
	 * The views may have different widths. Other parameters work as in Direct3DSingleView.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartDirect3D")
	static FString Direct3DMultiView(
		const FString& SheetImagePath = TEXT(""),
		const FString& FrontImagePath = TEXT(""),
		const FString& LeftImagePath = TEXT(""),
		const FString& RightImagePath = TEXT(""),
		const FString& BackImagePath = TEXT(""),
		const FString& AssetName = TEXT(""),
		const FString& VramProfile = TEXT(""),
		bool bWatertightRemesh = true,
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Direct3D"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = -1,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& IcmRunId = TEXT(""),
		int32 Seed = -1,
		bool bTexture = true,
		const FString& RunOn = TEXT(""));

	/**
	 * Status of one job, or of all jobs when JobId is empty. Returns at once. When finished is true, read ok,
	 * static_mesh_path, textured and warnings; on failure follow resume_hint instead of generating again.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Read"), Category = "InfHeartDirect3D")
	static FString Direct3DCheckJobStatus(const FString& JobId = TEXT(""));

	/** Cancels one Direct3D job, queued or running. JobId may be empty when only one is running. */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartDirect3D")
	static FString Direct3DCancelJob(const FString& JobId = TEXT(""));

	/**
	 * Picks up a job already in ComfyUI, for example after Unreal was restarted: waits for it if needed, then
	 * textures and imports it. PromptId may be empty or "latest" for the newest SLOPYDEV job.
	 */
	UFUNCTION(meta = (AICallable, AIAccessMode = "Write"), Category = "InfHeartDirect3D")
	static FString Direct3DImportCompletedJob(
		const FString& PromptId = TEXT(""),
		const FString& AssetName = TEXT(""),
		const FString& DestinationFolder = TEXT("/Game/GeneratedAssets/Direct3D"),
		bool bAutoWirePbr = true,
		bool bRunGeometryCleanup = true,
		int32 TargetPolycount = -1,
		bool bUniformRemesh = false,
		const FString& LodTrianglePercents = TEXT("1.0,0.5,0.25,0.1"),
		bool bGenerateCollision = true,
		const FString& IcmRunId = TEXT(""),
		bool bTexture = true);

	// -------------------------------------------------------------------------
	// Internal C++ Helpers used by Cockpit Bridge
	// -------------------------------------------------------------------------

	static FString RunDirect3DWorkerCommand(
		const TArray<FString>& Args,
		const FString& StdinPayload,
		TFunction<void(const TSharedPtr<FJsonObject>&)> OnProgressEvent = nullptr);

	static FString SaveDirect3DConfigJson(const FString& ConfigJson);

	/** Checks ComfyUI in the background and sends the report to the WebUI as a direct3d_status event. */
	static void RequestHealthReport();

	/** The user's "Smart free 3D" switch (stored as always_use_direct3d). Not a tool on purpose: agents must not be able to change it. */
	static bool IsAlwaysDirect3D();
	static bool SetAlwaysDirect3D(bool bAlways);

	/** The user's "Run on Google Colab" checkbox. It spends their compute units, so agents cannot change it either. */
	static bool IsColabInPipeline();
	static bool SetColabInPipeline(bool bEnabled);

	/** Opens a terminal where the user signs in to Google Colab. */
	static bool LaunchColabLoginTerminal();

	/** What agents are told while the switch is on. Empty when it is off. */
	static FString GetProviderRuleText();

	/** Error JSON for a Tripo generation while the switch is on. Empty when it is off. */
	static FString GetTripoBlockedError();

	static void SetUiEventSink(TFunction<void(const FString&, const TSharedRef<FJsonObject>&)> InSink);
	static void ClearUiEventSink();
};
